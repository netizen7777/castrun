"""Cross-platform overlay host CDP probing, JSONC argv patching, and daemon lease lock."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import platform_utils
from .config import atomic_write_json, get_home_dir, parse_jsonc
from .i18n import t
from .monitor_config import (
    SUPPORTED_OVERLAY_HOSTS,
    load_monitor_config,
    save_monitor_config,
)

DEFAULT_DEBUG_PORT_KEY = "remote-debugging-port"
DEFAULT_DEBUG_PORT_VALUE = "0"
DEFAULT_HTTP_PROBE_TIMEOUT = 0.4
DEFAULT_OVERLAY_LEASE_INTERVAL_SECONDS = 30.0
_OVERLAY_LOCK_MUTEX_STALE_SECONDS = 5.0
_OVERLAY_LOCK_MUTEX_WAIT_SECONDS = 1.5


@dataclass(frozen=True)
class HostPlatformPaths:
    host_id: str
    label: str
    origin: str
    devtools_port_candidates: tuple[Path, ...]
    argv_json_path: Path
    app_install_candidates: tuple[Path, ...]


_HOST_METADATA: dict[str, dict[str, Any]] = {
    "antigravity_desktop": {
        "label": "Antigravity Desktop",
        "origin": "antigravity",
        "app_names": ("Antigravity",),
        "argv_dir": ".antigravity",
        "mac_apps": ("Antigravity.app",),
        "linux_bins": ("antigravity",),
    },
    "antigravity_ide": {
        "label": "Antigravity IDE",
        "origin": "antigravity",
        "app_names": ("Antigravity IDE",),
        "argv_dir": ".antigravity-ide",
        "mac_apps": ("Antigravity IDE.app",),
        "linux_bins": ("antigravity-ide",),
    },
    "cursor": {
        "label": "Cursor",
        "origin": "cursor",
        "app_names": ("Cursor",),
        "argv_dir": ".cursor",
        "mac_apps": ("Cursor.app",),
        "linux_bins": ("cursor",),
    },
    "codebuddy": {
        "label": "CodeBuddy",
        "origin": "codebuddy",
        "app_names": ("CodeBuddy CN", "CodeBuddy"),
        "argv_dir": ".codebuddy",
        "argv_dirs": (".codebuddycn", ".codebuddy"),
        "mac_apps": ("CodeBuddy CN.app", "WorkBuddy Code CN.app", "CodeBuddy.app"),
        "linux_bins": ("codebuddy", "codebuddy-cn"),
    },
    "vscode": {
        "label": "VS Code",
        "origin": "vscode",
        "app_names": ("Code",),
        "argv_dir": ".vscode",
        "mac_apps": ("Visual Studio Code.app",),
        "linux_bins": ("code",),
    },
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_platform(platform_name: str | None) -> str:
    raw = (platform_name if platform_name is not None else sys.platform).strip().lower()
    if raw in ("darwin", "macos", "mac"):
        return "darwin"
    if raw in ("win32", "windows", "nt"):
        return "win32"
    return "linux"


def _validate_host_id(host_id: str) -> str:
    if not isinstance(host_id, str) or host_id not in SUPPORTED_OVERLAY_HOSTS:
        supported = ", ".join(SUPPORTED_OVERLAY_HOSTS)
        raise ValueError(f"Unsupported overlay host {host_id!r}. Supported hosts: {supported}")
    return host_id


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def _resolve_argv_json_path(home: Path, meta: Mapping[str, Any]) -> Path:
    """Resolve host argv.json, preferring an existing variant dir (e.g. .codebuddycn)."""
    candidates = tuple(meta.get("argv_dirs") or (meta["argv_dir"],))
    for dirname in candidates:
        cand_file = home / dirname / "argv.json"
        if cand_file.is_file():
            return cand_file
    for dirname in candidates:
        cand_dir = home / dirname
        if cand_dir.is_dir():
            return cand_dir / "argv.json"
    return home / meta["argv_dir"] / "argv.json"


def _resolve_argv_install_dirs(home: Path, meta: Mapping[str, Any]) -> tuple[Path, ...]:
    candidates = tuple(meta.get("argv_dirs") or (meta["argv_dir"],))
    return tuple(home / dirname for dirname in candidates)


def get_host_candidates(
    platform_name: str | None = None,
    home_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, HostPlatformPaths]:
    """Return cross-platform DevToolsActivePort and argv.json paths for all 5 supported hosts."""
    plat = _normalize_platform(platform_name)
    env_map: Mapping[str, str] = os.environ if env is None else env

    if home_dir is not None:
        home = Path(home_dir)
    elif plat == "win32":
        raw_profile = env_map.get("USERPROFILE", "").strip()
        home = Path(raw_profile) if raw_profile else Path.home()
    else:
        raw_home = env_map.get("HOME", "").strip()
        home = Path(raw_home) if raw_home else Path.home()

    result: dict[str, HostPlatformPaths] = {}

    if plat == "darwin":
        app_support = home / "Library" / "Application Support"
        for host_id in SUPPORTED_OVERLAY_HOSTS:
            meta = _HOST_METADATA[host_id]
            port_cands = tuple(app_support / name / "DevToolsActivePort" for name in meta["app_names"])
            argv_path = _resolve_argv_json_path(home, meta)
            install_cands = tuple(
                [
                    *(Path("/Applications") / app for app in meta["mac_apps"]),
                    *(home / "Applications" / app for app in meta["mac_apps"]),
                    *(app_support / name for name in meta["app_names"]),
                    *_resolve_argv_install_dirs(home, meta),
                ]
            )
            result[host_id] = HostPlatformPaths(
                host_id=host_id,
                label=meta["label"],
                origin=meta["origin"],
                devtools_port_candidates=port_cands,
                argv_json_path=argv_path,
                app_install_candidates=install_cands,
            )
        return result

    if plat == "win32":
        raw_appdata = env_map.get("APPDATA", "").strip()
        appdata = Path(raw_appdata) if raw_appdata else (home / "AppData" / "Roaming")
        raw_local = env_map.get("LOCALAPPDATA", "").strip()
        local_appdata = Path(raw_local) if raw_local else (home / "AppData" / "Local")
        for host_id in SUPPORTED_OVERLAY_HOSTS:
            meta = _HOST_METADATA[host_id]
            port_cands = tuple(appdata / name / "DevToolsActivePort" for name in meta["app_names"])
            argv_path = _resolve_argv_json_path(home, meta)
            install_cands = tuple(
                [
                    *(appdata / name for name in meta["app_names"]),
                    *(local_appdata / "Programs" / name for name in meta["app_names"]),
                    *_resolve_argv_install_dirs(home, meta),
                ]
            )
            result[host_id] = HostPlatformPaths(
                host_id=host_id,
                label=meta["label"],
                origin=meta["origin"],
                devtools_port_candidates=port_cands,
                argv_json_path=argv_path,
                app_install_candidates=install_cands,
            )
        return result

    # Linux / POSIX
    raw_xdg = env_map.get("XDG_CONFIG_HOME", "").strip()
    xdg_config = Path(raw_xdg) if raw_xdg else (home / ".config")
    for host_id in SUPPORTED_OVERLAY_HOSTS:
        meta = _HOST_METADATA[host_id]
        port_cands = tuple(xdg_config / name / "DevToolsActivePort" for name in meta["app_names"])
        argv_path = _resolve_argv_json_path(home, meta)
        install_cands = tuple(
            [
                *(xdg_config / name for name in meta["app_names"]),
                *(Path("/usr/share") / b for b in meta["linux_bins"]),
                *_resolve_argv_install_dirs(home, meta),
            ]
        )
        result[host_id] = HostPlatformPaths(
            host_id=host_id,
            label=meta["label"],
            origin=meta["origin"],
            devtools_port_candidates=port_cands,
            argv_json_path=argv_path,
            app_install_candidates=install_cands,
        )
    return result


def _skip_string(text: str, start: int) -> int:
    """Return index immediately after the closing quote of a JSON string starting at `start`."""
    n = len(text)
    i = start + 1
    escape = False
    while i < n:
        ch = text[i]
        if escape:
            escape = False
        elif ch == "\\":
            escape = True
        elif ch == '"':
            return i + 1
        i += 1
    return n


def _skip_ws_and_comments(text: str, start: int) -> int:
    """Advance past whitespace, // comments, and /* */ comments."""
    n = len(text)
    i = start
    while i < n:
        ch = text[i]
        if ch in (" ", "\t", "\r", "\n"):
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue
        break
    return i


def _line_leading_indent(text: str, index: int) -> str:
    line_start = text.rfind("\n", 0, index) + 1
    i = line_start
    while i < len(text) and text[i] in (" ", "\t"):
        i += 1
    return text[line_start:i]


def patch_argv_jsonc(
    text: str,
    key: str = DEFAULT_DEBUG_PORT_KEY,
    value: Any = DEFAULT_DEBUG_PORT_VALUE,
) -> tuple[str, bool]:
    """Idempotently ensure top-level `key` exists in JSONC argv.json while preserving comments."""
    nl = "\r\n" if "\r\n" in text else "\n"
    entry = f"{json.dumps(key, ensure_ascii=False)}: {json.dumps(value, ensure_ascii=False)}"

    if not text.strip():
        generated = (
            f"// This configuration file allows you to pass permanent command line arguments.{nl}"
            f"// Added by castrun overlay host authorization.{nl}"
            f"{{{nl}"
            f"  {entry}{nl}"
            f"}}{nl}"
        )
        return generated, True

    n = len(text)
    i = 0
    brace_depth = 0
    bracket_depth = 0
    open_idx = -1
    close_idx = -1
    last_sig_idx = -1
    detected_indent: str | None = None

    while i < n:
        ch = text[i]

        if ch in (" ", "\t", "\r", "\n"):
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue

        if ch == '"':
            end = _skip_string(text, i)
            if brace_depth == 1 and bracket_depth == 0:
                next_idx = _skip_ws_and_comments(text, end)
                if next_idx < n and text[next_idx] == ":":
                    if detected_indent is None:
                        cand_indent = _line_leading_indent(text, i)
                        if cand_indent:
                            detected_indent = cand_indent
                    try:
                        decoded_key = json.loads(text[i:end])
                    except ValueError:
                        decoded_key = None
                    if decoded_key == key:
                        return text, False
            if brace_depth >= 1 and close_idx == -1:
                last_sig_idx = end - 1
            i = end
            continue

        if ch == "{":
            if open_idx == -1 and brace_depth == 0:
                open_idx = i
                brace_depth = 1
                i += 1
                continue
            brace_depth += 1
            if close_idx == -1:
                last_sig_idx = i
            i += 1
            continue

        if ch == "}":
            if brace_depth == 1 and open_idx != -1 and close_idx == -1:
                close_idx = i
                brace_depth = 0
                break
            if brace_depth > 0:
                brace_depth -= 1
                if close_idx == -1:
                    last_sig_idx = i
            i += 1
            continue

        if ch == "[":
            bracket_depth += 1
            if brace_depth >= 1 and close_idx == -1:
                last_sig_idx = i
            i += 1
            continue

        if ch == "]":
            if bracket_depth > 0:
                bracket_depth -= 1
            if brace_depth >= 1 and close_idx == -1:
                last_sig_idx = i
            i += 1
            continue

        if brace_depth >= 1 and close_idx == -1:
            last_sig_idx = i
        i += 1

    if open_idx == -1:
        # Comments-only file without a JSON object yet
        prefix = text if text.endswith(("\n", "\r")) else f"{text}{nl}"
        patched = f"{prefix}{{{nl}  {entry}{nl}}}{nl}"
        return patched, True

    if close_idx == -1:
        raise ValueError("Invalid JSONC object in argv.json: missing closing '}'")

    indent = detected_indent if detected_indent is not None else "  "
    close_line_start = text.rfind("\n", 0, close_idx) + 1
    close_prefix = text[close_line_start:close_idx]
    close_indent = _line_leading_indent(text, close_idx)
    same_line = "\n" not in text[open_idx:close_idx]

    # Empty top-level object
    if last_sig_idx == -1:
        if same_line:
            inner = text[open_idx + 1 : close_idx]
            if not inner.strip():
                patched = f"{text[: open_idx + 1]}{nl}{indent}{entry}{nl}{close_indent}{text[close_idx:]}"
            else:
                patched = f"{text[:close_idx]}{nl}{indent}{entry}{nl}{close_indent}{text[close_idx:]}"
            return patched, True
        if close_prefix.strip() == "":
            patched = f"{text[:close_line_start]}{indent}{entry}{nl}{text[close_line_start:]}"
        else:
            patched = f"{text[:close_idx]}{nl}{indent}{entry}{nl}{close_indent}{text[close_idx:]}"
        return patched, True

    needs_comma = text[last_sig_idx] != ","
    comma = "," if needs_comma else ""

    if same_line:
        before = text[: last_sig_idx + 1]
        between = text[last_sig_idx + 1 : close_idx]
        after = text[close_idx:]
        sep = "" if (between and between[-1] in (" ", "\t")) else " "
        patched = f"{before}{comma}{between}{sep}{entry}{after}"
        return patched, True

    if close_prefix.strip() == "":
        insert_pos = close_line_start
        insertion = f"{indent}{entry}{nl}"
    else:
        insert_pos = close_idx
        insertion = f"{nl}{indent}{entry}{nl}{close_indent}"

    patched = (
        text[: last_sig_idx + 1]
        + comma
        + text[last_sig_idx + 1 : insert_pos]
        + insertion
        + text[insert_pos:]
    )
    return patched, True


def _argv_has_debug_port(argv_path: Path, key: str = DEFAULT_DEBUG_PORT_KEY) -> bool:
    if not argv_path.is_file():
        return False
    try:
        parsed = parse_jsonc(argv_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(parsed, dict) and key in parsed


def _read_devtools_port_file(port_file: Path) -> tuple[int | None, str | None]:
    try:
        raw = port_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, None
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        return None, None
    try:
        port = int(lines[0])
    except ValueError:
        return None, None
    if port < 1 or port > 65535:
        return None, None
    ws_path = lines[1] if len(lines) > 1 else None
    return port, ws_path


def _default_http_probe(port: int, timeout: float = DEFAULT_HTTP_PROBE_TIMEOUT) -> dict[str, Any] | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://127.0.0.1:{port}/json/version", method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", 200)
            if status_code != 200:
                return None
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"raw": parsed}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def probe_host_port(
    host_id: str,
    *,
    paths: HostPlatformPaths | None = None,
    http_probe: Callable[[int], Any] | None = None,
    mounted_hosts: Collection[str] | None = None,
    authorized_hosts: Collection[str] | None = None,
    platform_name: str | None = None,
    home_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_HTTP_PROBE_TIMEOUT,
) -> dict[str, Any]:
    """Read-only probe of a host's DevToolsActivePort and loopback CDP endpoint."""
    _validate_host_id(host_id)
    host_paths = (
        paths
        if paths is not None
        else get_host_candidates(platform_name=platform_name, home_dir=home_dir, env=env)[host_id]
    )

    probe_fn = (
        http_probe
        if http_probe is not None
        else (lambda p: _default_http_probe(p, timeout=timeout_seconds))
    )

    port_file: Path | None = None
    port: int | None = None
    ws_path: str | None = None
    for cand in host_paths.devtools_port_candidates:
        if cand.is_file():
            port_file = cand
            port, ws_path = _read_devtools_port_file(cand)
            break

    mounted = bool(mounted_hosts and host_id in mounted_hosts)
    authorized = bool(
        (authorized_hosts is not None and host_id in authorized_hosts)
        or _argv_has_debug_port(host_paths.argv_json_path)
    )

    if port_file is not None:
        if port is not None:
            try:
                probe_res = probe_fn(port)
            except Exception:
                probe_res = None
            status = "connected" if bool(probe_res) else "stale_port"
        else:
            status = "stale_port"
    else:
        installed = (
            any(p.exists() for p in host_paths.app_install_candidates)
            or host_paths.argv_json_path.exists()
            or any(cand.parent.exists() for cand in host_paths.devtools_port_candidates)
        )
        status = "port_disabled" if installed else "not_installed"

    hint_params: dict[str, Any] = {}
    if status == "connected":
        hint_code = "mounted" if mounted else "ready_waiting"
    elif status == "port_disabled":
        hint_code = "patched_restart_required" if authorized else "port_disabled"
    elif status == "stale_port":
        hint_code = "stale_port"
    else:
        hint_code = "not_installed"
    hint = t(f"overlay.hint.{hint_code}", **hint_params)

    return {
        "host": host_id,
        "label": host_paths.label,
        "origin": host_paths.origin,
        "status": status,
        "port": port,
        "ws_path": ws_path,
        "port_file": str(port_file) if port_file is not None else None,
        "argv_path": str(host_paths.argv_json_path),
        "mounted": mounted,
        "authorized": authorized,
        "hint": hint,
        "hint_code": hint_code,
        "hint_params": hint_params,
    }


def authorize_overlay_host(
    host_id: str,
    home_override: Path | str | None = None,
    *,
    argv_path_override: Path | str | None = None,
    platform_name: str | None = None,
    home_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Patch host argv.json with remote-debugging-port and persist authorization in monitor.json."""
    _validate_host_id(host_id)
    if argv_path_override is not None:
        argv_path = Path(argv_path_override).expanduser()
    else:
        argv_path = get_host_candidates(
            platform_name=platform_name,
            home_dir=home_dir,
            env=env,
        )[host_id].argv_json_path

    existing_text = argv_path.read_text(encoding="utf-8") if argv_path.is_file() else ""
    patched_text, changed = patch_argv_jsonc(
        existing_text,
        key=DEFAULT_DEBUG_PORT_KEY,
        value=DEFAULT_DEBUG_PORT_VALUE,
    )
    if changed or not argv_path.is_file():
        _atomic_write_text(argv_path, patched_text)

    cfg = load_monitor_config(home_override=home_override)
    auth_hosts = list(cfg.get("service", {}).get("authorized_hosts") or [])
    if host_id not in auth_hosts:
        auth_hosts.append(host_id)
    save_monitor_config(
        {"service": {"authorized_hosts": auth_hosts}},
        home_override=home_override,
    )

    message_code = "patched_restart" if changed else "already_configured"
    message_params: dict[str, Any] = {
        "host": host_id,
        "key": DEFAULT_DEBUG_PORT_KEY,
        "argv_path": str(argv_path),
    }
    # Format after lookup because i18n.t()'s first positional parameter is also named `key`.
    message = t(f"overlay.authorize.{message_code}").format_map(message_params)
    return {
        "ok": True,
        "host": host_id,
        "argv_path": str(argv_path),
        "patched": changed,
        "already_configured": not changed,
        "requires_restart": True,
        "message": message,
        "message_code": message_code,
        "message_params": message_params,
    }


def get_overlay_lock_path(home_override: Path | str | None = None) -> Path:
    """Return `<home>/overlay-daemon.lock`."""
    return get_home_dir(home_override) / "overlay-daemon.lock"


def get_overlay_status_path(home_override: Path | str | None = None) -> Path:
    """Return `<home>/overlay-status.json`."""
    return get_home_dir(home_override) / "overlay-status.json"


def resolve_overlay_daemon_script() -> Path | None:
    """Locate `<repo>/overlay/daemon.mjs` relative to the installed castrun package."""
    candidate = Path(__file__).resolve().parent.parent / "overlay" / "daemon.mjs"
    return candidate if candidate.is_file() else None


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _prune_owners(raw_owners: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_owners, list):
        return []
    pruned: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for item in raw_owners:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip()
        pid = item.get("pid")
        if not kind or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            continue
        if not platform_utils.pid_alive(pid):
            continue
        key = (kind, pid)
        if key in seen:
            continue
        seen.add(key)
        entry = {"kind": kind, "pid": pid}
        if item.get("registered_at"):
            entry["registered_at"] = str(item["registered_at"])
        pruned.append(entry)
    return pruned


def _extract_live_daemon_pid(data: Mapping[str, Any]) -> int | None:
    raw_pid = data.get("pid")
    if isinstance(raw_pid, bool) or not isinstance(raw_pid, int) or raw_pid <= 0:
        return None
    return raw_pid if platform_utils.pid_alive(raw_pid) else None


@contextmanager
def _overlay_lock_guard(lock_path: Path):
    """Best-effort cross-platform sidecar mutex for overlay-daemon.lock read-modify-write."""
    mutex_path = lock_path.parent / f".{lock_path.name}.mutex"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        yield
        return

    acquired = False
    deadline = time.monotonic() + _OVERLAY_LOCK_MUTEX_WAIT_SECONDS
    while True:
        try:
            fd = os.open(str(mutex_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, f"{os.getpid()}\n".encode("ascii", errors="ignore"))
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                age = time.time() - mutex_path.stat().st_mtime
                if age > _OVERLAY_LOCK_MUTEX_STALE_SECONDS:
                    mutex_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        except OSError:
            break

    try:
        yield
    finally:
        if acquired:
            try:
                mutex_path.unlink(missing_ok=True)
            except OSError:
                pass


def _merge_owners(*owner_lists: Any) -> list[dict[str, Any]]:
    combined: list[Any] = []
    for items in owner_lists:
        if isinstance(items, list):
            combined.extend(items)
    return _prune_owners(combined)


def _spawn_overlay_daemon(
    home_dir: Path,
    admin_port: int,
    *,
    standalone: bool = False,
) -> tuple[int | None, str | None]:
    node_bin = shutil.which("node")
    if not node_bin:
        return None, "node executable not found in PATH"
    script_path = resolve_overlay_daemon_script()
    if script_path is None:
        return None, "overlay/daemon.mjs not found"

    cmd = [
        node_bin,
        str(script_path),
        "--home",
        str(home_dir),
        "--port",
        str(int(admin_port)),
    ]
    if standalone:
        cmd.append("--standalone")

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **platform_utils.subprocess_group_kwargs(detached=True),
        )
        return int(proc.pid), None
    except OSError as exc:
        return None, str(exc)


def register_overlay_owner(
    kind: str,
    pid: int,
    home_override: Path | str | None = None,
    *,
    spawn_if_needed: bool = False,
) -> dict[str, Any]:
    """Prune dead owner PIDs, register `{kind, pid}` in the lock file, and optionally spawn daemon."""
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("owner kind must be a non-empty string")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError(f"owner pid must be a positive integer, got {pid!r}")

    home_dir = get_home_dir(home_override)
    lock_path = get_overlay_lock_path(home_override)
    clean_kind = kind.strip()

    with _overlay_lock_guard(lock_path):
        raw = _read_json_dict(lock_path)
        cfg = load_monitor_config(home_override=home_override)
        admin_port = int(raw.get("admin_port") or cfg["service"]["admin_port"])

        daemon_pid = _extract_live_daemon_pid(raw)
        owners = _prune_owners(raw.get("owners"))
        now_iso = _utc_now_iso()

        owners = [o for o in owners if not (o["kind"] == clean_kind and o["pid"] == pid)]
        if platform_utils.pid_alive(pid):
            owners.append({"kind": clean_kind, "pid": pid, "registered_at": now_iso})

        lock_payload: dict[str, Any] = {
            "pid": daemon_pid,
            "admin_port": admin_port,
            "standalone": bool(raw.get("standalone", False)),
            "updated_at": now_iso,
            "owners": owners,
        }
        atomic_write_json(lock_path, lock_payload)

        spawned = False
        spawn_error: str | None = None
        if (
            spawn_if_needed
            and daemon_pid is None
            and os.environ.get("CASTRUN_DISABLE_OVERLAY_AUTOSTART") != "1"
            and bool(cfg.get("capsule", {}).get("enabled", True))
        ):
            new_pid, err = _spawn_overlay_daemon(home_dir, admin_port, standalone=False)
            if new_pid is not None:
                daemon_pid = new_pid
                spawned = True
                latest_raw = _read_json_dict(lock_path)
                owners = _merge_owners(latest_raw.get("owners"), owners)
                lock_payload["pid"] = daemon_pid
                lock_payload["standalone"] = bool(
                    lock_payload["standalone"] or latest_raw.get("standalone", False)
                )
                lock_payload["owners"] = owners
                lock_payload["updated_at"] = _utc_now_iso()
                atomic_write_json(lock_path, lock_payload)
            else:
                spawn_error = err

    return {
        "lock_path": str(lock_path),
        "daemon_pid": daemon_pid,
        "daemon_running": bool(daemon_pid is not None and platform_utils.pid_alive(daemon_pid)),
        "owners": owners,
        "spawned": spawned,
        "spawn_error": spawn_error,
    }


def ensure_overlay_owner_lease(
    kind: str,
    pid: int,
    home_override: Path | str | None = None,
    *,
    spawn_if_needed: bool = True,
    register_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Check if `{kind, pid}` is still registered with a live daemon; repair/respawn if not."""
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("owner kind must be a non-empty string")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError(f"owner pid must be a positive integer, got {pid!r}")

    clean_kind = kind.strip()
    lock_path = get_overlay_lock_path(home_override)
    raw = _read_json_dict(lock_path)
    daemon_pid = _extract_live_daemon_pid(raw)
    raw_owners = raw.get("owners") if isinstance(raw.get("owners"), list) else []
    has_self = any(
        isinstance(item, dict)
        and str(item.get("kind") or "").strip() == clean_kind
        and not isinstance(item.get("pid"), bool)
        and item.get("pid") == pid
        for item in raw_owners
    )

    needs_spawn = False
    if spawn_if_needed and daemon_pid is None:
        if os.environ.get("CASTRUN_DISABLE_OVERLAY_AUTOSTART") != "1":
            cfg = load_monitor_config(home_override=home_override)
            needs_spawn = bool(cfg.get("capsule", {}).get("enabled", True))

    if lock_path.is_file() and has_self and not needs_spawn:
        return {
            "lock_path": str(lock_path),
            "daemon_pid": daemon_pid,
            "daemon_running": daemon_pid is not None,
            "owners": raw_owners,
            "spawned": False,
            "spawn_error": None,
            "repaired": False,
        }

    reg = register_overlay_owner if register_fn is None else register_fn
    res = reg(
        clean_kind,
        pid,
        home_override=home_override,
        spawn_if_needed=spawn_if_needed,
    )
    if isinstance(res, dict):
        repaired_res = dict(res)
        repaired_res["repaired"] = True
        return repaired_res
    return {"repaired": True}


def resolve_overlay_lease_interval(default: float = DEFAULT_OVERLAY_LEASE_INTERVAL_SECONDS) -> float:
    """Resolve background overlay owner lease heartbeat interval from env or default."""
    raw = os.environ.get("CASTRUN_OVERLAY_LEASE_INTERVAL_SECONDS", "").strip()
    if not raw:
        return default
    try:
        parsed = float(raw)
    except ValueError:
        return default
    if parsed <= 0:
        return default
    return max(0.05, parsed)


class OverlayOwnerLeaseKeeper:
    """Register an overlay owner and keep its lease/daemon self-healed in a daemon thread."""

    def __init__(
        self,
        kind: str,
        pid: int,
        *,
        home_override: Path | str | None = None,
        spawn_if_needed: bool = True,
        interval_seconds: float | None = None,
        register_fn: Callable[..., dict[str, Any]] | None = None,
        unregister_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.kind = kind
        self.pid = pid
        self.home_override = home_override
        self.spawn_if_needed = spawn_if_needed
        self.interval_seconds = (
            resolve_overlay_lease_interval()
            if interval_seconds is None
            else max(0.05, float(interval_seconds))
        )
        self._register_fn = register_overlay_owner if register_fn is None else register_fn
        self._unregister_fn = unregister_overlay_owner if unregister_fn is None else unregister_fn
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._registered = False

    def start(self) -> bool:
        if os.environ.get("CASTRUN_DISABLE_OVERLAY_AUTOSTART") == "1":
            return False
        try:
            self._register_fn(
                self.kind,
                self.pid,
                home_override=self.home_override,
                spawn_if_needed=self.spawn_if_needed,
            )
            self._registered = True
        except Exception:
            return False

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"castrun-overlay-lease-{self.kind}",
            daemon=True,
        )
        self._thread.start()
        return True

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            if os.environ.get("CASTRUN_DISABLE_OVERLAY_AUTOSTART") == "1":
                continue
            try:
                ensure_overlay_owner_lease(
                    self.kind,
                    self.pid,
                    home_override=self.home_override,
                    spawn_if_needed=self.spawn_if_needed,
                    register_fn=self._register_fn,
                )
            except Exception:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.2)
        if self._registered:
            self._registered = False
            try:
                self._unregister_fn(
                    self.kind,
                    self.pid,
                    home_override=self.home_override,
                )
            except Exception:
                pass


def unregister_overlay_owner(
    kind: str,
    pid: int,
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Prune dead PIDs and remove `{kind, pid}` from the overlay daemon lease lock."""
    lock_path = get_overlay_lock_path(home_override)
    clean_kind = str(kind).strip()

    with _overlay_lock_guard(lock_path):
        raw = _read_json_dict(lock_path)
        daemon_pid = _extract_live_daemon_pid(raw)
        owners_before = _prune_owners(raw.get("owners"))
        owners_after = [o for o in owners_before if not (o["kind"] == clean_kind and o["pid"] == pid)]
        removed = len(owners_after) != len(owners_before)

        if lock_path.is_file():
            lock_payload = {
                "pid": daemon_pid,
                "admin_port": int(
                    raw.get("admin_port") or load_monitor_config(home_override)["service"]["admin_port"]
                ),
                "standalone": bool(raw.get("standalone", False)),
                "updated_at": _utc_now_iso(),
                "owners": owners_after,
            }
            atomic_write_json(lock_path, lock_payload)

    return {
        "lock_path": str(lock_path),
        "daemon_pid": daemon_pid,
        "daemon_running": bool(daemon_pid is not None and platform_utils.pid_alive(daemon_pid)),
        "owners": owners_after,
        "removed": removed,
    }


def start_overlay_daemon(
    home_override: Path | str | None = None,
    *,
    standalone: bool = False,
    admin_port: int | None = None,
) -> dict[str, Any]:
    """Start the singleton overlay daemon if not already running."""
    home_dir = get_home_dir(home_override)
    lock_path = get_overlay_lock_path(home_override)

    with _overlay_lock_guard(lock_path):
        raw = _read_json_dict(lock_path)
        cfg = load_monitor_config(home_override=home_override)

        port = int(admin_port) if admin_port is not None else int(cfg["service"]["admin_port"])
        daemon_pid = _extract_live_daemon_pid(raw)
        owners = _prune_owners(raw.get("owners"))

        if daemon_pid is not None:
            effective_standalone = bool(raw.get("standalone", False) or standalone or (not owners))
            effective_port = int(raw.get("admin_port") or port)
            if effective_standalone != bool(raw.get("standalone", False)):
                atomic_write_json(
                    lock_path,
                    {
                        "pid": daemon_pid,
                        "admin_port": effective_port,
                        "standalone": effective_standalone,
                        "updated_at": _utc_now_iso(),
                        "owners": owners,
                    },
                )
            return {
                "ok": True,
                "already_running": True,
                "started": False,
                "pid": daemon_pid,
                "admin_port": effective_port,
                "standalone": effective_standalone,
                "lock_path": str(lock_path),
                "error": None,
            }

        # Avoid spawning a non-standalone daemon with zero owners (which would self-exit after grace period)
        effective_standalone = bool(standalone or (not owners))
        new_pid, err = _spawn_overlay_daemon(home_dir, port, standalone=effective_standalone)
        if new_pid is None:
            return {
                "ok": False,
                "already_running": False,
                "started": False,
                "pid": None,
                "admin_port": port,
                "standalone": effective_standalone,
                "lock_path": str(lock_path),
                "error": err or t("overlay.daemon.spawn_failed"),
            }

        latest_raw = _read_json_dict(lock_path)
        merged_owners = _merge_owners(latest_raw.get("owners"), owners)
        atomic_write_json(
            lock_path,
            {
                "pid": new_pid,
                "admin_port": port,
                "standalone": effective_standalone,
                "updated_at": _utc_now_iso(),
                "owners": merged_owners,
            },
        )
        return {
            "ok": True,
            "already_running": False,
            "started": True,
            "pid": new_pid,
            "admin_port": port,
            "standalone": effective_standalone,
            "lock_path": str(lock_path),
            "error": None,
        }


def stop_overlay_daemon(home_override: Path | str | None = None) -> dict[str, Any]:
    """Terminate the running overlay daemon (if any) while preserving still-alive lease owners."""
    lock_path = get_overlay_lock_path(home_override)
    status_path = get_overlay_status_path(home_override)

    with _overlay_lock_guard(lock_path):
        lock_data = _read_json_dict(lock_path)
        status_data = _read_json_dict(status_path)

        pid = _extract_live_daemon_pid(lock_data) or _extract_live_daemon_pid(status_data)
        stopped = False
        if pid is not None:
            platform_utils.terminate_pid_tree(pid, force=False)
            deadline = time.monotonic() + 1.0
            while platform_utils.pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            if platform_utils.pid_alive(pid):
                platform_utils.terminate_pid_tree(pid, force=True)
            stopped = not platform_utils.pid_alive(pid)

        live_owners = _prune_owners(lock_data.get("owners"))
        try:
            if status_path.exists():
                status_path.unlink()
        except OSError:
            pass

        if live_owners:
            admin_port = int(
                lock_data.get("admin_port")
                or status_data.get("admin_port")
                or load_monitor_config(home_override)["service"]["admin_port"]
            )
            atomic_write_json(
                lock_path,
                {
                    "pid": None,
                    "admin_port": admin_port,
                    "standalone": False,
                    "updated_at": _utc_now_iso(),
                    "owners": live_owners,
                },
            )
        else:
            try:
                if lock_path.exists():
                    lock_path.unlink()
            except OSError:
                pass

    return {
        "ok": True,
        "stopped": stopped,
        "pid": pid,
        "lock_path": str(lock_path),
        "message": (
            t("overlay.daemon.stopped", pid=pid)
            if stopped
            else (
                t("overlay.daemon.not_running")
                if pid is None
                else t("overlay.daemon.signal_sent", pid=pid)
            )
        ),
    }


def get_overlay_diagnostics(
    home_override: Path | str | None = None,
    *,
    platform_name: str | None = None,
    http_probe: Callable[[int], Any] | None = None,
    home_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return read-only diagnostics for overlay daemon state and all 5 host CDP probes."""
    cfg = load_monitor_config(home_override=home_override)
    lock_path = get_overlay_lock_path(home_override)
    status_path = get_overlay_status_path(home_override)

    lock_data = _read_json_dict(lock_path)
    status_data = _read_json_dict(status_path)

    daemon_pid = _extract_live_daemon_pid(lock_data) or _extract_live_daemon_pid(status_data)
    daemon_running = daemon_pid is not None
    live_owners = _prune_owners(lock_data.get("owners"))

    raw_mounted = status_data.get("mounted_hosts") if daemon_running else []
    mounted_hosts = [
        str(h)
        for h in (raw_mounted if isinstance(raw_mounted, list) else [])
        if isinstance(h, str) and h in SUPPORTED_OVERLAY_HOSTS
    ]
    authorized_hosts = set(cfg.get("service", {}).get("authorized_hosts") or [])

    candidates = get_host_candidates(platform_name=platform_name, home_dir=home_dir, env=env)
    hosts = [
        probe_host_port(
            host_id,
            paths=candidates[host_id],
            http_probe=http_probe,
            mounted_hosts=mounted_hosts,
            authorized_hosts=authorized_hosts,
        )
        for host_id in SUPPORTED_OVERLAY_HOSTS
    ]

    admin_port = int(
        status_data.get("admin_port")
        or lock_data.get("admin_port")
        or cfg.get("service", {}).get("admin_port")
        or 28891
    )

    return {
        "capsule_enabled": bool(cfg.get("capsule", {}).get("enabled", True)),
        "admin_port": admin_port,
        "daemon": {
            "running": daemon_running,
            "pid": daemon_pid,
            "standalone": bool(lock_data.get("standalone", False)),
            "owners": live_owners,
            "mounted_hosts": mounted_hosts,
            "updated_at": status_data.get("updated_at") or lock_data.get("updated_at"),
            "lock_path": str(lock_path),
            "status_path": str(status_path),
        },
        "hosts": hosts,
    }
