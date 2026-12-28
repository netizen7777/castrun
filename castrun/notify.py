"""Completion notifications: macOS banners plus a fresh acceptance session."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import platform_utils, security
from .config import load_config
from .i18n import t
from .models import RunManifest, TaskQuestion
from .monitor_config import get_monitor_config_path, load_monitor_config
from .origin import normalize_origin, resolve_origin

if TYPE_CHECKING:
    from .store import RunStore

_CHAT_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_CURSOR_SESSION_ENV = ("CURSOR_CONVERSATION_ID", "CURSOR_REQUEST_ID")


def parse_chat_id(stdout: str) -> str | None:
    """Return the chat id printed by `agent create-chat`."""
    for line in reversed(stdout.splitlines()):
        token = line.strip()
        if _CHAT_ID_RE.match(token):
            return token
    return None


def _cursor_child_env() -> dict[str, str]:
    """Copy the environment without the caller's Cursor session ids."""
    env = os.environ.copy()
    for key in _CURSOR_SESSION_ENV:
        env.pop(key, None)
    return env


def _acceptance_workspace(manifest: RunManifest) -> str:
    for route in manifest.routes:
        path = (route.workspace_path or "").strip()
        if path:
            return path
    return ""


def send_macos_notification(
    title: str,
    subtitle: str,
    message: str,
    sound: str = "Glass",
) -> tuple[bool, str | None]:
    """Send a native macOS notification banner using osascript argv parameters."""
    if os.environ.get("CASTRUN_DISABLE_NOTIFY") == "1":
        return False, "disabled"
    if sys.platform != "darwin":
        return False, "unsupported_platform"

    if sound:
        script = (
            "on run argv\n"
            "  display notification (item 3 of argv) with title (item 1 of argv) "
            "subtitle (item 2 of argv) sound name (item 4 of argv)\n"
            "end run\n"
        )
        args = ["osascript", "-e", script, title, subtitle, message, sound]
    else:
        script = (
            "on run argv\n"
            "  display notification (item 3 of argv) with title (item 1 of argv) "
            "subtitle (item 2 of argv)\n"
            "end run\n"
        )
        args = ["osascript", "-e", script, title, subtitle, message]

    try:
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except Exception as exc:
        return False, str(exc)

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        return False, err or f"osascript exited with {proc.returncode}"
    return True, None


def _resolve_antigravity_data_dir(data_dir: Path | str | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).expanduser()
    env_dir = (os.environ.get("ANTIGRAVITY_DATA_DIR") or "").strip()
    return Path(env_dir).expanduser() if env_dir else (Path.home() / ".gemini" / "antigravity")


def _scrub_csrf(text: str, tokens: list[str] | tuple[str, ...] | set[str]) -> str:
    cleaned = str(text or "")
    for tok in tokens:
        if tok:
            cleaned = cleaned.replace(tok, "[REDACTED]")
    return security.redact_secrets(cleaned)


def _extract_run_workspace_paths(manifest: RunManifest) -> list[str]:
    paths: list[str] = []
    for route in manifest.routes:
        p = (route.workspace_path or "").strip()
        if p and p not in paths:
            paths.append(p)
    for task in manifest.plan.tasks:
        p = (task.workspace or "").strip()
        if p and p not in paths:
            paths.append(p)
    return paths


def discover_live_antigravity_hub_endpoints(
    *,
    data_dir: Path | str | None = None,
) -> list[tuple[str, str]]:
    """Scan `<antigravity_data_dir>/daemon/hub_*.json` for live LS endpoints."""
    daemon_dir = _resolve_antigravity_data_dir(data_dir) / "daemon"
    if not daemon_dir.is_dir():
        return []

    candidates: list[tuple[int, float, str, str]] = []
    for path in daemon_dir.glob("hub_*.json"):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        pid = raw.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            continue
        if not platform_utils.pid_alive(pid):
            continue
        port = raw.get("httpPort")
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            continue
        csrf = raw.get("csrfToken")
        if not isinstance(csrf, str) or not csrf.strip():
            continue
        is_hub = 1 if raw.get("subclientType") == "hub" else 0
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        candidates.append((is_hub, mtime, f"127.0.0.1:{port}", csrf.strip()))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    endpoints: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for _, _, addr, csrf in candidates:
        key = (addr, csrf)
        if key not in seen:
            seen.add(key)
            endpoints.append(key)
    return endpoints


def resolve_run_antigravity_project_id(
    manifest: RunManifest,
    *,
    explicit_project_id: str | None = None,
    allow_env_fallback: bool = True,
    data_dir: Path | str | None = None,
) -> str | None:
    """Resolve the Antigravity project_id for a run while preventing cross-project env leaks."""
    from .ide_bridge import (
        _normalize_antigravity_path,
        _path_containment_prefix_len,
        is_valid_antigravity_project_id,
        resolve_antigravity_project_id,
        resolve_antigravity_workspace_folders,
    )

    if is_valid_antigravity_project_id(explicit_project_id):
        return str(explicit_project_id).strip()

    manifest_pid = getattr(manifest, "antigravity_project_id", None)
    if is_valid_antigravity_project_id(manifest_pid):
        return str(manifest_pid).strip()

    run_workspace_paths = _extract_run_workspace_paths(manifest)
    if run_workspace_paths:
        resolved = resolve_antigravity_project_id(run_workspace_paths, data_dir=data_dir)
        if is_valid_antigravity_project_id(resolved):
            return str(resolved).strip()

    if allow_env_fallback:
        env_pid = (os.environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
        if is_valid_antigravity_project_id(env_pid):
            if run_workspace_paths:
                env_folders = resolve_antigravity_workspace_folders(
                    project_id=env_pid,
                    data_dir=data_dir,
                )
                if env_folders:
                    norm_run = [p for p in (_normalize_antigravity_path(x) for x in run_workspace_paths) if p]
                    norm_env = [p for p in (_normalize_antigravity_path(x) for x in env_folders) if p]
                    has_overlap = any(
                        _path_containment_prefix_len(rp, ep) > 0
                        for rp in norm_run
                        for ep in norm_env
                    )
                    if not has_overlap:
                        return None
            return env_pid

    return None


def _create_acceptance_conversation_detailed(
    manifest: RunManifest,
    handoff_prompt: str,
    config: dict[str, Any],
    *,
    project_id: str | None = None,
    require_project_id: bool = False,
    data_dir: Path | str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Internal helper returning `(conversation_id, error, reason)`."""
    if os.environ.get("CASTRUN_DISABLE_NOTIFY") == "1":
        return None, "disabled", "disabled"

    resolved_project_id = resolve_run_antigravity_project_id(
        manifest,
        explicit_project_id=project_id,
        allow_env_fallback=not require_project_id,
        data_dir=data_dir,
    )
    if require_project_id and not resolved_project_id:
        return None, "project_id_unresolved", "project_id_unresolved"

    endpoints: list[tuple[str, str]] = []
    seen_endpoints: set[tuple[str, str]] = set()
    env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    env_csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if env_addr and env_csrf:
        key = (env_addr, env_csrf)
        endpoints.append(key)
        seen_endpoints.add(key)
    for ep in discover_live_antigravity_hub_endpoints(data_dir=data_dir):
        if ep not in seen_endpoints:
            endpoints.append(ep)
            seen_endpoints.add(ep)

    if not endpoints:
        return None, "missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN", "ls_unreachable"

    auto_cfg = (config.get("notifications") or {}).get("auto_conversation") or {}
    model = str(auto_cfg.get("model") or "flash")
    raw_tags = auto_cfg.get("tags")
    tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, list) else ["castrun", "acceptance"]

    payload: dict[str, Any] = {
        "title": t(
            "notify.acceptance_title",
            run_name=manifest.run_name,
            run_id=manifest.run_id,
        ),
        "model": model,
        "tags": tags,
        "prompt": [{"text": handoff_prompt}],
    }
    if resolved_project_id:
        payload["projectId"] = resolved_project_id

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    all_csrfs = [csrf for _, csrf in endpoints]
    # CRITICAL: Bypass HTTP_PROXY / HTTPS_PROXY for local loopback LS calls.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    last_err: str | None = None
    for ls_addr, csrf in endpoints:
        url = f"http://{ls_addr}/product.v1.ConversationService/CreateConversation"
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
        )
        try:
            with opener.open(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            last_err = _scrub_csrf(f"HTTP {exc.code}: {err_body}", all_csrfs)
            if exc.code in (401, 403):
                continue
            return None, last_err, "create_conversation_failed"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = _scrub_csrf(str(exc), all_csrfs)
            continue
        except Exception as exc:
            return None, _scrub_csrf(str(exc), all_csrfs), "create_conversation_failed"

        try:
            data = json.loads(raw)
            conv = data.get("conversation") or {}
            conv_id = conv.get("id")
            if not conv_id:
                return (
                    None,
                    _scrub_csrf(f"missing conversation.id in response: {raw[:200]}", all_csrfs),
                    "create_conversation_failed",
                )
            return str(conv_id), None, None
        except Exception as exc:
            return None, _scrub_csrf(f"invalid JSON response: {exc}", all_csrfs), "create_conversation_failed"

    return None, _scrub_csrf(last_err or "all Antigravity LS endpoints failed", all_csrfs), "ls_unreachable"


def create_acceptance_conversation(
    manifest: RunManifest,
    handoff_prompt: str,
    config: dict[str, Any],
    *,
    project_id: str | None = None,
    require_project_id: bool = False,
    data_dir: Path | str | None = None,
) -> tuple[str | None, str | None]:
    """Create a fresh Antigravity conversation via local ConversationService HTTP+JSON API."""
    conv_id, err, _ = _create_acceptance_conversation_detailed(
        manifest,
        handoff_prompt,
        config,
        project_id=project_id,
        require_project_id=require_project_id,
        data_dir=data_dir,
    )
    return conv_id, err


_DEFAULT_CREATE_ACCEPTANCE_CONVERSATION = create_acceptance_conversation


def _resolve_manifest_handoff_target(
    manifest: RunManifest,
    *,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    ws_paths = _extract_run_workspace_paths(manifest)
    target_workspace = ws_paths[0] if ws_paths else ""
    label = Path(target_workspace).name if target_workspace else ""
    target_project_label = label or target_workspace or manifest.run_name
    target_project_id = resolve_run_antigravity_project_id(
        manifest,
        allow_env_fallback=False,
        data_dir=data_dir,
    )
    return {
        "target_workspace": target_workspace,
        "target_project_label": target_project_label,
        "target_project_id": target_project_id,
    }


def resolve_run_handoff_target(
    run_id: str,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Resolve target workspace, display label, and Antigravity project_id for a run."""
    from .store import RunStore

    safe_run_id = security.validate_safe_id(run_id, label="run_id")
    resolved_origin = resolve_origin(origin)
    store = RunStore(home_override=home_override, origin=resolved_origin)
    manifest = store.load_manifest(safe_run_id)
    return _resolve_manifest_handoff_target(manifest, data_dir=data_dir)


def create_manual_acceptance_conversation(
    run_id: str,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    handoff_prompt: str | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Create an Antigravity acceptance conversation for a specific run without env fallback."""
    from .store import RunStore

    safe_run_id = security.validate_safe_id(run_id, label="run_id")
    resolved_origin = resolve_origin(origin)
    store = RunStore(home_override=home_override, origin=resolved_origin)
    manifest = store.load_manifest(safe_run_id)
    config = load_config(home_override=home_override)
    target = _resolve_manifest_handoff_target(manifest, data_dir=data_dir)
    target_project_id = target["target_project_id"]

    if not target_project_id:
        return {
            "ok": False,
            "run_id": safe_run_id,
            "reason": "project_id_unresolved",
            "error": (
                f"Unable to resolve Antigravity project_id for run '{safe_run_id}' "
                f"(workspace: {target['target_workspace'] or 'unknown'})"
            ),
            "target_workspace": target["target_workspace"],
            "target_project_label": target["target_project_label"],
            "target_project_id": None,
        }

    prompt_text = handoff_prompt
    if not prompt_text:
        from .cli import build_handoff

        prompt_text = build_handoff(
            safe_run_id,
            home_override=home_override,
            origin=resolved_origin,
        )

    if create_acceptance_conversation is _DEFAULT_CREATE_ACCEPTANCE_CONVERSATION:
        conv_id, err, failure_reason = _create_acceptance_conversation_detailed(
            manifest,
            prompt_text,
            config,
            project_id=target_project_id,
            require_project_id=True,
            data_dir=data_dir,
        )
    else:
        conv_id, err = create_acceptance_conversation(
            manifest,
            prompt_text,
            config,
            project_id=target_project_id,
            require_project_id=True,
            data_dir=data_dir,
        )
        if err == "disabled":
            failure_reason = "disabled"
        elif err == "missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN":
            failure_reason = "ls_unreachable"
        else:
            failure_reason = "create_conversation_failed"

    if conv_id and not err:
        return {
            "ok": True,
            "run_id": safe_run_id,
            "conversation_id": conv_id,
            "project_id": target_project_id,
            "target_workspace": target["target_workspace"],
            "target_project_label": target["target_project_label"],
            "target_project_id": target_project_id,
        }
    return {
        "ok": False,
        "run_id": safe_run_id,
        "reason": failure_reason or "create_conversation_failed",
        "error": err or "failed to create acceptance conversation",
        "target_workspace": target["target_workspace"],
        "target_project_label": target["target_project_label"],
        "target_project_id": target_project_id,
    }


def create_cursor_acceptance_conversation(
    manifest: RunManifest,
    handoff_prompt: str,
    store: RunStore,
) -> tuple[str | None, str | None]:
    """Open a new Cursor chat and start acceptance without waiting for it to finish."""
    if os.environ.get("CASTRUN_DISABLE_NOTIFY") == "1":
        return None, "disabled"

    child_env = _cursor_child_env()
    try:
        proc = subprocess.run(
            ["agent", "create-chat"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            env=child_env,
            check=False,
        )
    except Exception as exc:
        return None, str(exc)

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        return None, err or f"agent create-chat exited with {proc.returncode}"

    chat_id = parse_chat_id(proc.stdout or "")
    if not chat_id:
        snippet = (proc.stdout or "").strip()[:200]
        return None, f"missing chat id in agent create-chat output: {snippet}"

    cmd = ["agent", "--resume", chat_id, "-p", "--trust"]
    workspace = _acceptance_workspace(manifest)
    if workspace:
        cmd.extend(["--workspace", workspace])
    cmd.append(handoff_prompt)

    log_path = store.run_dir(manifest.run_id) / "acceptance.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_f = log_path.open("w", encoding="utf-8")
    try:
        subprocess.Popen(
            cmd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            **platform_utils.subprocess_group_kwargs(detached=True),
        )
    except Exception as exc:
        return chat_id, t("notify.cursor_spawn_failed", error=exc)
    finally:
        log_f.close()
    return chat_id, None


def _summarize_manifest_for_banner(manifest: RunManifest) -> tuple[str, str]:
    total = len(manifest.plan.tasks)
    ok_cnt = sum(1 for r in manifest.results.values() if r.status == "completed")
    fail_cnt = sum(1 for r in manifest.results.values() if r.status != "completed")
    total_dur = round(sum(r.duration_seconds for r in manifest.results.values()), 1)
    changed_cnt = sum(
        len(files)
        for r in manifest.results.values()
        for files in r.changed_files.values()
    )
    subtitle = t(
        "notify.banner_subtitle",
        run_name=manifest.run_name,
        status=manifest.status,
    )
    msg = t(
        "notify.banner_summary",
        ok=ok_cnt,
        total=total,
        fail=fail_cnt,
        changed=changed_cnt,
        duration=total_dur,
    )
    return subtitle, msg


def notify_run_complete(
    manifest: RunManifest,
    handoff_prompt: str,
    config: dict[str, Any],
    is_detached: bool,
    store: RunStore,
) -> dict[str, Any]:
    """Trigger configured completion notifications and persist result to notifications.json."""
    notif_cfg = config.get("notifications") or {}
    auto_cfg = notif_cfg.get("auto_conversation") or {}

    auto_conv_id: str | None = None
    auto_conv_err: str | None = None
    auto_enabled = bool(auto_cfg.get("enabled", True))
    only_on_detach = bool(auto_cfg.get("only_on_detach", True))
    origin = normalize_origin(manifest.origin, strict=False) if (manifest.origin or "").strip() else resolve_origin(None)

    if auto_enabled and (is_detached or not only_on_detach):
        if origin == "cursor":
            auto_conv_id, auto_conv_err = create_cursor_acceptance_conversation(
                manifest=manifest,
                handoff_prompt=handoff_prompt,
                store=store,
            )
        elif origin == "antigravity":
            auto_conv_id, auto_conv_err = create_acceptance_conversation(
                manifest=manifest,
                handoff_prompt=handoff_prompt,
                config=config,
            )

    macos_ok = False
    macos_err: str | None = None
    should_notify = bool(notif_cfg.get("macos", True))
    sound = str(notif_cfg.get("sound") or "Glass")
    home_override = getattr(store, "home_override", None)
    if get_monitor_config_path(home_override).is_file():
        try:
            integrations = load_monitor_config(home_override=home_override).get("integrations") or {}
            if manifest.status == "completed":
                should_notify = bool(integrations.get("notify_on_complete", True))
            else:
                should_notify = bool(integrations.get("notify_on_fail", True))
            if not bool(integrations.get("notify_sound", True)):
                sound = ""
        except Exception:
            pass

    if should_notify:
        subtitle, msg = _summarize_manifest_for_banner(manifest)
        if auto_conv_id and origin == "cursor":
            msg = t("notify.banner_cursor_session_suffix", message=msg)
        elif auto_conv_id:
            msg = t("notify.banner_auto_session_suffix", message=msg)
        macos_ok, macos_err = send_macos_notification(
            title=t("notify.banner_title"),
            subtitle=subtitle,
            message=msg,
            sound=sound,
        )

    record = {
        "run_id": manifest.run_id,
        "status": manifest.status,
        "is_detached": is_detached,
        "macos_ok": macos_ok,
        "macos_error": macos_err,
        "origin": origin,
        "auto_conversation_id": auto_conv_id,
        "auto_conversation_error": auto_conv_err,
        "notified_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    store.save_notifications(manifest.run_id, record)
    return record


def notify_run_needs_input(
    manifest: RunManifest,
    task_id: str,
    question: TaskQuestion,
    config: dict[str, Any],
) -> tuple[bool, str | None]:
    """Send a macOS notification banner when a task pauses in needs_input state."""
    if os.environ.get("CASTRUN_DISABLE_NOTIFY") == "1":
        return False, "disabled"

    notif_cfg = (config or {}).get("notifications") or {}
    if "macos_banner" in notif_cfg and notif_cfg["macos_banner"] is not None:
        enabled = bool(notif_cfg["macos_banner"])
    else:
        enabled = bool(notif_cfg.get("macos", True))
    if not enabled:
        return False, "disabled"

    raw_sound = notif_cfg.get("sound", "Glass")
    sound = str(raw_sound) if raw_sound is not None else "Glass"
    title = t("notify.needs_input_title")
    subtitle = t(
        "notify.needs_input_subtitle",
        run_name=manifest.run_name,
        task_id=task_id,
    )
    message = t(
        "notify.needs_input_summary",
        task_id=task_id,
        question=(question.question or "")[:120],
    )
    return send_macos_notification(
        title=title,
        subtitle=subtitle,
        message=message,
        sound=sound,
    )
