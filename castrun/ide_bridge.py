"""Zero-dependency NDJSON stdio bridge for the IDE editor tab.

Stdout carries one JSON response per line. Diagnostics go to stderr only.
EOF on stdin exits with code 0.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, TextIO

from . import __version__, platform_utils, security
from .cli import build_handoff
from .config import atomic_write_json, get_home_dir
from .engine import DispatcherEngine
from .external_sessions import list_external_sessions
from .monitor_config import (
    SUPPORTED_OVERLAY_HOSTS,
    load_monitor_config,
    reset_monitor_config,
    save_monitor_config,
)
from .notify import (
    create_manual_acceptance_conversation,
    resolve_run_handoff_target,
)
from .origin import normalize_origin, resolve_origin
from .overlay_hosts import (
    OverlayOwnerLeaseKeeper,
    authorize_overlay_host,
    get_overlay_diagnostics,
    get_overlay_lock_path,
    get_overlay_status_path,
    register_overlay_owner,
    unregister_overlay_owner,
)
from .timeline import (
    get_active_resource_locks,
    get_run_live_detail,
    get_task_artifacts,
    kill_run_process,
    list_runs,
    resolve_workspace_filter,
)

ACTIVE_STATUSES = frozenset({"queued", "running", "pending"})
_FOCUS_TTL_SECONDS = 30.0
_FOCUS_LOCK = threading.Lock()

_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "app_get_run_detail": ("run_id",),
    "app_get_task_diff": ("run_id", "task_id"),
    "app_get_handoff": ("run_id",),
    "app_create_acceptance_session": ("run_id",),
    "app_kill_run": ("run_id",),
    "app_rollback_run": ("run_id",),
    "app_reply_task": ("run_id", "task_id"),
    "app_authorize_overlay_host": ("host",),
}


def _limit(params: dict[str, Any]) -> int:
    raw = params.get("limit", 30)
    if raw is None or raw == "":
        return 30
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc


def _require_params(params: dict[str, Any], names: tuple[str, ...]) -> None:
    missing = [name for name in names if params.get(name) in (None, "")]
    if missing:
        raise ValueError("missing required params: " + ", ".join(missing))


def extract_monitor_config_patch(args: dict[str, Any]) -> dict[str, Any]:
    """Extract a monitor config patch dict from either `args['patch']` or top-level `args`."""
    if "patch" in args:
        patch = args["patch"]
        if not isinstance(patch, dict):
            raise ValueError("patch must be a JSON object")
        return patch
    return args


def _focus_file_path(home_override: Path | str | None = None) -> Path:
    return get_home_dir(home_override) / "state" / "monitor_focus.json"


def _desktop_context_file_path(home_override: Path | str | None = None) -> Path:
    return get_home_dir(home_override) / "state" / "antigravity_desktop_context.json"


def read_antigravity_desktop_context(
    home_override: Path | str | None = None,
    *,
    max_age_seconds: float = 86400.0,
) -> dict[str, Any] | None:
    """Non-destructively read the active Antigravity Desktop conversation/workspace context."""
    ctx_path = _desktop_context_file_path(home_override)
    if not ctx_path.is_file():
        return None
    try:
        raw = json.loads(ctx_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    now = time.time()
    ts = raw.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    if max_age_seconds > 0 and (now - float(ts)) > max_age_seconds:
        return None

    raw_workspace = raw.get("workspace")
    raw_conv_id = raw.get("conversation_id")
    raw_proj_id = raw.get("project_id")
    raw_proj_label = raw.get("project_label")
    workspace = str(raw_workspace).strip() if isinstance(raw_workspace, str) and raw_workspace.strip() else None
    conversation_id = str(raw_conv_id).strip() if isinstance(raw_conv_id, str) and raw_conv_id.strip() else None
    project_id = str(raw_proj_id).strip() if isinstance(raw_proj_id, str) and raw_proj_id.strip() else None
    project_label = str(raw_proj_label).strip() if isinstance(raw_proj_label, str) and raw_proj_label.strip() else None
    raw_folders = raw.get("workspace_folders")
    workspace_folders = (
        [str(f).strip() for f in raw_folders if isinstance(f, str) and str(f).strip()]
        if isinstance(raw_folders, list)
        else []
    )
    if not workspace_folders and (conversation_id or project_id):
        workspace_folders = resolve_antigravity_workspace_folders(
            conversation_id=conversation_id,
            project_id=project_id,
        )
    if not workspace and not workspace_folders and not project_label:
        return None

    ctx: dict[str, Any] = {
        "origin": str(raw.get("origin") or "antigravity"),
        "host_id": str(raw.get("host_id") or "antigravity_desktop"),
        "ts": float(ts),
    }
    if workspace:
        ctx["workspace"] = workspace
    if conversation_id:
        ctx["conversation_id"] = conversation_id
    if project_id:
        ctx["project_id"] = project_id
    if project_label:
        ctx["project_label"] = project_label
    if workspace_folders:
        ctx["workspace_folders"] = workspace_folders
    return ctx


def _read_focus_map(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}


def _is_focus_valid(entry: Any, now: float, ttl: float = _FOCUS_TTL_SECONDS) -> bool:
    if not isinstance(entry, dict):
        return False
    ts = entry.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return False
    return (now - float(ts)) <= ttl


def _uri_to_local_path(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if val.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(val)
        path = urllib.parse.unquote(parsed.path or "")
        if len(path) >= 3 and path[0] == "/" and path[2] == ":" and path[1].isalpha():
            path = path[1:]
        return path.rstrip("/\\") if len(path) > 1 else path
    return val.rstrip("/\\") if len(val) > 1 else val


def _parse_workspace_uris_json(raw: Any) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    out: list[str] = []
    for item in parsed:
        if not isinstance(item, str):
            continue
        norm = _uri_to_local_path(item)
        if norm and norm not in out:
            out.append(norm)
    return out


INVALID_ANTIGRAVITY_PROJECT_IDS = frozenset({"default-cli-project", "outside-of-project"})


def is_valid_antigravity_project_id(project_id: str | None) -> bool:
    """Return True iff *project_id* is non-empty and not a known placeholder ID."""
    if not isinstance(project_id, str):
        return False
    cleaned = project_id.strip()
    if not cleaned:
        return False
    return cleaned.lower() not in INVALID_ANTIGRAVITY_PROJECT_IDS


def _resolve_antigravity_data_dir(data_dir: Path | str | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).expanduser()
    env_dir = (os.environ.get("ANTIGRAVITY_DATA_DIR") or "").strip()
    return Path(env_dir).expanduser() if env_dir else (Path.home() / ".gemini" / "antigravity")


def _normalize_antigravity_path(raw: str) -> str:
    local = _uri_to_local_path(raw)
    if not local:
        return ""
    expanded = os.path.expanduser(local)
    try:
        if os.path.exists(expanded):
            normalized = os.path.realpath(expanded)
        else:
            normalized = os.path.normpath(expanded)
    except OSError:
        normalized = os.path.normpath(expanded)
    normalized = normalized.replace("\\", "/")
    if len(normalized) > 1 and not (len(normalized) == 3 and normalized[1:3] == ":/"):
        normalized = normalized.rstrip("/")
    if sys.platform in ("darwin", "win32"):
        normalized = normalized.casefold()
    return normalized


def _path_containment_prefix_len(a: str, b: str) -> int:
    """Return matched prefix length if *a* and *b* are equal or parent/child, else 0."""
    if not a or not b:
        return 0
    if a == b:
        return len(a)
    if a == "/" and b.startswith("/"):
        return 1
    if b == "/" and a.startswith("/"):
        return 1
    if b.startswith(a + "/"):
        return len(a)
    if a.startswith(b + "/"):
        return len(b)
    return 0


def _sort_mtime_key(raw: Any) -> tuple[int, float, str]:
    if isinstance(raw, bool) or raw is None:
        return (0, 0.0, "")
    if isinstance(raw, (int, float)):
        return (1, float(raw), "")
    text = str(raw).strip()
    if not text:
        return (0, 0.0, "")
    try:
        return (1, float(text), "")
    except ValueError:
        return (0, 0.0, text)


def resolve_antigravity_workspace_folders(
    conversation_id: str | None = None,
    project_id: str | None = None,
    *,
    data_dir: Path | str | None = None,
) -> list[str]:
    """Read-only lookup of Antigravity Desktop workspace folder paths by conversation/project ID."""
    conv_id = (conversation_id or "").strip()
    proj_id = (project_id or "").strip()
    if not conv_id and not proj_id:
        return []

    base_dir = _resolve_antigravity_data_dir(data_dir)
    db_path = base_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return []

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.2)
        cur = conn.cursor()
        if conv_id:
            row = cur.execute(
                "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ? LIMIT 1",
                (conv_id,),
            ).fetchone()
            if row and row[0]:
                folders = _parse_workspace_uris_json(row[0])
                if folders:
                    return folders
        if proj_id:
            row = cur.execute(
                "SELECT workspace_uris FROM conversation_summaries "
                "WHERE project_id = ? AND workspace_uris != '' "
                "ORDER BY last_modified_time DESC LIMIT 1",
                (proj_id,),
            ).fetchone()
            if row and row[0]:
                folders = _parse_workspace_uris_json(row[0])
                if folders:
                    return folders
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return []


def resolve_antigravity_project_id(
    workspace_paths: str | list[str] | tuple[str, ...],
    *,
    data_dir: Path | str | None = None,
) -> str | None:
    """Read-only reverse lookup of Antigravity project_id from workspace folder path(s)."""
    if isinstance(workspace_paths, str):
        raw_paths = [workspace_paths]
    elif isinstance(workspace_paths, (list, tuple)):
        raw_paths = [p for p in workspace_paths if isinstance(p, str)]
    else:
        return None

    target_set: set[str] = set()
    for p in raw_paths:
        norm = _normalize_antigravity_path(p)
        if norm:
            target_set.add(norm)
    if not target_set:
        return None

    base_dir = _resolve_antigravity_data_dir(data_dir)
    db_path = base_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return None

    conn: sqlite3.Connection | None = None
    best_rank: tuple[int, int, tuple[int, float, str]] | None = None
    best_project_id: str | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.2)
        cur = conn.cursor()
        try:
            rows = cur.execute(
                "SELECT project_id, workspace_uris, last_modified_time "
                "FROM conversation_summaries "
                "WHERE project_id IS NOT NULL AND project_id != '' "
                "AND workspace_uris IS NOT NULL AND workspace_uris != '' "
                "AND COALESCE(source, '') != 'CORTEX_TRAJECTORY_SOURCE_CLI'"
            ).fetchall()
        except sqlite3.OperationalError:
            rows = cur.execute(
                "SELECT project_id, workspace_uris, last_modified_time "
                "FROM conversation_summaries "
                "WHERE project_id IS NOT NULL AND project_id != '' "
                "AND workspace_uris IS NOT NULL AND workspace_uris != ''"
            ).fetchall()

        for raw_pid, raw_uris, raw_mtime in rows:
            if not is_valid_antigravity_project_id(raw_pid):
                continue
            proj_id = str(raw_pid).strip()
            raw_folders = _parse_workspace_uris_json(raw_uris)
            if not raw_folders:
                continue
            row_folders: list[str] = []
            for f in raw_folders:
                nf = _normalize_antigravity_path(f)
                if nf and nf not in row_folders:
                    row_folders.append(nf)
            if not row_folders:
                continue
            row_set = set(row_folders)
            mtime_key = _sort_mtime_key(raw_mtime)

            rank: tuple[int, int, tuple[int, float, str]] | None = None
            if len(row_folders) == 1 and row_folders[0] in target_set:
                rank = (3, 0, mtime_key)
            elif len(row_folders) > 1 and target_set.issubset(row_set):
                extra_folders = len(row_set) - len(target_set)
                rank = (2, -extra_folders, mtime_key)
            else:
                best_prefix = 0
                for t_path in target_set:
                    for r_path in row_set:
                        plen = _path_containment_prefix_len(t_path, r_path)
                        if plen > best_prefix:
                            best_prefix = plen
                if best_prefix > 0:
                    rank = (1, best_prefix, mtime_key)

            if rank is not None and (best_rank is None or rank > best_rank):
                best_rank = rank
                best_project_id = proj_id
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return best_project_id


def consume_monitor_focus(
    home_override: Path | str | None,
    origin_key: str,
    *,
    focus_key: str | None = None,
) -> dict[str, Any] | None:
    """Read and atomically consume an unexpired focus directive for `origin_key` (or preferred `focus_key`)."""
    now = time.time()
    focus_path = _focus_file_path(home_override)
    with _FOCUS_LOCK:
        data = _read_focus_map(focus_path)
        candidate_keys: list[str] = []
        if focus_key and focus_key.strip():
            candidate_keys.append(focus_key.strip())
        if origin_key not in candidate_keys:
            candidate_keys.append(origin_key)
        if origin_key == "unknown" and "antigravity" not in candidate_keys:
            candidate_keys.append("antigravity")

        lookup_key = ""
        entry: dict[str, Any] | None = None
        for key in candidate_keys:
            cand = data.get(key)
            if _is_focus_valid(cand, now):
                lookup_key = key
                entry = cand
                break
        if not entry or not lookup_key:
            pruned = False
            for key in candidate_keys:
                if key in data and not _is_focus_valid(data.get(key), now):
                    del data[key]
                    pruned = True
            if pruned:
                atomic_write_json(focus_path, data)
            return None
        raw_workspace = entry.get("workspace")
        raw_conv_id = entry.get("conversation_id")
        raw_proj_id = entry.get("project_id")
        raw_proj_label = entry.get("project_label")
        workspace = str(raw_workspace).strip() if isinstance(raw_workspace, str) and raw_workspace.strip() else None
        conversation_id = str(raw_conv_id).strip() if isinstance(raw_conv_id, str) and raw_conv_id.strip() else None
        project_id = str(raw_proj_id).strip() if isinstance(raw_proj_id, str) and raw_proj_id.strip() else None
        project_label = str(raw_proj_label).strip() if isinstance(raw_proj_label, str) and raw_proj_label.strip() else None
        raw_folders = entry.get("workspace_folders")
        workspace_folders = (
            [str(f).strip() for f in raw_folders if isinstance(f, str) and str(f).strip()]
            if isinstance(raw_folders, list)
            else []
        )
        if not workspace_folders and (conversation_id or project_id):
            workspace_folders = resolve_antigravity_workspace_folders(
                conversation_id=conversation_id,
                project_id=project_id,
            )
        focus: dict[str, Any] = {
            "origin": str(entry.get("origin") or origin_key),
            "run_id": entry.get("run_id"),
            "task_id": entry.get("task_id"),
            "open_settings": bool(entry.get("open_settings", False)),
            "ts": float(entry["ts"]),
        }
        if workspace:
            focus["workspace"] = workspace
        if conversation_id:
            focus["conversation_id"] = conversation_id
        if project_id:
            focus["project_id"] = project_id
        if project_label:
            focus["project_label"] = project_label
        if workspace_folders:
            focus["workspace_folders"] = workspace_folders
        del data[lookup_key]
        if lookup_key in ("antigravity", "antigravity_desktop") and "unknown" in data:
            unk_item = data.get("unknown")
            if isinstance(unk_item, dict) and unk_item.get("ts") == entry.get("ts"):
                del data["unknown"]
        elif lookup_key == "unknown" and "antigravity" in data:
            ag_item = data.get("antigravity")
            if isinstance(ag_item, dict) and ag_item.get("ts") == entry.get("ts"):
                del data["antigravity"]
        atomic_write_json(focus_path, data)
        return focus


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _live_pid(data: dict[str, Any]) -> int | None:
    raw_pid = data.get("pid")
    if isinstance(raw_pid, bool) or not isinstance(raw_pid, int) or raw_pid <= 0:
        return None
    return raw_pid if platform_utils.pid_alive(raw_pid) else None


def _read_overlay_mounted_hosts(home_override: Path | str | None) -> list[str]:
    """Lightweight file-only read of mounted overlay hosts without any network probing."""
    status_data = _read_json_dict(get_overlay_status_path(home_override))
    if not status_data:
        return []
    lock_data = _read_json_dict(get_overlay_lock_path(home_override))
    daemon_pid = _live_pid(lock_data) or _live_pid(status_data)
    if daemon_pid is None:
        return []
    raw_mounted = status_data.get("mounted_hosts")
    if not isinstance(raw_mounted, list):
        return []
    return [
        str(h)
        for h in raw_mounted
        if isinstance(h, str) and h in SUPPORTED_OVERLAY_HOSTS
    ]


def _status_summary(
    params: dict[str, Any],
    home_override: Path | str | None,
    origin: str | None = None,
) -> dict[str, Any]:
    resolved_origin = resolve_origin(origin)
    runs = list_runs(limit=_limit(params), home_override=home_override, origin=resolved_origin)
    active = [row for row in runs if row.get("status") in ACTIVE_STATUSES]
    latest = runs[0] if runs else None
    cfg = load_monitor_config(home_override=home_override)
    return {
        "origin": resolved_origin,
        "active_count": len(active),
        "total_runs": len(runs),
        "active_runs": [
            {
                "run_id": row.get("run_id"),
                "run_name": row.get("run_name"),
                "status": row.get("status"),
                "completed_count": row.get("completed_count"),
                "task_count": row.get("task_count"),
            }
            for row in active
        ],
        "latest_run": (
            None
            if latest is None
            else {
                "run_id": latest.get("run_id"),
                "run_name": latest.get("run_name"),
                "status": latest.get("status"),
            }
        ),
        "monitor_config_summary": {
            "hide_ide_statusbar_when_mounted": bool(cfg["capsule"]["hide_ide_statusbar_when_mounted"]),
            "auto_open_on_new_run": bool(cfg["view"]["auto_open_on_new_run"]),
            "open_file_column": str(cfg["view"]["open_file_column"]),
            "capsule_enabled": bool(cfg["capsule"]["enabled"]),
            "language": str(cfg["appearance"]["language"]),
        },
        "overlay_mounted_hosts": _read_overlay_mounted_hosts(home_override),
    }


def handle_request(
    req: dict[str, Any],
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Dispatch one request frame. Protocol and runtime errors become ok=false."""
    req_id = req.get("id") if isinstance(req, dict) else None
    try:
        resolved_origin = resolve_origin(origin)
        if not isinstance(req, dict):
            raise ValueError("request must be a JSON object")
        method = req.get("method")
        if not isinstance(method, str) or not method:
            raise ValueError("missing method")
        params = req.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ValueError("params must be an object")

        if method == "status_summary":
            data: Any = _status_summary(params, home_override, origin=resolved_origin)
        elif method == "app_list_runs":
            runs = list_runs(limit=_limit(params), home_override=home_override, origin=resolved_origin)
            ws_filter = resolve_workspace_filter(
                workspace_file=params.get("workspace_file"),
                workspace_folders=params.get("workspace_folders"),
                home_override=home_override,
                origin=resolved_origin,
            )
            data = {
                "origin": resolved_origin,
                "runs": runs,
                "matched_project_keys": ws_filter["matched_project_keys"],
                "matched_paths": ws_filter["matched_paths"],
                "workspace_label": ws_filter["workspace_label"],
            }
        elif method == "app_list_external_sessions":
            scan_kwargs: dict[str, Any] = {
                "home_override": home_override,
                "origin": resolved_origin,
            }
            if params.get("max_age_seconds") not in (None, ""):
                scan_kwargs["max_age_seconds"] = int(params["max_age_seconds"])
            data = list_external_sessions(**scan_kwargs)
        elif method == "app_get_run_detail":
            _require_params(params, _REQUIRED_PARAMS[method])
            data = get_run_live_detail(
                str(params["run_id"]),
                home_override=home_override,
                origin=resolved_origin,
            )
        elif method == "app_get_task_diff":
            _require_params(params, _REQUIRED_PARAMS[method])
            data = get_task_artifacts(
                str(params["run_id"]),
                str(params["task_id"]),
                home_override=home_override,
                origin=resolved_origin,
            )
        elif method == "app_get_handoff":
            _require_params(params, _REQUIRED_PARAMS[method])
            run_id = security.validate_safe_id(str(params["run_id"]), label="run_id")
            prompt = build_handoff(
                run_id,
                home_override=home_override,
                origin=resolved_origin,
            )
            target = resolve_run_handoff_target(
                run_id,
                home_override=home_override,
                origin=resolved_origin,
            )
            data = {
                "run_id": run_id,
                "handoff_prompt": prompt,
                "target_workspace": target.get("target_workspace", ""),
                "target_project_label": target.get("target_project_label", ""),
                "target_project_id": target.get("target_project_id"),
            }
        elif method == "app_create_acceptance_session":
            _require_params(params, _REQUIRED_PARAMS[method])
            run_id = security.validate_safe_id(str(params["run_id"]), label="run_id")
            raw_prompt = params.get("prompt")
            if raw_prompt is not None and not isinstance(raw_prompt, str):
                raise ValueError("prompt must be a string")
            data = create_manual_acceptance_conversation(
                run_id,
                home_override=home_override,
                origin=resolved_origin,
                handoff_prompt=raw_prompt,
            )
        elif method == "app_kill_run":
            _require_params(params, _REQUIRED_PARAMS[method])
            data = kill_run_process(
                str(params["run_id"]),
                home_override=home_override,
                origin=resolved_origin,
            )
        elif method == "app_get_control_state":
            pause_state = security.get_writes_paused_state(home_override)
            active_locks = get_active_resource_locks(
                home_override=home_override,
                origin=resolved_origin,
            )
            data = {
                "runtime_version": __version__,
                "pause_writes": pause_state,
                "active_locks": active_locks,
                "resource_locks": active_locks,
            }
        elif method == "app_set_pause_writes":
            raw_paused = params.get("paused")
            if not isinstance(raw_paused, bool):
                raise ValueError("app_set_pause_writes requires boolean 'paused'")
            reason = str(params.get("reason") or "")
            state = security.set_writes_paused(
                raw_paused,
                reason=reason,
                home_override=home_override,
            )
            data = {"pause_writes": state, **state}
        elif method == "app_rollback_run":
            _require_params(params, _REQUIRED_PARAMS[method])
            run_id = str(params["run_id"])
            raw_task_id = params.get("task_id")
            raw_repo = params.get("repo")
            task_id = str(raw_task_id).strip() if raw_task_id not in (None, "") else None
            repo = str(raw_repo).strip() if raw_repo not in (None, "") else None
            data = DispatcherEngine(
                home_override=home_override,
                origin=resolved_origin,
            ).rollback_run(
                run_id,
                task_id=task_id,
                repo=repo,
            )
        elif method == "app_reply_task":
            _require_params(params, _REQUIRED_PARAMS[method])
            run_id = security.validate_safe_id(str(params["run_id"]), label="run_id")
            task_id = security.validate_safe_id(str(params["task_id"]), label="task_id")
            raw_answer = params.get("answer")
            if raw_answer is not None and not isinstance(raw_answer, str):
                raise ValueError("answer must be a string")
            raw_option_id = params.get("option_id")
            if raw_option_id is not None:
                if isinstance(raw_option_id, bool) or not isinstance(raw_option_id, (str, int)):
                    raise ValueError("option_id must be a string")
                option_id: str | None = str(raw_option_id)
            else:
                option_id = None
            raw_origin = params.get("origin")
            if raw_origin is not None:
                if not isinstance(raw_origin, str):
                    raise ValueError(f"Invalid origin identifier: {raw_origin!r}")
                target_origin = (
                    normalize_origin(raw_origin, strict=True)
                    if raw_origin.strip()
                    else resolved_origin
                )
            else:
                target_origin = resolved_origin
            data = DispatcherEngine(
                home_override=home_override,
                origin=target_origin,
            ).reply_task(
                run_id,
                task_id,
                answer=raw_answer,
                option_id=option_id,
                abort=bool(params.get("abort", False)),
                escalate=bool(params.get("escalate", False)),
                replied_by="ide",
                detach=True,
            )
        elif method == "app_get_monitor_config":
            data = load_monitor_config(home_override=home_override)
        elif method == "app_update_monitor_config":
            patch = extract_monitor_config_patch(params)
            data = save_monitor_config(patch, home_override=home_override)
        elif method == "app_reset_monitor_config":
            data = reset_monitor_config(home_override=home_override)
        elif method == "app_get_overlay_diagnostics":
            data = get_overlay_diagnostics(home_override=home_override)
        elif method == "app_authorize_overlay_host":
            _require_params(params, _REQUIRED_PARAMS[method])
            raw_host = params.get("host")
            if not isinstance(raw_host, str) or not raw_host.strip():
                raise ValueError("host must be a non-empty string")
            data = authorize_overlay_host(raw_host.strip(), home_override=home_override)
        elif method == "app_consume_monitor_focus":
            data = {
                "origin": resolved_origin,
                "focus": consume_monitor_focus(home_override, resolved_origin),
            }
        else:
            raise ValueError(f"unknown method: {method}")
        return {"id": req_id, "ok": True, "data": security.redact_deep(data)}
    except Exception as exc:
        return {"id": req_id, "ok": False, "error": security.redact_secrets(str(exc))}


def serve_stdio(
    stdin: TextIO,
    stdout: TextIO,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> int:
    """Read NDJSON requests until EOF. Blank lines are ignored. Always returns 0 on EOF."""
    resolved_origin = resolve_origin(origin)
    lease_keeper = OverlayOwnerLeaseKeeper(
        "ide_bridge",
        os.getpid(),
        home_override=home_override,
        spawn_if_needed=True,
        register_fn=register_overlay_owner,
        unregister_fn=unregister_overlay_owner,
    )
    lease_keeper.start()
    try:
        for raw in stdin:
            line = raw.strip()
            if not line:
                continue
            req_id: Any = None
            try:
                parsed = json.loads(line)
                if not isinstance(parsed, dict):
                    raise ValueError("request must be a JSON object")
                req_id = parsed.get("id")
                response = handle_request(parsed, home_override=home_override, origin=resolved_origin)
            except Exception as exc:
                print(f"ide_bridge: {exc}", file=sys.stderr)
                response = {"id": req_id, "ok": False, "error": str(exc)}
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
    finally:
        lease_keeper.stop()
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="castrun.ide_bridge")
    parser.add_argument("--home", default=None, help="castrun home directory override")
    parser.add_argument(
        "--origin",
        default=None,
        help="Dispatch client origin override (antigravity|cursor|codebuddy)",
    )
    args = parser.parse_args(argv)
    home: Path | None = Path(args.home).expanduser() if args.home else None
    resolved_origin = resolve_origin(args.origin)
    sys.exit(serve_stdio(sys.stdin, sys.stdout, home_override=home, origin=resolved_origin))


if __name__ == "__main__":
    main()
