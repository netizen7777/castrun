"""Focused unit and CLI tests for `castrun doctor` environment diagnostics."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from castrun import __version__, cli
from castrun import doctor
from castrun.i18n import set_runtime_lang
from castrun.models import QuotaBucket, QuotaGroup, QuotaSnapshot
from castrun.platform_utils import CowProbeResult
from castrun.security import set_writes_paused, trust_repo_hooks


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        check=True,
    )
    (repo_dir / "README.md").write_text("# Sample Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "init"], check=True)


def _patch_healthy_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    create_home: bool = True,
    create_config: bool = True,
    create_skills: bool = True,
) -> tuple[Path, Path]:
    """Isolate doctor dependencies onto tmp_path with deterministic healthy stubs."""
    fake_user_home = tmp_path / "user-home"
    fake_user_home.mkdir(parents=True, exist_ok=True)
    castrun_home = tmp_path / "castrun-home"
    if create_home:
        castrun_home.mkdir(parents=True, exist_ok=True)
    if create_config:
        castrun_home.mkdir(parents=True, exist_ok=True)
        (castrun_home / "config.json").write_text(
            json.dumps({"default_track": "default"}, indent=2) + "\n",
            encoding="utf-8",
        )
    if create_skills:
        skill_dir = fake_user_home / ".agents" / "skills" / "castrun"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text("# CastRun Skill\n", encoding="utf-8")

    monkeypatch.setenv("HOME", str(fake_user_home))
    monkeypatch.setenv("USERPROFILE", str(fake_user_home))
    monkeypatch.setenv("CASTRUN_HOME", str(castrun_home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_user_home))

    monkeypatch.setattr(
        doctor,
        "probe_cow_support",
        lambda src, dst: CowProbeResult(True, "apfs", True, None),
    )
    monkeypatch.setattr(
        doctor,
        "resolve_proxy_env",
        lambda base=None: ({"NO_PROXY": "localhost,127.0.0.1"}, None),
    )
    monkeypatch.setattr(
        doctor,
        "discover_agents",
        lambda home_override=None, config=None, quota=None, env_path=None: [
            {
                "id": "antigravity",
                "name": "Antigravity",
                "transport": "cli",
                "installed": True,
                "binary_path": "/usr/local/bin/agy",
                "tracks": ["default"],
                "cooldown_remaining_seconds": 0,
                "cooldown_reason": None,
                "login": "castrun quota login",
            }
        ],
    )
    monkeypatch.setattr(
        doctor,
        "get_overlay_diagnostics",
        lambda home_override=None, **kwargs: {
            "capsule_enabled": True,
            "admin_port": 28891,
            "daemon": {
                "running": True,
                "pid": 12345,
                "standalone": False,
                "owners": [],
                "mounted_hosts": ["antigravity_desktop"],
            },
            "hosts": [],
        },
    )
    monkeypatch.setattr(
        doctor.importlib.util,
        "find_spec",
        lambda name: object() if name in {"mcp", "starlette", "uvicorn"} else None,
    )
    return castrun_home, fake_user_home


def _checks_by_id(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in report["checks"]}


def test_doctor_healthy_json_contract_and_read_only_zero_network(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(
        monkeypatch,
        tmp_path,
        create_home=False,
        create_config=False,
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    def _forbid_fetch(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("fetch_agy_usage must not be called when live=False")

    monkeypatch.setattr("castrun.quota.fetch_agy_usage", _forbid_fetch)

    probed_pairs: list[tuple[Path, Path]] = []

    def _fake_cow(src: Path | str, dst: Path | str) -> CowProbeResult:
        probed_pairs.append((Path(src), Path(dst)))
        return CowProbeResult(True, "apfs", True, None)

    monkeypatch.setattr(doctor, "probe_cow_support", _fake_cow)

    report = doctor.run_doctor(live=False, home_override=castrun_home, cwd=work_dir)

    assert report["schema_version"] == 1
    assert report["castrun_version"] == __version__
    assert report["live"] is False
    assert report["ok"] is True

    # Strict read-only: home_dir and runs/ must NOT be created when missing
    assert not castrun_home.exists()
    assert probed_pairs, "probe_cow_support must be invoked"
    assert probed_pairs[0][0] == work_dir.resolve()
    assert probed_pairs[0][1] == tmp_path.resolve()

    # Summary counts match checks exactly
    counts = {"ok": 0, "warn": 0, "fail": 0}
    groups_seen: set[str] = set()
    for item in report["checks"]:
        assert set(item.keys()) == {"id", "group", "status", "message", "details", "fix_hint"}
        assert item["status"] in {"ok", "warn", "fail"}
        assert isinstance(item["details"], dict)
        counts[item["status"]] += 1
        groups_seen.add(item["group"])

    assert report["summary"] == counts
    assert report["ok"] is (counts["fail"] == 0)
    assert {"runtime", "cow", "network", "config", "agents", "stack"} <= groups_seen
    assert "workspace" not in groups_seen

    by_id = _checks_by_id(report)
    assert by_id["config.main"]["status"] == "warn"
    assert "castrun init" in (by_id["config.main"]["fix_hint"] or "")

    runtime_checks = [item for item in report["checks"] if item["group"] == "runtime"]
    assert runtime_checks
    assert runtime_checks[0]["id"] == "runtime.castrun"
    assert runtime_checks[0]["status"] == "ok"
    assert runtime_checks[0]["details"]["version"] == __version__
    assert runtime_checks[0]["details"]["mismatches"] == []


def test_doctor_runtime_castrun_version_drift_and_standalone_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)

    # (a) Source repo with component version drift -> warn with non-empty mismatches
    fake_repo = tmp_path / "sample-repo"
    fake_doctor_py = fake_repo / "castrun" / "doctor.py"
    fake_doctor_py.parent.mkdir(parents=True, exist_ok=True)
    fake_doctor_py.write_text("# placeholder\n", encoding="utf-8")
    (fake_repo / "pyproject.toml").write_text("[project]\nname = 'castrun'\n", encoding="utf-8")

    # Matching component (with leading 'v' prefix normalization) should not trigger mismatch
    matched_manifest = fake_repo / "ui" / "package.json"
    matched_manifest.parent.mkdir(parents=True, exist_ok=True)
    matched_manifest.write_text(json.dumps({"version": f"v{__version__}"}), encoding="utf-8")

    drifted_manifest = fake_repo / "ide-extension" / "package.json"
    drifted_manifest.parent.mkdir(parents=True, exist_ok=True)
    drifted_manifest.write_text(json.dumps({"version": "999.0.0"}), encoding="utf-8")

    monkeypatch.setattr(doctor, "__file__", str(fake_doctor_py))
    rep_drift = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    castrun_drift = _checks_by_id(rep_drift)["runtime.castrun"]

    assert rep_drift["ok"] is True
    assert rep_drift["castrun_version"] == __version__
    assert castrun_drift["status"] == "warn"
    assert castrun_drift["details"]["version"] == __version__
    assert castrun_drift["details"]["mismatches"] == [
        {
            "component": "ide-extension/package.json",
            "version": "999.0.0",
            "expected": __version__,
        }
    ]
    assert "ide-extension/package.json=999.0.0" in castrun_drift["message"]

    # Ensure mismatch message survives cp1252 stream in both languages
    set_runtime_lang("en")
    try:
        rep_drift_en = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
        drift_text_en = doctor.format_doctor_report(rep_drift_en)
        assert f"v{__version__}" in drift_text_en.splitlines()[0]
        assert drift_text_en.encode("cp1252")
    finally:
        set_runtime_lang(None)

    set_runtime_lang("zh-CN")
    try:
        rep_drift_zh = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
        drift_text_zh = doctor.format_doctor_report(rep_drift_zh)
        assert f"v{__version__}" in drift_text_zh.splitlines()[0]
        buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="replace")
        buf.write(drift_text_zh)
        buf.flush()
    finally:
        set_runtime_lang(None)

    # (b) Standalone installed package without repo pyproject.toml -> silently ok
    fake_site = tmp_path / "site-packages" / "castrun" / "doctor.py"
    fake_site.parent.mkdir(parents=True, exist_ok=True)
    fake_site.write_text("# placeholder\n", encoding="utf-8")

    monkeypatch.setattr(doctor, "__file__", str(fake_site))
    rep_pkg = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    castrun_pkg = _checks_by_id(rep_pkg)["runtime.castrun"]

    assert rep_pkg["ok"] is True
    assert castrun_pkg["status"] == "ok"
    assert castrun_pkg["details"]["version"] == __version__
    assert castrun_pkg["details"]["mismatches"] == []


def test_doctor_runtime_python_git_and_releases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)

    # Simulate Python 3.10, missing git, and broken current release link
    monkeypatch.setattr(doctor.sys, "version_info", SimpleNamespace(major=3, minor=10, micro=9))
    monkeypatch.setattr(doctor.shutil, "which", lambda name, *a, **kw: None if name == "git" else "/usr/bin/x")
    monkeypatch.setattr(
        doctor,
        "list_releases",
        lambda home=None: {
            "home_dir": str(castrun_home),
            "current": None,
            "releases": [{"release_id": "20260101-000000-v1.0.0", "version": "1.0.0", "is_current": False}],
        },
    )

    report = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    by_id = _checks_by_id(report)

    assert report["ok"] is False
    assert by_id["runtime.python"]["status"] == "fail"
    assert by_id["runtime.git"]["status"] == "fail"
    assert by_id["runtime.releases"]["status"] == "warn"
    assert by_id["runtime.releases"]["fix_hint"]


def test_doctor_cow_cross_volume_and_unsupported_are_warn_not_fail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)

    # Cross-volume case
    monkeypatch.setattr(
        doctor,
        "probe_cow_support",
        lambda src, dst: CowProbeResult(False, "none", False, "cross_volume"),
    )
    report_xv = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    cow_xv = _checks_by_id(report_xv)["cow.support"]
    assert report_xv["ok"] is True
    assert cow_xv["status"] == "warn"
    assert "CASTRUN_HOME" in (cow_xv["fix_hint"] or "")
    assert "symlink" in cow_xv["message"].lower()

    # Unsupported OS/filesystem case
    monkeypatch.setattr(
        doctor,
        "probe_cow_support",
        lambda src, dst: CowProbeResult(False, "none", False, "unsupported_os"),
    )
    report_os = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    cow_os = _checks_by_id(report_os)["cow.support"]
    assert report_os["ok"] is True
    assert cow_os["status"] == "warn"
    assert "symlink" in cow_os["message"].lower()


def test_doctor_network_pac_warning_and_proxy_redaction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)

    monkeypatch.setattr(
        doctor,
        "resolve_proxy_env",
        lambda base=None: (
            {"NO_PROXY": "localhost,127.0.0.1"},
            "System proxy uses PAC (http://proxy.example.com/proxy.pac); could not inject a static proxy",
        ),
    )
    report_pac = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    net_pac = _checks_by_id(report_pac)["network.proxy"]
    assert net_pac["status"] == "warn"
    assert "PAC" in net_pac["message"]
    assert net_pac["fix_hint"] and "HTTPS_PROXY" in net_pac["fix_hint"]

    # Static proxy with credentials must not leak password in message or details
    monkeypatch.setattr(
        doctor,
        "resolve_proxy_env",
        lambda base=None: (
            {
                "HTTPS_PROXY": "http://alice:supersecretpass@proxy.example.com:8080",
                "NO_PROXY": "localhost,127.0.0.1",
            },
            None,
        ),
    )
    report_proxy = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    net_proxy = _checks_by_id(report_proxy)["network.proxy"]
    assert net_proxy["status"] == "ok"
    serialized = json.dumps(net_proxy, ensure_ascii=False)
    assert "supersecretpass" not in serialized


def test_doctor_config_corrupt_and_pause_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)
    (castrun_home / "config.json").write_text("{broken json", encoding="utf-8")
    (castrun_home / "monitor.json").write_text("[not-an-object]", encoding="utf-8")
    set_writes_paused(True, reason="maintenance", home_override=castrun_home)

    report = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    by_id = _checks_by_id(report)

    assert report["ok"] is False
    assert by_id["config.main"]["status"] == "fail"
    assert by_id["config.monitor"]["status"] == "fail"
    assert by_id["config.pause_writes"]["status"] == "warn"
    assert "castrun unpause" in (by_id["config.pause_writes"]["fix_hint"] or "")


def test_doctor_agents_missing_cooldown_and_live_quota(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)

    # 1. No agents installed -> fail
    monkeypatch.setattr(
        doctor,
        "discover_agents",
        lambda **kwargs: [
            {
                "id": "antigravity",
                "name": "Antigravity",
                "transport": "cli",
                "installed": False,
                "binary_path": None,
                "tracks": ["default"],
                "cooldown_remaining_seconds": 0,
                "cooldown_reason": None,
                "login": "castrun quota login",
            }
        ],
    )
    rep_none = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    assert rep_none["ok"] is False
    assert _checks_by_id(rep_none)["agents.installed"]["status"] == "fail"

    # 2. Installed + cooling down + live=True error diagnostics
    captured_fetch: list[bool] = []

    def _fake_quota(config: dict[str, Any], force_refresh: bool = False, home_override: Any = None, fetch: bool = True) -> QuotaSnapshot:
        captured_fetch.append(bool(fetch))
        return QuotaSnapshot(
            agy_groups=[],
            agy_error="agy CLI is not logged in",
            cursor_level="normal",
            cooldowns={"cursor": {"worker": "cursor", "until": 9999999999.0, "reason": "rate_limit"}},
        )

    monkeypatch.setattr(doctor, "get_quota_snapshot", _fake_quota)
    monkeypatch.setattr(
        doctor,
        "discover_agents",
        lambda **kwargs: [
            {
                "id": "cursor",
                "name": "Cursor",
                "transport": "cli",
                "installed": True,
                "binary_path": "/usr/local/bin/cursor",
                "tracks": ["default"],
                "cooldown_remaining_seconds": 600,
                "cooldown_reason": "rate_limit",
                "login": "cursor login",
            }
        ],
    )

    rep_live = doctor.run_doctor(live=True, home_override=castrun_home, cwd=tmp_path)
    by_id = _checks_by_id(rep_live)
    assert rep_live["live"] is True
    assert captured_fetch == [True]
    assert by_id["agents.installed"]["status"] == "ok"
    assert by_id["agents.cooldowns"]["status"] == "warn"
    assert "castrun quota clear" in (by_id["agents.cooldowns"]["fix_hint"] or "")
    assert by_id["agents.quota"]["status"] == "warn"
    assert "not logged in" in by_id["agents.quota"]["message"]

    # 3. live=True healthy quota snapshot
    monkeypatch.setattr(
        doctor,
        "get_quota_snapshot",
        lambda config, **kwargs: QuotaSnapshot(
            agy_groups=[
                QuotaGroup(
                    name="Gemini Models",
                    buckets=[QuotaBucket(id="b1", window="5h", remaining_fraction=0.85)],
                )
            ],
            agy_error=None,
        ),
    )
    rep_live_ok = doctor.run_doctor(live=True, home_override=castrun_home, cwd=tmp_path)
    by_id_ok = _checks_by_id(rep_live_ok)
    assert by_id_ok["agents.quota"]["status"] == "ok"
    assert "85%" in by_id_ok["agents.quota"]["message"]


def test_doctor_stack_optional_deps_skills_and_overlay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, fake_user_home = _patch_healthy_env(
        monkeypatch,
        tmp_path,
        create_skills=False,
    )
    # Create a broken symlink at ~/.agents/skills/castrun
    skills_parent = fake_user_home / ".agents" / "skills"
    skills_parent.mkdir(parents=True, exist_ok=True)
    broken_link = skills_parent / "castrun"
    os.symlink(tmp_path / "nonexistent-skill-target", broken_link)

    monkeypatch.setattr(
        doctor.importlib.util,
        "find_spec",
        lambda name: object() if name == "mcp" else None,
    )
    monkeypatch.setattr(
        doctor,
        "get_overlay_diagnostics",
        lambda home_override=None, **kwargs: {
            "capsule_enabled": True,
            "admin_port": 28891,
            "daemon": {"running": False, "pid": None, "standalone": False, "owners": [], "mounted_hosts": []},
            "hosts": [{"host": "cursor", "status": "not_installed"}],
        },
    )

    report = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
    by_id = _checks_by_id(report)

    assert report["ok"] is True
    assert by_id["stack.optional_deps"]["status"] == "warn"
    assert set(by_id["stack.optional_deps"]["details"]["missing"]) == {"starlette", "uvicorn"}
    assert by_id["stack.skills"]["status"] == "warn"
    assert "castrun self sync-skills" in (by_id["stack.skills"]["fix_hint"] or "")
    assert by_id["stack.overlay"]["status"] in {"ok", "warn"}


def test_doctor_workspace_git_toolchains_and_repo_hooks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)
    repo_dir = tmp_path / "sample-app"
    _init_git_repo(repo_dir)
    (repo_dir / "package.json").write_text(
        json.dumps({"name": "sample-app", "scripts": {"test": "vitest"}}),
        encoding="utf-8",
    )
    (repo_dir / ".castrun.json").write_text(
        json.dumps({"setup_cmd": "npm ci", "verify_cmd": "npm test"}),
        encoding="utf-8",
    )

    # Untrusted hooks -> warn with --trust-repo-hooks hint
    rep_untrusted = doctor.run_doctor(
        workspace=str(repo_dir),
        home_override=castrun_home,
        cwd=tmp_path,
    )
    by_id = _checks_by_id(rep_untrusted)
    assert rep_untrusted["ok"] is True
    assert by_id["workspace.git"]["status"] == "warn"  # dirty due to untracked files
    assert by_id["workspace.toolchains"]["status"] == "ok"
    assert by_id["workspace.repo_config"]["status"] == "warn"
    assert "--trust-repo-hooks" in (by_id["workspace.repo_config"]["fix_hint"] or "")

    # Trust hooks -> repo_config becomes ok
    trust_repo_hooks(repo_dir, home_override=castrun_home)
    rep_trusted = doctor.run_doctor(
        workspace=str(repo_dir),
        home_override=castrun_home,
        cwd=tmp_path,
    )
    assert _checks_by_id(rep_trusted)["workspace.repo_config"]["status"] == "ok"

    # Corrupt .castrun.json -> fail
    (repo_dir / ".castrun.json").write_text("{corrupt", encoding="utf-8")
    rep_bad = doctor.run_doctor(
        workspace=str(repo_dir),
        home_override=castrun_home,
        cwd=tmp_path,
    )
    assert rep_bad["ok"] is False
    assert _checks_by_id(rep_bad)["workspace.repo_config"]["status"] == "fail"

    # Missing workspace -> fail
    rep_missing = doctor.run_doctor(
        workspace=str(tmp_path / "does-not-exist"),
        home_override=castrun_home,
        cwd=tmp_path,
    )
    assert rep_missing["ok"] is False
    assert _checks_by_id(rep_missing)["workspace.resolve"]["status"] == "fail"


def test_format_doctor_report_bilingual_dedup_fixes_and_cp1252_safe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    castrun_home, _ = _patch_healthy_env(
        monkeypatch,
        tmp_path,
        create_config=False,
        create_skills=False,
    )
    # English report must be strictly cp1252-encodable
    set_runtime_lang("en")
    try:
        report_en = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
        # Inject duplicate fix hints to test deduplication
        report_en["checks"].append(
            {
                "id": "custom.dup",
                "group": "config",
                "status": "warn",
                "message": "Duplicate hint check",
                "details": {},
                "fix_hint": "castrun init",
            }
        )
        text_en = doctor.format_doctor_report(report_en)
        encoded = text_en.encode("cp1252")
        assert f"v{__version__}" in text_en.splitlines()[0]
        assert b"[OK]" in encoded
        assert b"[WARN]" in encoded
        assert "Suggested fixes" in text_en
        assert text_en.count("castrun init") == 1

        # Legacy report dict without castrun_version gracefully falls back to __version__
        legacy_report = dict(report_en)
        legacy_report.pop("castrun_version", None)
        legacy_text_en = doctor.format_doctor_report(legacy_report)
        assert f"v{__version__}" in legacy_text_en.splitlines()[0]
        legacy_text_en.encode("cp1252")
    finally:
        set_runtime_lang(None)

    # Chinese report renders localized headings and survives cp1252 stream with errors='replace'
    set_runtime_lang("zh-CN")
    try:
        report_zh = doctor.run_doctor(home_override=castrun_home, cwd=tmp_path)
        text_zh = doctor.format_doctor_report(report_zh)
        assert f"v{__version__}" in text_zh.splitlines()[0]
        assert "[OK]" in text_zh
        assert "[WARN]" in text_zh
        buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="replace")
        buf.write(text_zh)
        buf.flush()
    finally:
        set_runtime_lang(None)

    # Subprocess under PYTHONIOENCODING=cp1252 formats English doctor output cleanly
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "cp1252"
    env["CASTRUN_HOME"] = str(castrun_home)
    env["HOME"] = str(tmp_path / "user-home")
    env["USERPROFILE"] = str(tmp_path / "user-home")
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    proc = subprocess.run(
        [sys.executable, "-m", "castrun.cli", "doctor", "--lang", "en"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert f"v{__version__}" in proc.stdout.splitlines()[0]
    assert "UnicodeEncodeError" not in proc.stderr


def test_cli_doctor_json_and_exit_codes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    castrun_home, _ = _patch_healthy_env(monkeypatch, tmp_path)

    rc_ok = cli.main(["doctor", "--json", "--lang", "en"])
    assert rc_ok == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["castrun_version"] == __version__
    assert payload["ok"] is True
    assert payload["live"] is False

    # Text mode with a failing check exits 1
    (castrun_home / "config.json").write_text("{invalid", encoding="utf-8")
    rc_fail = cli.main(["doctor", "--lang", "en"])
    assert rc_fail == 1
    out_text = capsys.readouterr().out
    assert "[FAIL]" in out_text
    assert "config.main" in out_text
