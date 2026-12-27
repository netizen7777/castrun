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
from typing import TYPE_CHECKING, Any

from . import platform_utils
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


def create_acceptance_conversation(
    manifest: RunManifest,
    handoff_prompt: str,
    config: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Create a fresh Antigravity conversation via local ConversationService HTTP+JSON API."""
    if os.environ.get("CASTRUN_DISABLE_NOTIFY") == "1":
        return None, "disabled"

    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if not ls_addr or not csrf:
        return None, "missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN"

    auto_cfg = (config.get("notifications") or {}).get("auto_conversation") or {}
    model = str(auto_cfg.get("model") or "flash")
    raw_tags = auto_cfg.get("tags")
    tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else ["castrun", "acceptance"]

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
    if project_id:
        payload["projectId"] = project_id

    url = f"http://{ls_addr}/product.v1.ConversationService/CreateConversation"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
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

    # CRITICAL: Bypass HTTP_PROXY / HTTPS_PROXY for local loopback LS calls.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        return None, f"HTTP {exc.code}: {err_body}"
    except Exception as exc:
        return None, str(exc)

    try:
        data = json.loads(raw)
        conv = data.get("conversation") or {}
        conv_id = conv.get("id")
        if not conv_id:
            return None, f"missing conversation.id in response: {raw[:200]}"
        return str(conv_id), None
    except Exception as exc:
        return None, f"invalid JSON response: {exc}"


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
