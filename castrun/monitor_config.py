"""Unified monitor configuration stored in ~/.castrun/monitor.json."""

from __future__ import annotations

import copy
import stat
import threading
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_RETENTION_CONFIG,
    atomic_write_json,
    get_config_path,
    get_home_dir,
    load_config,
    parse_jsonc,
)

SUPPORTED_OVERLAY_HOSTS: tuple[str, ...] = (
    "antigravity_desktop",
    "antigravity_ide",
    "cursor",
    "codebuddy",
    "vscode",
)

_CAPSULE_SLOTS: tuple[str, ...] = ("active_count", "progress", "elapsed", "alert")
_IDLE_MODES: tuple[str, ...] = ("icon", "label", "hidden")
_POSITIONS: tuple[str, ...] = ("auto", "before_usage", "after_usage")
_CLICK_TARGETS: tuple[str, ...] = ("auto", "browser")
_SCOPES: tuple[str, ...] = ("workspace", "all")
_TABS: tuple[str, ...] = ("timeline", "diff", "logs")
_DIFF_MODES: tuple[str, ...] = ("unified", "split")
_OPEN_FILE_COLUMNS: tuple[str, ...] = ("beside", "active")
_DOCKS: tuple[str, ...] = ("top", "bottom")
_HEIGHT_MODES: tuple[str, ...] = ("auto", "compact", "standard", "wide", "custom")
_OFFICE_SCOPES: tuple[str, ...] = ("run", "global")
_FPS_MODES: tuple[str, ...] = ("normal", "eco", "static")
_THEMES: tuple[str, ...] = ("host", "light", "dark")
_DENSITIES: tuple[str, ...] = ("compact", "standard", "comfortable")
_ACCENTS: tuple[str, ...] = ("host", "indigo", "emerald", "amber", "rose")
_REDUCED_MOTION: tuple[str, ...] = ("system", "always", "never")
_LANGUAGES: tuple[str, ...] = ("auto", "zh-CN", "en")

DEFAULT_MONITOR_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "capsule": {
        "enabled": True,
        "hosts": {host: True for host in SUPPORTED_OVERLAY_HOSTS},
        "idle_mode": "icon",
        "slots": list(_CAPSULE_SLOTS),
        "position": "auto",
        "click_target": "auto",
        "hide_ide_statusbar_when_mounted": False,
        "hover": {
            "enabled": True,
            "show_mini_office": True,
            "show_quick_actions": True,
            "recent_runs_limit": 3,
        },
    },
    "view": {
        "default_scope": "workspace",
        "default_tab": "timeline",
        "hide_thinking": False,
        "diff_view_mode": "unified",
        "auto_refresh": True,
        "poll_interval_ms": 3000,
        "history_limit": 30,
        "auto_open_on_new_run": False,
        "open_file_column": "beside",
    },
    "office": {
        "open": True,
        "dock": "top",
        "height_mode": "auto",
        "height": 160,
        "scope": "run",
        "show_external": True,
        "fps_mode": "normal",
    },
    "appearance": {
        "theme": "host",
        "density": "standard",
        "accent": "host",
        "reduced_motion": "system",
        "language": "auto",
    },
    "integrations": {
        "scan_external_sessions": False,
        "external_max_age_seconds": 1800,
        "notify_on_complete": True,
        "notify_on_fail": True,
        "notify_sound": True,
    },
    "service": {
        "admin_port": 28891,
        "auto_patch_debug_port": False,
        "authorized_hosts": [],
    },
    "retention": copy.deepcopy(DEFAULT_RETENTION_CONFIG),
}


def get_monitor_config_path(home_override: Path | str | None = None) -> Path:
    """Return the path to `<home>/monitor.json`."""
    return get_home_dir(home_override) / "monitor.json"


def _norm_bool(value: Any, fallback: bool) -> bool:
    return value if isinstance(value, bool) else fallback


def _norm_enum(value: Any, allowed: tuple[str, ...], fallback: str) -> str:
    return value if isinstance(value, str) and value in allowed else fallback


def _norm_int(value: Any, low: int, high: int, fallback: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return fallback
    return max(low, min(high, value))


def _norm_filtered_list(value: Any, allowed: tuple[str, ...], fallback: list[str]) -> list[str]:
    if not isinstance(value, list):
        return list(fallback)
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        if isinstance(item, str) and item in allowed and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _norm_glob_list(value: Any, fallback: list[str]) -> list[str]:
    if not isinstance(value, list):
        return list(fallback)
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)
    return result if result else list(fallback)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _merge_normalized(raw: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    cap_base = base["capsule"]
    cap_raw = _as_dict(raw.get("capsule"))
    hosts_base = cap_base["hosts"]
    hosts_raw = _as_dict(cap_raw.get("hosts"))
    hover_base = cap_base["hover"]
    hover_raw = _as_dict(cap_raw.get("hover"))

    view_base = base["view"]
    view_raw = _as_dict(raw.get("view"))

    office_base = base["office"]
    office_raw = _as_dict(raw.get("office"))

    app_base = base["appearance"]
    app_raw = _as_dict(raw.get("appearance"))

    int_base = base["integrations"]
    int_raw = _as_dict(raw.get("integrations"))

    svc_base = base["service"]
    svc_raw = _as_dict(raw.get("service"))

    ret_base = base["retention"]
    ret_raw = _as_dict(raw.get("retention"))

    return {
        "schema_version": 1,
        "capsule": {
            "enabled": _norm_bool(cap_raw.get("enabled"), cap_base["enabled"]),
            "hosts": {
                host: _norm_bool(hosts_raw.get(host), hosts_base[host])
                for host in SUPPORTED_OVERLAY_HOSTS
            },
            "idle_mode": _norm_enum(cap_raw.get("idle_mode"), _IDLE_MODES, cap_base["idle_mode"]),
            "slots": _norm_filtered_list(cap_raw.get("slots"), _CAPSULE_SLOTS, cap_base["slots"]),
            "position": _norm_enum(cap_raw.get("position"), _POSITIONS, cap_base["position"]),
            "click_target": _norm_enum(cap_raw.get("click_target"), _CLICK_TARGETS, cap_base["click_target"]),
            "hide_ide_statusbar_when_mounted": _norm_bool(
                cap_raw.get("hide_ide_statusbar_when_mounted"),
                cap_base["hide_ide_statusbar_when_mounted"],
            ),
            "hover": {
                "enabled": _norm_bool(hover_raw.get("enabled"), hover_base["enabled"]),
                "show_mini_office": _norm_bool(hover_raw.get("show_mini_office"), hover_base["show_mini_office"]),
                "show_quick_actions": _norm_bool(
                    hover_raw.get("show_quick_actions"), hover_base["show_quick_actions"]
                ),
                "recent_runs_limit": _norm_int(
                    hover_raw.get("recent_runs_limit"), 1, 5, hover_base["recent_runs_limit"]
                ),
            },
        },
        "view": {
            "default_scope": _norm_enum(view_raw.get("default_scope"), _SCOPES, view_base["default_scope"]),
            "default_tab": _norm_enum(view_raw.get("default_tab"), _TABS, view_base["default_tab"]),
            "hide_thinking": _norm_bool(view_raw.get("hide_thinking"), view_base["hide_thinking"]),
            "diff_view_mode": _norm_enum(view_raw.get("diff_view_mode"), _DIFF_MODES, view_base["diff_view_mode"]),
            "auto_refresh": _norm_bool(view_raw.get("auto_refresh"), view_base["auto_refresh"]),
            "poll_interval_ms": _norm_int(
                view_raw.get("poll_interval_ms"), 1000, 15000, view_base["poll_interval_ms"]
            ),
            "history_limit": _norm_int(view_raw.get("history_limit"), 10, 200, view_base["history_limit"]),
            "auto_open_on_new_run": _norm_bool(
                view_raw.get("auto_open_on_new_run"), view_base["auto_open_on_new_run"]
            ),
            "open_file_column": _norm_enum(
                view_raw.get("open_file_column"), _OPEN_FILE_COLUMNS, view_base["open_file_column"]
            ),
        },
        "office": {
            "open": _norm_bool(office_raw.get("open"), office_base["open"]),
            "dock": _norm_enum(office_raw.get("dock"), _DOCKS, office_base["dock"]),
            "height_mode": _norm_enum(office_raw.get("height_mode"), _HEIGHT_MODES, office_base["height_mode"]),
            "height": _norm_int(office_raw.get("height"), 120, 420, office_base["height"]),
            "scope": _norm_enum(office_raw.get("scope"), _OFFICE_SCOPES, office_base["scope"]),
            "show_external": _norm_bool(office_raw.get("show_external"), office_base["show_external"]),
            "fps_mode": _norm_enum(office_raw.get("fps_mode"), _FPS_MODES, office_base["fps_mode"]),
        },
        "appearance": {
            "theme": _norm_enum(app_raw.get("theme"), _THEMES, app_base["theme"]),
            "density": _norm_enum(app_raw.get("density"), _DENSITIES, app_base["density"]),
            "accent": _norm_enum(app_raw.get("accent"), _ACCENTS, app_base["accent"]),
            "reduced_motion": _norm_enum(
                app_raw.get("reduced_motion"), _REDUCED_MOTION, app_base["reduced_motion"]
            ),
            "language": _norm_enum(app_raw.get("language"), _LANGUAGES, app_base["language"]),
        },
        "integrations": {
            "scan_external_sessions": _norm_bool(
                int_raw.get("scan_external_sessions"), int_base["scan_external_sessions"]
            ),
            "external_max_age_seconds": _norm_int(
                int_raw.get("external_max_age_seconds"), 300, 86400, int_base["external_max_age_seconds"]
            ),
            "notify_on_complete": _norm_bool(int_raw.get("notify_on_complete"), int_base["notify_on_complete"]),
            "notify_on_fail": _norm_bool(int_raw.get("notify_on_fail"), int_base["notify_on_fail"]),
            "notify_sound": _norm_bool(int_raw.get("notify_sound"), int_base["notify_sound"]),
        },
        "service": {
            "admin_port": _norm_int(svc_raw.get("admin_port"), 1024, 65535, svc_base["admin_port"]),
            "auto_patch_debug_port": _norm_bool(
                svc_raw.get("auto_patch_debug_port"), svc_base["auto_patch_debug_port"]
            ),
            "authorized_hosts": _norm_filtered_list(
                svc_raw.get("authorized_hosts"), SUPPORTED_OVERLAY_HOSTS, svc_base["authorized_hosts"]
            ),
        },
        "retention": {
            "auto_archive": _norm_bool(ret_raw.get("auto_archive"), ret_base["auto_archive"]),
            "completed_run_days": _norm_int(
                ret_raw.get("completed_run_days"), 1, 365, ret_base["completed_run_days"]
            ),
            "failed_run_days": _norm_int(
                ret_raw.get("failed_run_days"), 1, 365, ret_base["failed_run_days"]
            ),
            "orphan_plan_days": _norm_int(
                ret_raw.get("orphan_plan_days"), 1, 365, ret_base["orphan_plan_days"]
            ),
            "repo_temp_days": _norm_int(
                ret_raw.get("repo_temp_days"), 1, 365, ret_base["repo_temp_days"]
            ),
            "repo_tracked_warn_days": _norm_int(
                ret_raw.get("repo_tracked_warn_days"), 1, 365, ret_base["repo_tracked_warn_days"]
            ),
            "keep_recent_per_workspace": _norm_int(
                ret_raw.get("keep_recent_per_workspace"), 0, 100, ret_base["keep_recent_per_workspace"]
            ),
            "purge_after_archive_days": _norm_int(
                ret_raw.get("purge_after_archive_days"), 1, 3650, ret_base["purge_after_archive_days"]
            ),
            "repo_tracked_globs": _norm_glob_list(
                ret_raw.get("repo_tracked_globs"), ret_base["repo_tracked_globs"]
            ),
            "repo_temp_globs": _norm_glob_list(
                ret_raw.get("repo_temp_globs"), ret_base["repo_temp_globs"]
            ),
        },
    }


def normalize_monitor_config(
    raw: Any,
    *,
    base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deep-merge `raw` onto `base` (or defaults), pruning unknown keys and clamping values."""
    normalized_base = (
        copy.deepcopy(DEFAULT_MONITOR_CONFIG)
        if base is None
        else _merge_normalized(_as_dict(base), DEFAULT_MONITOR_CONFIG)
    )
    if not isinstance(raw, dict):
        return normalized_base
    return _merge_normalized(raw, normalized_base)


def _load_compat_patch(home_override: Path | str | None = None) -> dict[str, Any]:
    """Read legacy monitor/notification fields from config.json without modifying it."""
    try:
        cfg = load_config(home_override=home_override)
    except Exception:
        return {}

    integrations: dict[str, Any] = {}
    monitor_cfg = cfg.get("monitor")
    if isinstance(monitor_cfg, dict) and isinstance(monitor_cfg.get("scan_external_sessions"), bool):
        integrations["scan_external_sessions"] = monitor_cfg["scan_external_sessions"]

    notif_cfg = cfg.get("notifications")
    if isinstance(notif_cfg, dict):
        if isinstance(notif_cfg.get("macos"), bool):
            integrations["notify_on_complete"] = notif_cfg["macos"]
            integrations["notify_on_fail"] = notif_cfg["macos"]
        if "sound" in notif_cfg:
            sound = notif_cfg.get("sound")
            integrations["notify_sound"] = bool(sound) if isinstance(sound, bool) else bool(str(sound or "").strip())

    patch: dict[str, Any] = {}
    if integrations:
        patch["integrations"] = integrations

    retention_cfg = cfg.get("retention")
    if isinstance(retention_cfg, dict) and retention_cfg:
        patch["retention"] = copy.deepcopy(retention_cfg)

    return patch


def _read_monitor_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = parse_jsonc(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


_MONITOR_CACHE_LOCK = threading.Lock()
_MONITOR_CONFIG_CACHE: dict[
    tuple[str, tuple[int, int, int] | None, str, tuple[int, int, int] | None],
    dict[str, Any],
] = {}


def _file_stat_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _invalidate_monitor_config_cache(monitor_path: Path) -> None:
    resolved = str(monitor_path.resolve())
    with _MONITOR_CACHE_LOCK:
        for key in [k for k in _MONITOR_CONFIG_CACHE if k[0] == resolved]:
            _MONITOR_CONFIG_CACHE.pop(key, None)


def clear_monitor_config_cache() -> None:
    """Clear all cached monitor configuration objects."""
    with _MONITOR_CACHE_LOCK:
        _MONITOR_CONFIG_CACHE.clear()


def load_monitor_config(home_override: Path | str | None = None) -> dict[str, Any]:
    """Load effective monitor config: monitor.json > config.json compat > defaults."""
    monitor_path = get_monitor_config_path(home_override)
    cfg_path = get_config_path(home_override)
    monitor_resolved = str(monitor_path.resolve())
    cfg_resolved = str(cfg_path.resolve())
    monitor_sig = _file_stat_sig(monitor_path)
    cfg_sig = _file_stat_sig(cfg_path)
    cache_key = (monitor_resolved, monitor_sig, cfg_resolved, cfg_sig)

    with _MONITOR_CACHE_LOCK:
        cached = _MONITOR_CONFIG_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)

    compat_base = normalize_monitor_config(_load_compat_patch(home_override))
    raw_monitor = _read_monitor_json(monitor_path)
    effective = compat_base if raw_monitor is None else normalize_monitor_config(raw_monitor, base=compat_base)

    with _MONITOR_CACHE_LOCK:
        for key in [k for k in _MONITOR_CONFIG_CACHE if k[0] == monitor_resolved and k != cache_key]:
            _MONITOR_CONFIG_CACHE.pop(key, None)
        _MONITOR_CONFIG_CACHE[cache_key] = effective

    return copy.deepcopy(effective)


def _clear_external_cache() -> None:
    from .external_sessions import clear_external_sessions_cache

    clear_external_sessions_cache()


def save_monitor_config(
    patch: dict[str, Any],
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Apply a deep partial patch, normalize, atomically write monitor.json, and clear scan cache."""
    monitor_path = get_monitor_config_path(home_override)
    current = load_monitor_config(home_override=home_override)
    updated = normalize_monitor_config(patch, base=current)
    atomic_write_json(monitor_path, updated)
    _invalidate_monitor_config_cache(monitor_path)
    _clear_external_cache()
    return updated


def reset_monitor_config(home_override: Path | str | None = None) -> dict[str, Any]:
    """Reset monitor.json to defaults atomically and clear scan cache."""
    monitor_path = get_monitor_config_path(home_override)
    defaults = copy.deepcopy(DEFAULT_MONITOR_CONFIG)
    atomic_write_json(monitor_path, defaults)
    _invalidate_monitor_config_cache(monitor_path)
    _clear_external_cache()
    return defaults
