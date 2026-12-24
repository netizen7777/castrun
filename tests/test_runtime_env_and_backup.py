"""Runtime path helpers, source-checkout warning, live PID scan, and home backup/restore."""

from __future__ import annotations

import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from castrun.cli import main as cli_main
from castrun.config import get_backups_dir, get_home_dir, get_runtime_dir
from castrun.engine import DispatcherEngine
from castrun.runners.antigravity import AntigravityRunner
from castrun.runners.base import RunContext, build_worker_env
from castrun.runtime_env import (
    augment_toolchain_path,
    create_home_backup,
    find_live_run_pids,
    is_runtime_release_path,
    maybe_warn_source_prod_home,
    restore_home_backup,
    sanitize_child_python_env,
    should_warn_source_prod_home,
)


def _unused_pid() -> int:
    pid = 1_000_000
    while pid < 2_000_000:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        except PermissionError:
            pass
        pid += 1
    raise RuntimeError("no unused pid found")


def _write_manifest(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _freeze_backup_clock():
    fixed = datetime(2026, 12, 4, 2, 39, 0, tzinfo=timezone.utc)

    def _now(tz=None):
        return fixed

    return patch("castrun.runtime_env.datetime"), _now, fixed


def test_runtime_and_backups_dirs_follow_home_override(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert get_runtime_dir(home) == home.resolve() / "runtime"
    assert get_backups_dir(home) == home.resolve() / "backups"
    assert get_runtime_dir(home) == get_home_dir(home) / "runtime"
    assert not (home / "runtime").exists()
    assert not (home / "backups").exists()


def test_release_path_requires_runtime_then_releases() -> None:
    release = Path("/opt/castrun/runtime/releases/20261204-000000-abc/castrun")
    assert is_runtime_release_path(release)
    assert is_runtime_release_path(Path("/var/runtime/releases"))
    assert not is_runtime_release_path(Path("/opt/castrun/castrun"))
    assert not is_runtime_release_path(Path("/opt/releases/runtime/castrun"))
    assert not is_runtime_release_path(Path("/opt/runtime-releases/pkg"))


def test_installed_package_is_not_a_release_path() -> None:
    assert not is_runtime_release_path()


def test_warns_for_source_checkout_and_default_home() -> None:
    source = Path("/tmp/src-checkout/castrun")
    assert should_warn_source_prod_home(package_dir=source, env={})


def test_silent_when_home_or_env_or_release_or_worker() -> None:
    source = Path("/tmp/src-checkout/castrun")
    release = Path("/opt/runtime/releases/20261204/castrun")
    cases = [
        dict(home_override="/tmp/explicit-home", package_dir=source, env={}),
        dict(package_dir=source, env={"CASTRUN_HOME": "/tmp/dev-home"}),
        dict(package_dir=source, env={"PYTEST_CURRENT_TEST": "tests/test_x.py::test (call)"}),
        dict(package_dir=source, env={"CASTRUN_SILENCE_DEV_WARN": "1"}),
        dict(package_dir=source, env={"CASTRUN_WORKER": "1"}),
        dict(package_dir=release, env={}),
    ]
    for kwargs in cases:
        assert not should_warn_source_prod_home(**kwargs)


def test_silence_flag_must_be_exact_one() -> None:
    source = Path("/tmp/src-checkout/castrun")
    assert should_warn_source_prod_home(
        package_dir=source,
        env={"CASTRUN_SILENCE_DEV_WARN": "true"},
    )


def test_pytest_process_is_silent_without_explicit_env() -> None:
    assert "PYTEST_CURRENT_TEST" in os.environ
    assert not should_warn_source_prod_home()
    buf = io.StringIO()
    assert not maybe_warn_source_prod_home(stream=buf)
    assert buf.getvalue() == ""


def test_warning_mentions_dev_entry_and_home_env() -> None:
    buf = io.StringIO()
    warned = maybe_warn_source_prod_home(
        stream=buf,
        package_dir=Path("/tmp/src-checkout/castrun"),
        env={},
    )
    text = buf.getvalue()
    assert warned
    assert "castrun-dev" in text
    assert "CASTRUN_HOME" in text


def test_reports_live_active_runs_and_skips_dead_or_finished(tmp_path: Path) -> None:
    home = tmp_path / "home"
    runs = home / "runs"
    live = os.getpid()
    dead = _unused_pid()
    flat = runs / "run-flat" / "manifest.json"
    nested = runs / "codebuddy" / "run-nested" / "manifest.json"
    pending = runs / "cursor" / "run-pending" / "manifest.json"
    dead_path = runs / "antigravity" / "run-dead" / "manifest.json"
    done = runs / "run-done" / "manifest.json"
    zero = runs / "run-zero" / "manifest.json"
    boolean = runs / "run-bool" / "manifest.json"
    _write_manifest(flat, {"run_id": "run-flat", "origin": "cursor", "status": "running", "pid": live})
    _write_manifest(nested, {"run_id": "run-nested", "status": "queued", "pid": live})
    _write_manifest(
        pending,
        {"run_id": "from-manifest", "origin": "other", "status": "pending", "pid": str(live)},
    )
    _write_manifest(
        dead_path,
        {"run_id": "run-dead", "origin": "antigravity", "status": "running", "pid": dead},
    )
    _write_manifest(done, {"run_id": "run-done", "origin": "cursor", "status": "completed", "pid": live})
    _write_manifest(zero, {"run_id": "run-zero", "status": "running", "pid": 0})
    _write_manifest(boolean, {"run_id": "run-bool", "status": "running", "pid": True})
    (runs / "run-flat" / "plan.json").write_text("{}", encoding="utf-8")
    (runs / "broken").mkdir(parents=True)
    (runs / "broken" / "manifest.json").write_text("{", encoding="utf-8")

    rows = find_live_run_pids(home)
    by_id = {row["run_id"]: row for row in rows}
    assert set(by_id) == {"run-flat", "run-nested", "from-manifest"}
    assert by_id["run-flat"]["origin"] == "cursor"
    assert by_id["run-flat"]["pid"] == live
    assert Path(by_id["run-flat"]["manifest_path"]).resolve() == flat.resolve()
    assert by_id["run-nested"]["origin"] == "codebuddy"
    assert by_id["run-nested"]["pid"] == live
    assert by_id["from-manifest"]["origin"] == "other"
    assert by_id["from-manifest"]["pid"] == live


def test_missing_runs_dir_is_empty(tmp_path: Path) -> None:
    assert find_live_run_pids(tmp_path / "missing") == []


def test_permission_error_counts_as_alive(tmp_path: Path) -> None:
    home = tmp_path / "home"
    path = home / "runs" / "run-eperm" / "manifest.json"
    _write_manifest(path, {"run_id": "run-eperm", "origin": "cursor", "status": "running", "pid": 424242})
    with patch("castrun.runtime_env.os.kill", side_effect=PermissionError):
        rows = find_live_run_pids(home)
    assert [row["run_id"] for row in rows] == ["run-eperm"]


def _seed_home(home: Path) -> dict[str, str]:
    config = '{"default_track": "personal"}\n'
    origin_cfg = '{"allowed_workers": ["cursor"]}\n'
    flat_manifest = '{"run_id": "run-flat", "status": "completed"}\n'
    nested_manifest = '{"run_id": "run-nested", "status": "running", "pid": 1}\n'
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(config, encoding="utf-8")
    (home / "configs").mkdir()
    (home / "configs" / "cursor.json").write_text(origin_cfg, encoding="utf-8")
    (home / "configs" / "notes.txt").write_text("skip", encoding="utf-8")
    flat = home / "runs" / "run-flat"
    flat.mkdir(parents=True)
    (flat / "manifest.json").write_text(flat_manifest, encoding="utf-8")
    (flat / "plan.json").write_text("{}\n", encoding="utf-8")
    nested = home / "runs" / "cursor" / "run-nested"
    nested.mkdir(parents=True)
    (nested / "manifest.json").write_text(nested_manifest, encoding="utf-8")
    return {
        "config": config,
        "origin_cfg": origin_cfg,
        "flat_manifest": flat_manifest,
        "nested_manifest": nested_manifest,
    }


def test_round_trip_copies_config_and_manifests_only(tmp_path: Path) -> None:
    home = tmp_path / "home"
    seeded = _seed_home(home)
    freezer, _now, fixed = _freeze_backup_clock()
    with freezer as mock_dt:
        mock_dt.now.side_effect = _now
        backup = create_home_backup(home, reason="manual")

    assert backup.name == "20261204-023900-manual"
    assert backup.parent.resolve() == (home / "backups").resolve()
    meta = json.loads((backup / "backup.json").read_text(encoding="utf-8"))
    expected_files = [
        "config.json",
        "configs/cursor.json",
        "runs/cursor/run-nested/manifest.json",
        "runs/run-flat/manifest.json",
    ]
    assert meta["files"] == expected_files
    assert meta["reason"] == "manual"
    assert meta["home_dir"] == str(home.resolve())
    assert meta["created_at"] == fixed.strftime("%Y-%m-%dT%H:%M:%SZ")
    for rel in expected_files:
        assert (backup / rel).read_text(encoding="utf-8") == (home / rel).read_text(encoding="utf-8")
    assert not (backup / "configs" / "notes.txt").exists()
    assert not (backup / "runs" / "run-flat" / "plan.json").exists()

    (home / "config.json").write_text('{"changed": true}\n', encoding="utf-8")
    (home / "configs" / "cursor.json").unlink()
    restored = restore_home_backup(backup, home)
    assert restored["restored_files"] == expected_files
    assert Path(restored["backup_dir"]).resolve() == backup.resolve()
    assert Path(restored["home_dir"]).resolve() == home.resolve()
    assert (home / "config.json").read_text(encoding="utf-8") == seeded["config"]
    assert (home / "configs" / "cursor.json").read_text(encoding="utf-8") == seeded["origin_cfg"]
    assert (home / "runs" / "run-flat" / "manifest.json").read_text(encoding="utf-8") == seeded["flat_manifest"]

    other = tmp_path / "other-home"
    into_other = restore_home_backup(backup, other)
    assert into_other["restored_files"] == expected_files
    assert (other / "configs" / "cursor.json").read_text(encoding="utf-8") == seeded["origin_cfg"]
    assert not (other / "configs" / "notes.txt").exists()


def test_dedupes_same_timestamp_and_sanitizes_reason(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _seed_home(home)
    freezer, _now, _fixed = _freeze_backup_clock()
    with freezer as mock_dt:
        mock_dt.now.side_effect = _now
        first = create_home_backup(home, reason="migrate origins/../x")
        second = create_home_backup(home, reason="migrate origins/../x")
    assert first.name == "20261204-023900-migrate-origins-x"
    assert second.name == "20261204-023900-migrate-origins-x-2"
    assert first.resolve().parent == (home / "backups").resolve()
    meta = json.loads((first / "backup.json").read_text(encoding="utf-8"))
    assert meta["reason"] == "migrate origins/../x"


def test_can_skip_run_manifests(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _seed_home(home)
    freezer, _now, _fixed = _freeze_backup_clock()
    with freezer as mock_dt:
        mock_dt.now.side_effect = _now
        backup = create_home_backup(home, reason="manual", include_runs_manifests=False)
    meta = json.loads((backup / "backup.json").read_text(encoding="utf-8"))
    assert meta["files"] == ["config.json", "configs/cursor.json"]
    assert not (backup / "runs").exists()


def test_restore_rejects_invalid_or_escaping_backup_without_writes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _seed_home(home)
    original = (home / "config.json").read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        restore_home_backup(tmp_path / "no-such-backup", home)

    bad = tmp_path / "bad-meta"
    bad.mkdir()
    (bad / "backup.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        restore_home_backup(bad, home)

    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "backup.json").write_text(
        json.dumps(
            {
                "created_at": "2026-12-04T02:39:00Z",
                "reason": "x",
                "home_dir": str(home),
                "files": ["../pwned.txt", "config.json"],
            }
        ),
        encoding="utf-8",
    )
    (evil / "config.json").write_text("mutated\n", encoding="utf-8")
    with pytest.raises(ValueError):
        restore_home_backup(evil, home)
    assert not (tmp_path / "pwned.txt").exists()
    assert (home / "config.json").read_text(encoding="utf-8") == original

    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    (incomplete / "backup.json").write_text(json.dumps({"files": ["config.json"]}), encoding="utf-8")
    with pytest.raises(ValueError):
        restore_home_backup(incomplete, home)
    assert (home / "config.json").read_text(encoding="utf-8") == original


def test_main_warns_once_before_dispatch() -> None:
    order: list[str] = []

    def _warn() -> bool:
        order.append("warn")
        return False

    def _cmd(_args: object) -> int:
        order.append("func")
        return 0

    with (
        patch("castrun.cli.maybe_warn_source_prod_home", side_effect=_warn),
        patch("castrun.cli._cmd_models", side_effect=_cmd),
    ):
        rc = cli_main(["models"])
    assert rc == 0
    assert order == ["warn", "func"]


def test_sanitize_child_python_env_strips_safepath_and_runtime_pythonpath(tmp_path: Path) -> None:
    rel_root = tmp_path / "runtime" / "releases" / "20261217-164121-781a3f0"
    (rel_root / "castrun").mkdir(parents=True)
    current = tmp_path / "runtime" / "current"
    current.symlink_to(rel_root)
    custom = tmp_path / "custom_lib"
    custom.mkdir()

    env = {
        "PATH": "/usr/bin",
        "PYTHONSAFEPATH": "1",
        "PYTHONPATH": os.pathsep.join([str(current), str(custom)]),
    }
    cleaned = sanitize_child_python_env(env, package_root=rel_root)
    assert "PYTHONSAFEPATH" not in cleaned
    assert cleaned["PYTHONPATH"] == str(custom)

    only_runtime = {
        "PYTHONSAFEPATH": "1",
        "PYTHONPATH": str(current),
    }
    cleaned_only = sanitize_child_python_env(only_runtime, package_root=rel_root)
    assert "PYTHONSAFEPATH" not in cleaned_only
    assert "PYTHONPATH" not in cleaned_only


def test_run_verify_cmd_strips_dispatcher_python_env(tmp_path: Path) -> None:
    import sys

    rel_root = tmp_path / "runtime" / "releases" / "20261217-000000-abc"
    (rel_root / "castrun").mkdir(parents=True)
    current = tmp_path / "runtime" / "current"
    current.symlink_to(rel_root)

    work = tmp_path / "repo"
    work.mkdir()
    (work / "local_probe_mod.py").write_text("VALUE = 'from_cwd'\n", encoding="utf-8")

    cmd = (
        f'"{sys.executable}" -c '
        '"import os, local_probe_mod; '
        'print(local_probe_mod.VALUE, os.environ.get(\'PYTHONSAFEPATH\'), os.environ.get(\'PYTHONPATH\'))"'
    )
    with patch.dict(
        os.environ,
        {"PYTHONSAFEPATH": "1", "PYTHONPATH": str(current)},
        clear=False,
    ):
        rc, out = DispatcherEngine._run_verify_cmd(cmd, work, {})
    assert rc == 0, out
    assert out.strip() == "from_cwd None None"

    with patch.dict(
        os.environ,
        {"PYTHONSAFEPATH": "1", "PYTHONPATH": str(current)},
        clear=False,
    ):
        rc_explicit, out_explicit = DispatcherEngine._run_verify_cmd(
            cmd,
            work,
            {"PYTHONPATH": str(work)},
        )
    assert rc_explicit == 0, out_explicit
    assert f"from_cwd None {work}" == out_explicit.strip()


def test_build_worker_env_strips_dispatcher_python_env_and_preserves_extra_env(tmp_path: Path) -> None:
    rel_root = tmp_path / "runtime" / "releases" / "20261217-000000-xyz"
    (rel_root / "castrun").mkdir(parents=True)
    current = tmp_path / "runtime" / "current"
    current.symlink_to(rel_root)

    ctx = RunContext(
        task_id="t-env",
        prompt="check",
        primary_dir=str(tmp_path),
        extra_env={"CUSTOM_FLAG": "1"},
    )
    env = build_worker_env(
        AntigravityRunner(),
        ctx,
        base_env={
            "PATH": "/usr/bin",
            "PYTHONSAFEPATH": "1",
            "PYTHONPATH": str(current),
        },
    )
    assert "PYTHONSAFEPATH" not in env
    assert "PYTHONPATH" not in env
    assert env["CUSTOM_FLAG"] == "1"


def test_augment_toolchain_path_and_verify_cmd_discovers_sdk_go(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake_home"
    sdk_go_bin = fake_home / "sdk" / "go" / "bin"
    local_bin = fake_home / ".local" / "bin"
    sdk_go_bin.mkdir(parents=True)
    local_bin.mkdir(parents=True)

    probe_tool = sdk_go_bin / "fake-go-probe"
    probe_tool.write_text("#!/bin/sh\necho sdk-go-ok\n", encoding="utf-8")
    probe_tool.chmod(0o755)

    augmented = augment_toolchain_path("/usr/bin:/bin", home=fake_home)
    parts = augmented.split(os.pathsep)
    assert parts[:2] == ["/usr/bin", "/bin"]
    assert str(local_bin) in parts
    assert str(sdk_go_bin) in parts

    with patch.dict(
        os.environ,
        {"HOME": str(fake_home), "PATH": "/usr/bin:/bin"},
        clear=False,
    ):
        rc, out = DispatcherEngine._run_verify_cmd("fake-go-probe", tmp_path, {})
    assert rc == 0, out
    assert out.strip() == "sdk-go-ok"


def test_truncate_verify_output_keeps_head_and_tail() -> None:
    from castrun.engine import MAX_VERIFY_OUTPUT_CHARS, _truncate_verify_output

    short = "all good"
    assert _truncate_verify_output(short) == short

    head_marker = "HEAD_START_MARKER\n"
    middle = "ok line\n" * 1500
    tail_marker = "\nFAILED tests/test_demo.py::test_tail_assertion\n1 failed in 1.23s"
    long_text = head_marker + middle + tail_marker
    assert len(long_text) > MAX_VERIFY_OUTPUT_CHARS

    truncated = _truncate_verify_output(long_text)
    assert len(truncated) <= MAX_VERIFY_OUTPUT_CHARS
    assert "HEAD_START_MARKER" in truncated
    assert "truncated" in truncated
    assert "FAILED tests/test_demo.py::test_tail_assertion" in truncated
    assert truncated.endswith("1 failed in 1.23s")

    # Small limit edge case still preserves the tail without crashing
    tiny = _truncate_verify_output("abcdef0123456789", limit=10, head_chars=5)
    assert len(tiny) <= 10
    assert tiny.endswith("6789")


def test_run_verify_cmd_preserves_tail_error_when_output_exceeds_limit(tmp_path: Path) -> None:
    import sys

    from castrun.engine import MAX_VERIFY_OUTPUT_CHARS

    cmd = (
        f'"{sys.executable}" -c '
        '"import sys; print(\'BUILD_HEADER_OK\'); '
        'print(\'pass-line-\' + \'x\' * 10000); '
        'print(\'TAIL_FAILURE_SUMMARY: AssertionError\', file=sys.stderr); '
        'sys.exit(1)"'
    )
    rc, out = DispatcherEngine._run_verify_cmd(cmd, tmp_path, {})
    assert rc == 1
    assert len(out) <= MAX_VERIFY_OUTPUT_CHARS
    assert "BUILD_HEADER_OK" in out
    assert "TAIL_FAILURE_SUMMARY: AssertionError" in out
