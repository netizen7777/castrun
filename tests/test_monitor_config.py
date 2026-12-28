"""Tests for unified monitor configuration (~/.castrun/monitor.json) and integrations."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from castrun.config import DEFAULT_CONFIG
from castrun.external_sessions import (
    ExternalScanRoots,
    clear_external_sessions_cache,
    is_external_session_scan_enabled,
    list_external_sessions,
)
from castrun.models import PlanSpec, RunManifest
from castrun.monitor_config import (
    DEFAULT_MONITOR_CONFIG,
    SUPPORTED_OVERLAY_HOSTS,
    get_monitor_config_path,
    load_monitor_config,
    normalize_monitor_config,
    reset_monitor_config,
    save_monitor_config,
)
from castrun.notify import notify_run_complete
from castrun.store import RunStore

NOW = 1_700_000_000.0


def _roots(tmp_path: Path) -> ExternalScanRoots:
    return ExternalScanRoots(
        antigravity_brain=tmp_path / "brain",
        antigravity_ide_workspace=tmp_path / "agy-ws",
        cursor_projects=tmp_path / "cursor-projects",
        cursor_user=tmp_path / "cursor-user",
        codebuddy_projects=tmp_path / "cb-projects",
        codebuddy_ide_workspace=tmp_path / "cb-ws",
    )


def _write_cursor_session(roots: ExternalScanRoots, session_id: str, age: int) -> None:
    path = roots.cursor_projects / "proj" / "agent-transcripts" / session_id / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": session_id}]}})
    path.write_text(line + "\n", encoding="utf-8")
    os.utime(path, (NOW - age, NOW - age))


def _make_manifest(status: str = "completed") -> RunManifest:
    return RunManifest(
        run_id="run-mc-1",
        run_name="monitor-cfg-demo",
        status=status,
        created_at="2026-12-22T00:00:00Z",
        updated_at="2026-12-22T00:00:01Z",
        plan=PlanSpec(run_name="monitor-cfg-demo", tasks=[]),
        origin="unknown",
    )


def test_default_schema_and_path(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    assert get_monitor_config_path(home) == home.resolve() / "monitor.json"
    assert SUPPORTED_OVERLAY_HOSTS == (
        "antigravity_desktop",
        "antigravity_ide",
        "cursor",
        "codebuddy",
        "vscode",
    )
    assert set(DEFAULT_MONITOR_CONFIG.keys()) == {
        "schema_version",
        "capsule",
        "view",
        "office",
        "appearance",
        "integrations",
        "service",
        "retention",
    }
    assert DEFAULT_MONITOR_CONFIG["schema_version"] == 1
    assert DEFAULT_MONITOR_CONFIG["capsule"]["enabled"] is True
    assert DEFAULT_MONITOR_CONFIG["capsule"]["hosts"] == {h: True for h in SUPPORTED_OVERLAY_HOSTS}
    assert DEFAULT_MONITOR_CONFIG["capsule"]["idle_mode"] == "icon"
    assert DEFAULT_MONITOR_CONFIG["capsule"]["slots"] == ["active_count", "progress", "elapsed", "alert"]
    assert DEFAULT_MONITOR_CONFIG["capsule"]["position"] == "auto"
    assert DEFAULT_MONITOR_CONFIG["capsule"]["click_target"] == "auto"
    assert DEFAULT_MONITOR_CONFIG["capsule"]["hide_ide_statusbar_when_mounted"] is False
    assert DEFAULT_MONITOR_CONFIG["capsule"]["hover"] == {
        "enabled": True,
        "show_mini_office": True,
        "show_quick_actions": True,
        "recent_runs_limit": 3,
    }
    assert DEFAULT_MONITOR_CONFIG["view"] == {
        "default_scope": "workspace",
        "default_tab": "timeline",
        "hide_thinking": False,
        "diff_view_mode": "unified",
        "auto_refresh": True,
        "poll_interval_ms": 3000,
        "history_limit": 30,
        "auto_open_on_new_run": False,
        "open_file_column": "beside",
    }
    assert DEFAULT_MONITOR_CONFIG["office"] == {
        "open": True,
        "dock": "top",
        "height_mode": "auto",
        "height": 160,
        "scope": "run",
        "show_external": True,
        "fps_mode": "normal",
    }
    assert DEFAULT_MONITOR_CONFIG["appearance"] == {
        "theme": "host",
        "density": "standard",
        "accent": "host",
        "reduced_motion": "system",
        "language": "auto",
    }
    assert DEFAULT_MONITOR_CONFIG["integrations"] == {
        "scan_external_sessions": False,
        "external_max_age_seconds": 1800,
        "notify_on_complete": True,
        "notify_on_fail": True,
        "notify_sound": True,
    }
    assert DEFAULT_MONITOR_CONFIG["service"] == {
        "admin_port": 28891,
        "auto_patch_debug_port": False,
        "authorized_hosts": [],
    }

    loaded = load_monitor_config(home_override=home)
    assert loaded == DEFAULT_MONITOR_CONFIG
    assert loaded is not DEFAULT_MONITOR_CONFIG
    loaded["capsule"]["slots"].append("extra")
    assert DEFAULT_MONITOR_CONFIG["capsule"]["slots"] == ["active_count", "progress", "elapsed", "alert"]


def test_compat_fallback_and_jsonc_config_untouched(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    home.mkdir()
    jsonc = """// user comments must remain untouched
{
  /* block comment */
  "monitor": {
    "scan_external_sessions": true,
  },
  "notifications": {
    "macos": false,
    "sound": "",
  },
}
"""
    cfg_path = home / "config.json"
    cfg_path.write_text(jsonc, encoding="utf-8")
    before_bytes = cfg_path.read_bytes()

    loaded = load_monitor_config(home_override=home)
    assert loaded["integrations"]["scan_external_sessions"] is True
    assert loaded["integrations"]["notify_on_complete"] is False
    assert loaded["integrations"]["notify_on_fail"] is False
    assert loaded["integrations"]["notify_sound"] is False
    assert cfg_path.read_bytes() == before_bytes

    # Patch monitor.json overrides only specified keys and NEVER touches config.json
    saved = save_monitor_config(
        {"integrations": {"scan_external_sessions": False, "notify_on_complete": True}},
        home_override=home,
    )
    assert saved["integrations"]["scan_external_sessions"] is False
    assert saved["integrations"]["notify_on_complete"] is True
    assert saved["integrations"]["notify_on_fail"] is False
    assert saved["integrations"]["notify_sound"] is False
    assert get_monitor_config_path(home).is_file()
    assert cfg_path.read_bytes() == before_bytes

    # Reset monitor.json also NEVER touches config.json
    reset = reset_monitor_config(home_override=home)
    assert reset == DEFAULT_MONITOR_CONFIG
    assert cfg_path.read_bytes() == before_bytes


def test_corrupt_files_fall_back_safely(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    home.mkdir()
    (home / "config.json").write_text("{broken json", encoding="utf-8")
    assert load_monitor_config(home_override=home) == DEFAULT_MONITOR_CONFIG

    # Valid config.json compat + corrupt monitor.json
    (home / "config.json").write_text(
        json.dumps({"monitor": {"scan_external_sessions": True}}),
        encoding="utf-8",
    )
    (home / "monitor.json").write_text("not-json-at-all", encoding="utf-8")
    loaded = load_monitor_config(home_override=home)
    assert loaded["integrations"]["scan_external_sessions"] is True

    # Non-dict JSON in monitor.json
    (home / "monitor.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    assert load_monitor_config(home_override=home)["integrations"]["scan_external_sessions"] is True


def test_normalize_prunes_unknown_clamps_ranges_and_dedups_lists() -> None:
    raw = {
        "schema_version": 999,
        "unknown_root": {"evil": 1},
        "capsule": {
            "enabled": "yes",  # invalid bool -> default True
            "idle_mode": "invalid_mode",  # invalid enum -> default icon
            "position": "after_usage",
            "click_target": "browser",
            "hosts": {
                "cursor": False,
                "unknown_host": True,
                "vscode": "nope",  # invalid bool -> default True
            },
            "slots": ["elapsed", "bogus", "elapsed", "alert", "active_count"],
            "hover": {
                "recent_runs_limit": 99,  # clamp to 5
                "show_mini_office": False,
                "extra_hover": True,
            },
            "extra_capsule": "drop",
        },
        "view": {
            "poll_interval_ms": 100,  # clamp to 1000
            "history_limit": 999,  # clamp to 200
            "default_tab": "logs",
            "extra_view": 1,
        },
        "office": {
            "height": True,  # bool must NOT be accepted as int 1 -> default 160
            "height_mode": "custom",
            "fps_mode": "eco",
            "dock": "bottom",
        },
        "appearance": {
            "theme": "dark",
            "density": "compact",
            "accent": "emerald",
            "reduced_motion": "always",
            "language": "en",
        },
        "integrations": {
            "external_max_age_seconds": 10,  # clamp to 300
        },
        "service": {
            "admin_port": 70000,  # clamp to 65535
            "auto_patch_debug_port": True,
            "authorized_hosts": ["vscode", "bogus", "cursor", "vscode"],
        },
    }
    norm = normalize_monitor_config(raw)
    assert norm["schema_version"] == 1
    assert "unknown_root" not in norm
    assert "extra_capsule" not in norm["capsule"]
    assert "extra_hover" not in norm["capsule"]["hover"]
    assert "extra_view" not in norm["view"]
    assert norm["capsule"]["enabled"] is True
    assert norm["capsule"]["idle_mode"] == "icon"
    assert norm["capsule"]["position"] == "after_usage"
    assert norm["capsule"]["click_target"] == "browser"
    assert norm["capsule"]["hosts"] == {
        "antigravity_desktop": True,
        "antigravity_ide": True,
        "cursor": False,
        "codebuddy": True,
        "vscode": True,
    }
    assert norm["capsule"]["slots"] == ["elapsed", "alert", "active_count"]
    assert norm["capsule"]["hover"]["recent_runs_limit"] == 5
    assert norm["capsule"]["hover"]["show_mini_office"] is False
    assert norm["view"]["poll_interval_ms"] == 1000
    assert norm["view"]["history_limit"] == 200
    assert norm["view"]["default_tab"] == "logs"
    assert norm["office"]["height"] == 160
    assert norm["office"]["height_mode"] == "custom"
    assert norm["office"]["fps_mode"] == "eco"
    assert norm["office"]["dock"] == "bottom"
    assert norm["appearance"] == {
        "theme": "dark",
        "density": "compact",
        "accent": "emerald",
        "reduced_motion": "always",
        "language": "en",
    }
    assert norm["integrations"]["external_max_age_seconds"] == 300
    assert norm["service"] == {
        "admin_port": 65535,
        "auto_patch_debug_port": True,
        "authorized_hosts": ["vscode", "cursor"],
    }

    # Lower bounds & empty slots subset
    clamped_low = normalize_monitor_config(
        {
            "capsule": {"slots": [], "hover": {"recent_runs_limit": 0}},
            "view": {"poll_interval_ms": 1, "history_limit": 1},
            "office": {"height": 50},
            "integrations": {"external_max_age_seconds": 999999},
            "service": {"admin_port": 80},
        }
    )
    assert clamped_low["capsule"]["slots"] == []
    assert clamped_low["capsule"]["hover"]["recent_runs_limit"] == 1
    assert clamped_low["view"]["poll_interval_ms"] == 1000
    assert clamped_low["view"]["history_limit"] == 10
    assert clamped_low["office"]["height"] == 120
    assert clamped_low["integrations"]["external_max_age_seconds"] == 86400
    assert clamped_low["service"]["admin_port"] == 1024


def test_deep_partial_patch_preserves_siblings_and_clears_cache(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    roots = _roots(tmp_path)
    _write_cursor_session(roots, "sess-1", age=20)
    clear_external_sessions_cache()

    first = save_monitor_config(
        {
            "capsule": {"hosts": {"cursor": False}, "hover": {"show_quick_actions": False}},
            "integrations": {"scan_external_sessions": True, "external_max_age_seconds": 600},
        },
        home_override=home,
    )
    assert first["capsule"]["hosts"]["cursor"] is False
    assert first["capsule"]["hosts"]["vscode"] is True
    assert first["capsule"]["hover"]["show_quick_actions"] is False
    assert first["capsule"]["hover"]["show_mini_office"] is True

    # Populate cache
    res1 = list_external_sessions(home_override=home, scan_roots=roots, now=NOW)
    assert [s["session_id"] for s in res1["sessions"]] == ["sess-1"]
    _write_cursor_session(roots, "sess-2", age=10)

    # Second patch keeps first patch's nested fields and clears cache
    second = save_monitor_config({"view": {"hide_thinking": True}}, home_override=home)
    assert second["capsule"]["hosts"]["cursor"] is False
    assert second["capsule"]["hover"]["show_quick_actions"] is False
    assert second["view"]["hide_thinking"] is True
    assert second["integrations"]["scan_external_sessions"] is True
    assert second["integrations"]["external_max_age_seconds"] == 600

    res2 = list_external_sessions(home_override=home, scan_roots=roots, now=NOW)
    assert {s["session_id"] for s in res2["sessions"]} == {"sess-1", "sess-2"}

    # No leftover .tmp files
    tmp_files = [p for p in home.iterdir() if p.name.endswith(".tmp")]
    assert tmp_files == []


def test_external_sessions_prefers_monitor_json_and_max_age(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    home.mkdir()
    roots = _roots(tmp_path)
    _write_cursor_session(roots, "recent-400", age=400)
    _write_cursor_session(roots, "older-2000", age=2000)

    # config.json enables, monitor.json explicitly disables -> disabled
    (home / "config.json").write_text(
        json.dumps({"monitor": {"scan_external_sessions": True}}),
        encoding="utf-8",
    )
    assert is_external_session_scan_enabled(home_override=home) is True

    save_monitor_config({"integrations": {"scan_external_sessions": False}}, home_override=home)
    assert is_external_session_scan_enabled(home_override=home) is False
    assert list_external_sessions(home_override=home, now=NOW, bypass_cache=True) == {
        "sessions": [],
        "disabled": True,
    }

    # monitor.json enables with custom external_max_age_seconds = 3600
    (home / "config.json").write_text(
        json.dumps({"monitor": {"scan_external_sessions": False}}),
        encoding="utf-8",
    )
    save_monitor_config(
        {"integrations": {"scan_external_sessions": True, "external_max_age_seconds": 3600}},
        home_override=home,
    )
    assert is_external_session_scan_enabled(home_override=home) is True

    res_default = list_external_sessions(home_override=home, scan_roots=roots, now=NOW, bypass_cache=True)
    assert {s["session_id"] for s in res_default["sessions"]} == {"recent-400", "older-2000"}

    # Explicit max_age_seconds overrides monitor.json
    res_explicit = list_external_sessions(
        home_override=home,
        scan_roots=roots,
        now=NOW,
        max_age_seconds=500,
        bypass_cache=True,
    )
    assert {s["session_id"] for s in res_explicit["sessions"]} == {"recent-400"}


def test_notify_respects_monitor_json_controls(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    store = RunStore(home_override=home)

    # Without monitor.json: original behavior (config["notifications"]["macos"] / sound)
    with patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner:
        notify_run_complete(_make_manifest("completed"), "hi", DEFAULT_CONFIG, False, store)
        banner.assert_called_once()
        assert banner.call_args.kwargs["sound"] == "Glass"

    # With monitor.json: notify_on_complete=False, notify_on_fail=True, notify_sound=False
    save_monitor_config(
        {
            "integrations": {
                "notify_on_complete": False,
                "notify_on_fail": True,
                "notify_sound": False,
            }
        },
        home_override=home,
    )
    with patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner:
        rec_ok = notify_run_complete(_make_manifest("completed"), "hi", DEFAULT_CONFIG, False, store)
        banner.assert_not_called()
        assert rec_ok["macos_ok"] is False

    with patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner:
        rec_fail = notify_run_complete(_make_manifest("failed"), "hi", DEFAULT_CONFIG, False, store)
        banner.assert_called_once()
        assert banner.call_args.kwargs["sound"] == ""
        assert rec_fail["macos_ok"] is True

    # Reverse: notify_on_complete=True, notify_on_fail=False, notify_sound=True
    save_monitor_config(
        {
            "integrations": {
                "notify_on_complete": True,
                "notify_on_fail": False,
                "notify_sound": True,
            }
        },
        home_override=home,
    )
    with patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner:
        notify_run_complete(_make_manifest("failed"), "hi", DEFAULT_CONFIG, False, store)
        banner.assert_not_called()

    with patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner:
        notify_run_complete(_make_manifest("completed"), "hi", DEFAULT_CONFIG, False, store)
        banner.assert_called_once()
        assert banner.call_args.kwargs["sound"] == "Glass"


def test_appearance_language_default_persistence_and_fallback(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"

    # Default is "auto"
    assert load_monitor_config(home_override=home)["appearance"]["language"] == "auto"

    # Valid values persist to monitor.json
    for lang in ("zh-CN", "en", "auto"):
        saved = save_monitor_config({"appearance": {"language": lang}}, home_override=home)
        assert saved["appearance"]["language"] == lang
        assert load_monitor_config(home_override=home)["appearance"]["language"] == lang

    # Invalid values fall back to default (when no prior value) or current value
    for bad in ("fr", "zh", "en-US", "", None, 123, True):
        assert normalize_monitor_config({"appearance": {"language": bad}})["appearance"]["language"] == "auto"

    save_monitor_config({"appearance": {"language": "en"}}, home_override=home)
    updated = save_monitor_config({"appearance": {"language": "invalid"}}, home_override=home)
    assert updated["appearance"]["language"] == "en"
    assert load_monitor_config(home_override=home)["appearance"]["language"] == "en"


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_external_sessions_cache()
    yield
    clear_external_sessions_cache()
