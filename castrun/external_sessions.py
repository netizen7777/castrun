"""Read-only scan of local IDE/CLI transcripts outside dispatcher runs."""

from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from .config import get_home_dir, load_config
from .monitor_config import get_monitor_config_path, load_monitor_config

_CACHE_TTL_SECONDS = 3.0
_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}

_CLIENT_LABELS = {
    "antigravity": "AGY",
    "antigravity_ide": "AGY IDE",
    "cursor": "Cursor",
    "cursor_ide": "Cursor IDE",
    "codebuddy_cn": "CodeBuddy CN",
}
_DISPATCH_MARKERS = (".castrun-runs", ".castrun-worker-rules")
_TAG_RE = re.compile(r"<[^>\n]{0,200}>")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ExternalScanRoots:
    """Filesystem roots for the five local clients. Tests inject temp copies."""

    antigravity_brain: Path
    antigravity_ide_workspace: Path
    cursor_projects: Path
    cursor_user: Path
    codebuddy_projects: Path
    codebuddy_ide_workspace: Path

    @classmethod
    def default(cls) -> ExternalScanRoots:
        home = Path.home()
        lib = home / "Library" / "Application Support"
        return cls(
            antigravity_brain=home / ".gemini" / "antigravity" / "brain",
            antigravity_ide_workspace=lib / "Antigravity IDE" / "User" / "workspaceStorage",
            cursor_projects=home / ".cursor" / "projects",
            cursor_user=lib / "Cursor" / "User",
            codebuddy_projects=home / ".codebuddy" / "projects",
            codebuddy_ide_workspace=lib / "CodeBuddy CN" / "User" / "workspaceStorage",
        )


@dataclass
class _Msg:
    role: str
    kind: str
    text: str
    timestamp: str | None
    epoch: float | None
    model: str | None
    tool_name: str | None = None


def clear_external_sessions_cache() -> None:
    """Drop the in-memory scan cache."""
    _CACHE.clear()


def is_external_session_scan_enabled(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> bool:
    """Return True when enabled via monitor.json or legacy config `monitor.scan_external_sessions`."""
    if get_monitor_config_path(home_override).is_file():
        try:
            mcfg = load_monitor_config(home_override=home_override)
            return bool((mcfg.get("integrations") or {}).get("scan_external_sessions", False))
        except Exception:
            return False
    try:
        cfg = load_config(home_override=home_override, origin=origin)
    except Exception:
        return False
    monitor_cfg = cfg.get("monitor")
    if isinstance(monitor_cfg, dict) and "scan_external_sessions" in monitor_cfg:
        return bool(monitor_cfg.get("scan_external_sessions"))
    return False


def list_external_sessions(
    *,
    max_age_seconds: int | None = None,
    active_threshold_seconds: int = 180,
    home_override: Path | str | None = None,
    origin: str | None = None,
    scan_roots: ExternalScanRoots | None = None,
    now: float | None = None,
    bypass_cache: bool = False,
    allow_scan: bool | None = None,
) -> dict[str, Any]:
    """Return recent external sessions when opt-in is enabled. `active` is <= 180s, `recent` is <= 30min."""
    if allow_scan is None:
        enabled = scan_roots is not None or is_external_session_scan_enabled(
            home_override=home_override,
            origin=origin,
        )
    else:
        enabled = bool(allow_scan)
    if not enabled:
        return {"sessions": [], "disabled": True}

    if max_age_seconds is None:
        try:
            mcfg = load_monitor_config(home_override=home_override)
            effective_max_age = int((mcfg.get("integrations") or {}).get("external_max_age_seconds", 1800))
        except Exception:
            effective_max_age = 1800
    else:
        effective_max_age = int(max_age_seconds)

    moment = time.time() if now is None else float(now)
    roots = scan_roots or ExternalScanRoots.default()
    home = get_home_dir(home_override)
    cache_key = (
        str(home),
        str(origin or ""),
        effective_max_age,
        int(active_threshold_seconds),
        str(roots.antigravity_brain),
        str(roots.antigravity_ide_workspace),
        str(roots.cursor_projects),
        str(roots.cursor_user),
        str(roots.codebuddy_projects),
        str(roots.codebuddy_ide_workspace),
    )
    if not bypass_cache:
        cached = _CACHE.get(cache_key)
        if cached is not None and moment - cached[0] <= _CACHE_TTL_SECONDS:
            return copy.deepcopy(cached[1])

    sessions = _scan(
        roots=roots,
        home=home,
        now=moment,
        max_age_seconds=effective_max_age,
        active_threshold_seconds=int(active_threshold_seconds),
    )
    payload = {"sessions": sessions}
    _CACHE[cache_key] = (moment, payload)
    return copy.deepcopy(payload)


def _scan(
    *,
    roots: ExternalScanRoots,
    home: Path,
    now: float,
    max_age_seconds: int,
    active_threshold_seconds: int,
) -> list[dict[str, Any]]:
    blocked_ids = _dispatcher_session_ids(home)
    agy_projects = _antigravity_ide_projects(roots.antigravity_ide_workspace, now, max_age_seconds)
    cb_projects = _codebuddy_ide_projects(roots.codebuddy_ide_workspace, now, max_age_seconds)
    cursor_index = _CursorIdeIndex(roots.cursor_user / "globalStorage" / "state.vscdb", now, max_age_seconds)

    found: list[dict[str, Any]] = []
    try:
        found.extend(
            _scan_antigravity(
                roots.antigravity_brain,
                agy_projects,
                blocked_ids,
                now,
                max_age_seconds,
                active_threshold_seconds,
            )
        )
        found.extend(
            _scan_cursor(
                roots,
                cursor_index,
                blocked_ids,
                now,
                max_age_seconds,
                active_threshold_seconds,
            )
        )
        found.extend(
            _scan_codebuddy(
                roots.codebuddy_projects,
                cb_projects,
                blocked_ids,
                now,
                max_age_seconds,
                active_threshold_seconds,
            )
        )
    finally:
        cursor_index.close()
    found.sort(key=lambda row: (0 if row["activity_state"] == "active" else 1, row["age_seconds"], row["session_id"]))
    return found


def _read_head_and_tail_lines(
    path: Path,
    head_lines: int = 10,
    tail_bytes: int = 65536,
) -> tuple[list[str], list[str]]:
    """Read the first lines and the last 64KB without loading the whole transcript."""
    try:
        with path.open("rb") as handle:
            head_raw: list[bytes] = []
            for _ in range(head_lines):
                line = handle.readline()
                if not line:
                    break
                head_raw.append(line)
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            start = max(0, size - tail_bytes)
            handle.seek(start)
            blob = handle.read()
    except OSError:
        return [], []

    head = [chunk.decode("utf-8", errors="replace") for chunk in head_raw]
    text = blob.decode("utf-8", errors="replace")
    if start > 0:
        newline = text.find("\n")
        text = "" if newline < 0 else text[newline + 1 :]
    return head, text.splitlines()


def _open_sqlite_ro(path: Path) -> sqlite3.Connection | None:
    try:
        uri = "file:" + quote(path.as_posix(), safe="/") + "?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=0.3)
    except (sqlite3.Error, OSError):
        return None


def _query_one(con: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> tuple[Any, ...] | None:
    try:
        return con.execute(sql, params).fetchone()
    except (sqlite3.Error, OSError):
        return None


def _file_mtime(path: Path) -> float | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return float(st.st_mtime)


def _is_fresh(path: Path, now: float, max_age_seconds: int) -> bool:
    mtime = _file_mtime(path)
    if mtime is None:
        return False
    return now - mtime <= max_age_seconds + 1e-6


def _age_seconds(now: float, newest: float) -> int:
    delta = now - newest
    if delta <= 0:
        return 0
    return int(delta + 1e-6)


def _summarize(text: str) -> str:
    cleaned = _TAG_RE.sub("", text or "")
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    if len(cleaned) > 120:
        return cleaned[:119] + "…"
    return cleaned


def _loads_obj(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _parse_lines(lines: list[str]) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            parsed.append(obj)
    return parsed


def _format_ts(raw: Any) -> tuple[str | None, float | None]:
    if isinstance(raw, bool) or raw is None or raw == "":
        return None, None
    if isinstance(raw, (int, float)):
        epoch = float(raw)
        if epoch > 1e12:
            epoch /= 1000.0
        try:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))
        except (OverflowError, OSError, ValueError):
            return None, None
        return stamp, epoch
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None, None
        epoch = _parse_iso_epoch(text)
        return text, epoch
    return None, None


def _parse_iso_epoch(text: str) -> float | None:
    candidate = text.replace("Z", "+00:00")
    try:
        from datetime import datetime

        return datetime.fromisoformat(candidate).timestamp()
    except ValueError:
        return None


def _flatten_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
        return "\n".join(parts)
    if isinstance(content, dict) and content.get("text"):
        return str(content["text"])
    return ""


def _file_uri_to_path(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if text.startswith("file:"):
        return unquote(urlparse(text).path)
    return text


def _read_workspace_file(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    raw = data.get("folder") or data.get("workspace") or ""
    return _file_uri_to_path(str(raw)) if raw else ""


def _project_label(project_path: str, slug: str) -> str:
    if project_path:
        name = Path(project_path).name
        if name.endswith(".code-workspace"):
            stem = name[: -len(".code-workspace")]
            return stem or name
        return name or slug or "unknown"
    if slug:
        tail = slug.rsplit("-", 1)[-1]
        return tail or slug
    return "unknown"


def _path_blocked(*values: str) -> bool:
    for value in values:
        if value and any(marker in value for marker in _DISPATCH_MARKERS):
            return True
    return False


def _is_dispatcher_prompt(text: str) -> bool:
    if not text:
        return False
    if (
        "## 边界" in text
        and "## 任务" in text
        and any(token in text for token in ("- 可写 ", "- 主工作目录 ", "- 白名单 "))
    ):
        return True
    if "Dispatch 执行纪律" in text or "你是主控派出的纯执行节点" in text:
        return True
    return "castrun" in text and ("任务执行约束" in text or "执行纪律" in text)


def _dispatcher_session_ids(home: Path) -> set[str]:
    runs = home / "runs"
    ids: set[str] = set()
    if not runs.is_dir():
        return ids
    manifests: list[Path] = []
    try:
        children = list(runs.iterdir())
    except OSError:
        return ids
    for child in children:
        direct = child / "manifest.json"
        if direct.is_file():
            manifests.append(direct)
        if not child.is_dir():
            continue
        try:
            nested = list(child.iterdir())
        except OSError:
            continue
        for sub in nested:
            manifest = sub / "manifest.json"
            if manifest.is_file():
                manifests.append(manifest)
    for path in manifests:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeError):
            continue
        if isinstance(data, dict):
            _collect_session_ids(data, ids)
    return ids


def _collect_session_ids(data: dict[str, Any], ids: set[str]) -> None:
    tasks = data.get("tasks")
    if isinstance(tasks, list):
        for task in tasks:
            if isinstance(task, dict):
                _add_session_id(ids, task.get("session_id"))
    plan = data.get("plan")
    if isinstance(plan, dict) and isinstance(plan.get("tasks"), list):
        for task in plan["tasks"]:
            if isinstance(task, dict):
                _add_session_id(ids, task.get("session_id"))
    results = data.get("results")
    if isinstance(results, dict):
        for item in results.values():
            if isinstance(item, dict):
                _add_session_id(ids, item.get("session_id"))


def _add_session_id(ids: set[str], value: Any) -> None:
    if isinstance(value, str) and value.strip():
        ids.add(value.strip())


def _msgs_from_agy(obj: dict[str, Any]) -> list[_Msg]:
    text = obj.get("content") if isinstance(obj.get("content"), str) else ""
    thinking = obj.get("thinking") if isinstance(obj.get("thinking"), str) else ""
    tools = obj.get("tool_calls") if isinstance(obj.get("tool_calls"), list) else []
    timestamp, epoch = _format_ts(obj.get("created_at"))
    model = obj.get("model") if isinstance(obj.get("model"), str) and obj.get("model") else None
    source = obj.get("source")
    kind_name = obj.get("type")
    if source == "USER_EXPLICIT" or kind_name == "USER_INPUT":
        role = "user"
    elif source == "SYSTEM" or kind_name == "SYSTEM_MESSAGE":
        role = "system"
    else:
        role = "assistant"
    tool_name = None
    if tools:
        first = tools[0] if isinstance(tools[0], dict) else {}
        tool_name = str(first.get("name") or "tool")
        body = text.strip() or tool_name
        kind = "tool"
    elif thinking.strip() and not text.strip():
        body = thinking
        kind = "thinking"
    elif text.strip():
        body = text
        kind = "message"
    elif thinking.strip():
        body = thinking
        kind = "thinking"
    else:
        return []
    return [_Msg(role, kind, body, timestamp, epoch, model, tool_name)]


def _msgs_from_cursor(obj: dict[str, Any]) -> list[_Msg]:
    if obj.get("type") == "turn_ended":
        return []
    role = obj.get("role") if isinstance(obj.get("role"), str) else "assistant"
    message = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    content = message.get("content")
    timestamp, epoch = _format_ts(obj.get("timestamp") or message.get("timestamp"))
    model = obj.get("model") if isinstance(obj.get("model"), str) and obj.get("model") else None
    if isinstance(content, str):
        parts: list[Any] = [{"type": "text", "text": content}]
    elif isinstance(content, list):
        parts = content
    else:
        parts = []
    texts: list[str] = []
    thinking: list[str] = []
    tool_name = None
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
            continue
        if not isinstance(part, dict):
            continue
        part_type = part.get("type")
        if part_type == "tool_use":
            tool_name = str(part.get("name") or "tool")
        elif part_type in {"thinking", "reasoning"}:
            thinking.append(str(part.get("text") or part.get("thinking") or ""))
        elif part.get("text"):
            texts.append(str(part["text"]))
    if tool_name:
        body = "\n".join(item for item in texts if item.strip()).strip() or tool_name
        return [_Msg(role, "tool", body, timestamp, epoch, model, tool_name)]
    joined = "\n".join(item for item in texts if item.strip()).strip()
    if joined:
        return [_Msg(role, "message", joined, timestamp, epoch, model, None)]
    thought = "\n".join(item for item in thinking if item.strip()).strip()
    if thought:
        return [_Msg(role, "thinking", thought, timestamp, epoch, model, None)]
    return []


def _msgs_from_codebuddy(obj: dict[str, Any]) -> tuple[list[_Msg], str | None]:
    cwd = obj.get("cwd") if isinstance(obj.get("cwd"), str) and obj.get("cwd") else None
    timestamp, epoch = _format_ts(obj.get("timestamp"))
    model = obj.get("model") if isinstance(obj.get("model"), str) and obj.get("model") else None
    kind_name = obj.get("type")
    if kind_name == "function_call":
        tool_name = str(obj.get("name") or "tool")
        return [_Msg("assistant", "tool", tool_name, timestamp, epoch, model, tool_name)], cwd
    if kind_name == "reasoning":
        text = _flatten_text(obj.get("content")) or str(obj.get("rawContent") or "")
        if not text.strip():
            return [], cwd
        return [_Msg("assistant", "thinking", text, timestamp, epoch, model, None)], cwd
    if kind_name == "message":
        role = obj.get("role") if isinstance(obj.get("role"), str) else "assistant"
        text = _flatten_text(obj.get("content"))
        if not text.strip():
            return [], cwd
        return [_Msg(role, "message", text, timestamp, epoch, model, None)], cwd
    return [], cwd


def _load_client_messages(
    path: Path,
    parser_name: str,
) -> tuple[list[_Msg], list[_Msg], str]:
    head_lines, tail_lines = _read_head_and_tail_lines(path)
    head_objs = _parse_lines(head_lines)
    tail_objs = _parse_lines(tail_lines)
    cwd = ""
    if parser_name == "antigravity":
        return _flatten_msgs(head_objs, _msgs_from_agy), _flatten_msgs(tail_objs, _msgs_from_agy), cwd
    if parser_name == "cursor":
        return _flatten_msgs(head_objs, _msgs_from_cursor), _flatten_msgs(tail_objs, _msgs_from_cursor), cwd
    head_msgs, head_cwd = _codebuddy_msgs(head_objs)
    tail_msgs, tail_cwd = _codebuddy_msgs(tail_objs)
    return head_msgs, tail_msgs, head_cwd or tail_cwd or ""


def _flatten_msgs(objs: list[dict[str, Any]], parser: Any) -> list[_Msg]:
    msgs: list[_Msg] = []
    for obj in objs:
        msgs.extend(parser(obj))
    return msgs


def _codebuddy_msgs(objs: list[dict[str, Any]]) -> tuple[list[_Msg], str]:
    msgs: list[_Msg] = []
    cwd = ""
    for obj in objs:
        parsed, found = _msgs_from_codebuddy(obj)
        msgs.extend(parsed)
        if found and not cwd:
            cwd = found
    return msgs, cwd


def _first_user(msgs: list[_Msg]) -> _Msg | None:
    for msg in msgs:
        if msg.role == "user" and msg.text.strip():
            return msg
    return None


def _latest_model(msgs: list[_Msg], override: str | None) -> str | None:
    if override:
        return override
    for msg in reversed(msgs):
        if msg.model:
            return msg.model
    return None


def _build_session(
    *,
    session_id: str,
    client: str,
    project_path: str,
    slug: str,
    source_path: str,
    title: str,
    head_msgs: list[_Msg],
    tail_msgs: list[_Msg],
    now: float,
    mtime: float,
    max_age_seconds: int,
    active_threshold_seconds: int,
    blocked_ids: set[str],
    model_override: str | None = None,
) -> dict[str, Any] | None:
    if not session_id or session_id in blocked_ids:
        return None
    user = _first_user(head_msgs) or _first_user(tail_msgs)
    if user and _is_dispatcher_prompt(user.text):
        return None
    if _path_blocked(project_path, slug, source_path):
        return None
    visible = [msg for msg in tail_msgs if msg.text.strip()] or [msg for msg in head_msgs if msg.text.strip()]
    if not visible:
        return None
    newest = mtime
    for msg in head_msgs + tail_msgs:
        if msg.epoch is not None:
            newest = max(newest, msg.epoch)
    age = _age_seconds(now, newest)
    if age > max_age_seconds:
        return None
    last = visible[-1]
    recent = [
        {
            "role": msg.role,
            "kind": msg.kind,
            "summary": _summarize(msg.text),
            "timestamp": msg.timestamp,
        }
        for msg in visible[-5:]
    ]
    if last.kind == "tool" and last.tool_name:
        latest_title = last.tool_name
    else:
        latest_title = _summarize(last.text) or last.kind
    return {
        "session_id": session_id,
        "client": client,
        "client_label": _CLIENT_LABELS[client],
        "activity_state": "active" if age <= active_threshold_seconds else "recent",
        "age_seconds": age,
        "project_label": _project_label(project_path, slug),
        "project_path": project_path,
        "title": title or (_summarize(user.text) if user else "") or session_id,
        "latest_kind": last.kind if last.kind in {"message", "tool", "thinking"} else "message",
        "latest_title": latest_title,
        "model": _latest_model(head_msgs + tail_msgs, model_override),
        "source_path": source_path,
        "recent_messages": recent,
    }


def _scan_antigravity(
    brain: Path,
    ide_projects: dict[str, str],
    blocked_ids: set[str],
    now: float,
    max_age_seconds: int,
    active_threshold_seconds: int,
) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    if not brain.is_dir():
        return sessions
    try:
        conv_dirs = list(brain.iterdir())
    except OSError:
        return sessions
    for conv in conv_dirs:
        path = conv / ".system_generated" / "logs" / "transcript.jsonl"
        mtime = _file_mtime(path)
        if mtime is None or not _is_fresh(path, now, max_age_seconds):
            continue
        try:
            head_msgs, tail_msgs, _cwd = _load_client_messages(path, "antigravity")
        except (OSError, UnicodeError):
            continue
        project_path = ide_projects.get(conv.name, "")
        client = "antigravity_ide" if conv.name in ide_projects else "antigravity"
        user = _first_user(head_msgs) or _first_user(tail_msgs)
        row = _build_session(
            session_id=conv.name,
            client=client,
            project_path=project_path,
            slug="",
            source_path=str(path),
            title=_summarize(user.text) if user else conv.name,
            head_msgs=head_msgs,
            tail_msgs=tail_msgs,
            now=now,
            mtime=mtime,
            max_age_seconds=max_age_seconds,
            active_threshold_seconds=active_threshold_seconds,
            blocked_ids=blocked_ids,
        )
        if row:
            sessions.append(row)
    return sessions


def _scan_cursor(
    roots: ExternalScanRoots,
    ide_index: _CursorIdeIndex,
    blocked_ids: set[str],
    now: float,
    max_age_seconds: int,
    active_threshold_seconds: int,
) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    projects = roots.cursor_projects
    if not projects.is_dir():
        return sessions
    try:
        project_dirs = list(projects.iterdir())
    except OSError:
        return sessions
    for project in project_dirs:
        transcripts = project / "agent-transcripts"
        if not transcripts.is_dir():
            continue
        try:
            session_dirs = list(transcripts.iterdir())
        except OSError:
            continue
        for session_dir in session_dirs:
            path = session_dir / f"{session_dir.name}.jsonl"
            mtime = _file_mtime(path)
            if mtime is None or not _is_fresh(path, now, max_age_seconds):
                continue
            try:
                head_msgs, tail_msgs, _cwd = _load_client_messages(path, "cursor")
            except (OSError, UnicodeError):
                continue
            meta = ide_index.lookup(session_dir.name)
            project_path = ""
            title = ""
            model_override = None
            client = "cursor"
            if meta is not None:
                client = "cursor_ide"
                project_path = _cursor_project_path(meta, roots.cursor_user)
                name = meta.get("name")
                if isinstance(name, str) and name.strip():
                    title = _summarize(name)
                model_override = _cursor_model(meta)
            user = _first_user(head_msgs) or _first_user(tail_msgs)
            row = _build_session(
                session_id=session_dir.name,
                client=client,
                project_path=project_path,
                slug=project.name,
                source_path=str(path),
                title=title or (_summarize(user.text) if user else session_dir.name),
                head_msgs=head_msgs,
                tail_msgs=tail_msgs,
                now=now,
                mtime=mtime,
                max_age_seconds=max_age_seconds,
                active_threshold_seconds=active_threshold_seconds,
                blocked_ids=blocked_ids,
                model_override=model_override,
            )
            if row:
                sessions.append(row)
    return sessions


def _scan_codebuddy(
    projects_root: Path,
    ide_projects: dict[str, str],
    blocked_ids: set[str],
    now: float,
    max_age_seconds: int,
    active_threshold_seconds: int,
) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    if not projects_root.is_dir():
        return sessions
    try:
        project_dirs = list(projects_root.iterdir())
    except OSError:
        return sessions
    for project in project_dirs:
        if not project.is_dir():
            continue
        try:
            files = list(project.iterdir())
        except OSError:
            continue
        for path in files:
            if path.suffix != ".jsonl":
                continue
            mtime = _file_mtime(path)
            if mtime is None or not _is_fresh(path, now, max_age_seconds):
                continue
            try:
                head_msgs, tail_msgs, cwd = _load_client_messages(path, "codebuddy")
            except (OSError, UnicodeError):
                continue
            project_path = cwd or ide_projects.get(path.stem, "")
            user = _first_user(head_msgs) or _first_user(tail_msgs)
            row = _build_session(
                session_id=path.stem,
                client="codebuddy_cn",
                project_path=project_path,
                slug=project.name,
                source_path=str(path),
                title=_summarize(user.text) if user else path.stem,
                head_msgs=head_msgs,
                tail_msgs=tail_msgs,
                now=now,
                mtime=mtime,
                max_age_seconds=max_age_seconds,
                active_threshold_seconds=active_threshold_seconds,
                blocked_ids=blocked_ids,
            )
            if row:
                sessions.append(row)
    return sessions


def _cursor_project_path(meta: dict[str, Any], cursor_user: Path) -> str:
    identifier = meta.get("workspaceIdentifier")
    if isinstance(identifier, dict):
        config_path = identifier.get("configPath")
        if isinstance(config_path, dict) and config_path.get("path"):
            return _file_uri_to_path(str(config_path["path"]))
        if isinstance(config_path, str):
            return _file_uri_to_path(config_path)
        ws_id = identifier.get("id")
        if isinstance(ws_id, str) and ws_id:
            return _read_workspace_file(cursor_user / "workspaceStorage" / ws_id / "workspace.json")
    return ""


def _cursor_model(meta: dict[str, Any]) -> str | None:
    config = meta.get("modelConfig")
    if not isinstance(config, dict):
        return None
    name = config.get("modelName")
    if isinstance(name, str):
        cleaned = name.strip()
        if cleaned and cleaned != "default":
            return cleaned
    return None


class _CursorIdeIndex:
    def __init__(self, db_path: Path, now: float, max_age_seconds: int) -> None:
        self._con: sqlite3.Connection | None = None
        if _is_fresh(db_path, now, max_age_seconds):
            self._con = _open_sqlite_ro(db_path)

    def lookup(self, session_id: str) -> dict[str, Any] | None:
        con = self._con
        if con is None:
            return None
        row = _query_one(
            con,
            "SELECT substr(value, 1, 16384) FROM cursorDiskKV WHERE key = ?",
            (f"composerData:{session_id}",),
        )
        if not row:
            return None
        meta: dict[str, Any] = {"_ide": True}
        header = _query_one(
            con,
            "SELECT value FROM composerHeaders WHERE composerId = ?",
            (session_id,),
        )
        if header:
            parsed = _loads_obj(header[0])
            if parsed:
                meta.update(parsed)
        parsed_blob = _loads_obj(row[0])
        if parsed_blob:
            for key, value in parsed_blob.items():
                if key not in meta or meta.get(key) in (None, "", {}, []):
                    meta[key] = value
        return meta

    def close(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None


def _antigravity_ide_projects(root: Path, now: float, max_age_seconds: int) -> dict[str, str]:
    found: dict[str, str] = {}
    if not root.is_dir():
        return found
    try:
        workspaces = list(root.iterdir())
    except OSError:
        return found
    for workspace in workspaces:
        db_path = workspace / "state.vscdb"
        if not _is_fresh(db_path, now, max_age_seconds):
            continue
        con = _open_sqlite_ro(db_path)
        if con is None:
            continue
        try:
            row = _query_one(
                con,
                "SELECT value FROM ItemTable WHERE key = ?",
                ("google.google-antigravity",),
            )
        finally:
            con.close()
        if not row:
            continue
        payload = _loads_obj(row[0])
        if not payload:
            continue
        project_path = _read_workspace_file(workspace / "workspace.json")
        ids: list[str] = []
        _collect_conv_ids(payload, ids)
        for conv_id in ids:
            found.setdefault(conv_id, project_path)
    return found


def _collect_conv_ids(obj: Any, found: list[str], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in {"lastConversationId", "conversationId"} and isinstance(value, str) and value:
                found.append(value)
            else:
                _collect_conv_ids(value, found, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:40]:
            _collect_conv_ids(item, found, depth + 1)


def _codebuddy_ide_projects(root: Path, now: float, max_age_seconds: int) -> dict[str, str]:
    found: dict[str, str] = {}
    if not root.is_dir():
        return found
    try:
        workspaces = list(root.iterdir())
    except OSError:
        return found
    prefix = "codebuddy.chat.state."
    for workspace in workspaces:
        db_path = workspace / "state.vscdb"
        if not _is_fresh(db_path, now, max_age_seconds):
            continue
        con = _open_sqlite_ro(db_path)
        if con is None:
            continue
        project_path = _read_workspace_file(workspace / "workspace.json")
        try:
            try:
                rows = con.execute(
                    "SELECT key FROM ItemTable WHERE key LIKE ?",
                    ("codebuddy.chat.state.%",),
                )
                keys = [row[0] for row in rows]
            except (sqlite3.Error, OSError):
                keys = []
        finally:
            con.close()
        for key in keys:
            if isinstance(key, str) and key.startswith(prefix):
                found.setdefault(key[len(prefix) :], project_path)
    return found
