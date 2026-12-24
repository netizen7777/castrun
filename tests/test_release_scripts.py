"""Hermetic tests for local release, dev-home, and UI preview scripts.

These tests must never touch the real home directory. ``--bootstrap`` is only
invoked after ``HOME`` and every dispatcher path override live under ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Unix bash maintenance script test",
)

REPO = Path(__file__).resolve().parents[1]
REAL_HOME = Path.home()
PATH_ENV_KEYS = (
    "CASTRUN_HOME",
    "CASTRUN_BIN_DIR",
    "CASTRUN_AGY_PLUGIN_DIR",
    "CASTRUN_DEV_HOME",
    "CASTRUN_PROD_HOME",
    "CASTRUN_KEEP_RELEASES",
    "CASTRUN_RUNTIME",
    "CASTRUN_REPO",
)


def _sandbox_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    user_home = tmp_path / "userhome"
    user_home.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    for key in PATH_ENV_KEYS:
        env.pop(key, None)
    env["HOME"] = str(user_home)
    env.update(overrides)
    for key, value in overrides.items():
        if key in PATH_ENV_KEYS and key != "CASTRUN_KEEP_RELEASES":
            resolved = Path(value).resolve()
            assert resolved.is_relative_to(tmp_path.resolve()), key
    assert Path(env["HOME"]).resolve().is_relative_to(tmp_path.resolve())
    assert Path(env["HOME"]).resolve() != REAL_HOME.resolve()
    return env


def _run(
    tmp_path: Path,
    script: str,
    *args: str,
    env: dict[str, str],
    check: bool = True,
    timeout: float = 120,
) -> subprocess.CompletedProcess[str]:
    if "--bootstrap" in args:
        for key in (
            "CASTRUN_HOME",
            "CASTRUN_BIN_DIR",
            "CASTRUN_DEV_HOME",
        ):
            assert key in env
            assert Path(env[key]).resolve().is_relative_to(tmp_path.resolve())
        assert REAL_HOME.resolve() != Path(env["HOME"]).resolve()
    result = subprocess.run(
        ["bash", str(REPO / script), *args],
        cwd=REPO,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"{script} {' '.join(args)} failed ({result.returncode})\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def _release(tmp_path: Path, env: dict[str, str], *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(
        tmp_path,
        "scripts/release-runtime.sh",
        "--skip-tests",
        "--skip-ui",
        *extra,
        env=env,
    )


def _release_id_has_sha(release_id: str, short_sha: str) -> bool:
    parts = release_id.split("-")
    if len(parts) == 3:
        return parts[2] == short_sha
    if len(parts) == 4 and parts[3].isdigit():
        return parts[2] == short_sha
    return False


def _current_id(home: Path) -> str:
    link = home / "runtime" / "current"
    assert link.is_symlink()
    return link.resolve().name


def _release_dirs(home: Path) -> list[Path]:
    root = home / "runtime" / "releases"
    return sorted(path for path in root.iterdir() if path.is_dir())


def _snapshot_files(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_release_scripts_are_executable() -> None:
    for name in ("release-runtime.sh", "dev-home.sh", "dev-ui-preview.sh"):
        path = REPO / "scripts" / name
        assert path.is_file()
        assert path.stat().st_mode & stat.S_IXUSR


def test_readme_documents_local_release_workflow() -> None:
    text = (REPO / "README.md").read_text(encoding="utf-8")
    for token in (
        "scripts/release-runtime.sh",
        "scripts/dev-home.sh",
        "scripts/dev-ui-preview.sh",
        "--bootstrap",
        "--rollback",
        "--list",
        "runtime/current",
        "castrun-dev",
    ):
        assert token in text


def test_consecutive_releases_write_manifest_backup_and_current(tmp_path: Path) -> None:
    home = tmp_path / "prod"
    (home / "configs").mkdir(parents=True)
    config = '{"version": 1}\n'
    cursor = '{"worker": "cursor"}\n'
    (home / "config.json").write_text(config, encoding="utf-8")
    (home / "configs" / "cursor.json").write_text(cursor, encoding="utf-8")
    env = _sandbox_env(tmp_path, CASTRUN_HOME=str(home))
    short_sha = subprocess.check_output(
        ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
        text=True,
    ).strip()
    full_sha = subprocess.check_output(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"],
        text=True,
    ).strip()

    _release(tmp_path, env)
    first = _current_id(home)
    _release(tmp_path, env)
    second = _current_id(home)

    releases = _release_dirs(home)
    assert first != second
    assert {path.name for path in releases} == {first, second}
    assert _release_id_has_sha(first, short_sha)
    assert _release_id_has_sha(second, short_sha)
    current = (home / "runtime" / "current").resolve()
    assert current.name == second
    assert (current / "castrun" / "__init__.py").is_file()
    assert (current / "pyproject.toml").is_file()
    meta = json.loads((current / "release.json").read_text(encoding="utf-8"))
    assert meta["release_id"] == second
    assert meta["git_sha"] == full_sha
    assert isinstance(meta["dirty"], bool)
    assert meta["created_at"]
    assert Path(meta["source_repo"]).resolve() == REPO
    monitor = REPO / "castrun" / "ui" / "monitor.html"
    assert meta["monitor_html_bytes"] == monitor.stat().st_size

    backups = sorted(path for path in (home / "backups").iterdir() if path.is_dir())
    assert len(backups) >= 2
    backup_meta = json.loads((backups[-1] / "backup.json").read_text(encoding="utf-8"))
    assert backup_meta["reason"] == "release"
    assert "config.json" in backup_meta["files"]
    assert "configs/cursor.json" in backup_meta["files"]
    assert (home / "config.json").read_text(encoding="utf-8") == config
    assert (home / "configs" / "cursor.json").read_text(encoding="utf-8") == cursor


def test_release_snapshot_includes_agents_json_and_scenes_and_runs_cli(tmp_path: Path) -> None:
    home = tmp_path / "prod"
    home.mkdir()
    env = _sandbox_env(tmp_path, CASTRUN_HOME=str(home))

    _release(tmp_path, env)

    current = (home / "runtime" / "current").resolve()
    pkg_dir = current / "castrun"
    agents_file = pkg_dir / "agents.json"
    assert agents_file.is_file()
    assert agents_file.read_bytes() == (REPO / "castrun" / "agents.json").read_bytes()

    scene_names = ("plan", "check", "review", "ask", "scout")
    for scene in scene_names:
        scene_file = pkg_dir / "scenes" / f"{scene}.md"
        assert scene_file.is_file(), f"missing scene snapshot: {scene_file}"
        assert scene_file.read_bytes() == (REPO / "castrun" / "scenes" / f"{scene}.md").read_bytes()

    cli_env = dict(env)
    for var in (
        "CASTRUN_SUBAGENT",
        "CASTRUN_WORKER",
        "CASTRUN_DEPTH",
        "CASTRUN_WORKER_TASK_ID",
    ):
        cli_env.pop(var, None)
    cli_env["PYTHONPATH"] = str(current)

    discover_proc = subprocess.run(
        [sys.executable, "-m", "castrun.cli", "discover", "--json"],
        cwd=tmp_path,
        env=cli_env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert discover_proc.returncode == 0, f"stderr:\n{discover_proc.stderr}"
    discovered = json.loads(discover_proc.stdout)
    assert isinstance(discovered, list)

    cast_show_proc = subprocess.run(
        [sys.executable, "-m", "castrun.cli", "cast", "show"],
        cwd=tmp_path,
        env=cli_env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert cast_show_proc.returncode == 0, f"stderr:\n{cast_show_proc.stderr}"
    assert "Cast 协同配置" in cast_show_proc.stdout
    for scene in scene_names:
        assert f"`{scene}`" in cast_show_proc.stdout


def test_retention_keeps_latest_five_and_active_current(tmp_path: Path) -> None:
    home = tmp_path / "prod"
    home.mkdir()
    env = _sandbox_env(tmp_path, CASTRUN_HOME=str(home))
    ids: list[str] = []
    for _ in range(7):
        _release(tmp_path, env)
        ids.append(_current_id(home))

    assert len(set(ids)) == 7
    remaining = {path.name for path in _release_dirs(home)}
    assert remaining == set(ids[-5:])
    assert _current_id(home) == ids[-1]
    assert ids[-1] in remaining


def test_same_second_retention_keeps_monotonic_ids_after_prune(tmp_path: Path) -> None:
    home = tmp_path / "prod"
    home.mkdir()
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_date = fake_bin / "date"
    fake_date.write_text("#!/usr/bin/env bash\necho 20261221-151954\n", encoding="utf-8")
    fake_date.chmod(0o755)
    env = _sandbox_env(
        tmp_path,
        CASTRUN_HOME=str(home),
        CASTRUN_KEEP_RELEASES="2",
        PATH=f"{fake_bin}:{os.environ.get('PATH', '')}",
    )
    ids: list[str] = []
    for _ in range(4):
        _release(tmp_path, env)
        ids.append(_current_id(home))

    assert len(set(ids)) == 4
    assert ids[1].endswith("-2")
    assert ids[2].endswith("-3")
    assert ids[3].endswith("-4")
    remaining = {path.name for path in _release_dirs(home)}
    assert remaining == set(ids[-2:])
    assert _current_id(home) == ids[-1]


def test_rollback_previous_and_explicit_id(tmp_path: Path) -> None:
    home = tmp_path / "prod"
    home.mkdir()
    env = _sandbox_env(tmp_path, CASTRUN_HOME=str(home))
    ids: list[str] = []
    for _ in range(3):
        _release(tmp_path, env)
        ids.append(_current_id(home))

    listed = _run(tmp_path, "scripts/release-runtime.sh", "--list", env=env)
    assert f"* {ids[-1]}" in listed.stdout
    assert ids[0] in listed.stdout

    previous = _run(tmp_path, "scripts/release-runtime.sh", "--rollback", env=env)
    assert f"{ids[-1]} -> {ids[-2]}" in previous.stdout
    assert _current_id(home) == ids[-2]

    explicit = _run(tmp_path, "scripts/release-runtime.sh", "--rollback", ids[0], env=env)
    assert f"{ids[-2]} -> {ids[0]}" in explicit.stdout
    assert _current_id(home) == ids[0]

    missing = _run(
        tmp_path,
        "scripts/release-runtime.sh",
        "--rollback",
        "missing-release",
        env=env,
        check=False,
    )
    assert missing.returncode != 0
    assert _current_id(home) == ids[0]

    no_previous = _run(tmp_path, "scripts/release-runtime.sh", "--rollback", env=env, check=False)
    assert no_previous.returncode != 0
    assert _current_id(home) == ids[0]


def test_bootstrap_writes_sandboxed_entrypoints(tmp_path: Path) -> None:
    home = tmp_path / "prod"
    dev_home = tmp_path / "dev"
    bin_dir = tmp_path / "bin"
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    env = _sandbox_env(
        tmp_path,
        CASTRUN_HOME=str(home),
        CASTRUN_BIN_DIR=str(bin_dir),
        CASTRUN_AGY_PLUGIN_DIR=str(plugin_dir),
        CASTRUN_DEV_HOME=str(dev_home),
    )

    _run(
        tmp_path,
        "scripts/release-runtime.sh",
        "--bootstrap",
        "--skip-tests",
        "--skip-ui",
        env=env,
        timeout=180,
    )

    dispatch = bin_dir / "castrun"
    dev_dispatch = bin_dir / "castrun-dev"
    mcp = plugin_dir / "bin" / "mcp-server"
    for path in (dispatch, dev_dispatch, mcp):
        assert path.is_file()
        assert path.stat().st_mode & stat.S_IXUSR

    dispatch_text = dispatch.read_text(encoding="utf-8")
    dev_text = dev_dispatch.read_text(encoding="utf-8")
    mcp_text = mcp.read_text(encoding="utf-8")
    assert str(home / "runtime" / "current") in dispatch_text
    assert str(home / "runtime" / ".venv" / "bin" / "python") in dispatch_text
    assert "-m castrun.cli" in dispatch_text
    assert str(REPO) in dev_text
    assert str(REPO / ".venv" / "bin" / "python") in dev_text
    assert str(dev_home) in dev_text
    assert 'CASTRUN_HOME="${CASTRUN_HOME:-$CASTRUN_DEV_HOME}"' in dev_text
    assert str(home / "runtime" / "current") in mcp_text
    assert str(home / "runtime" / ".venv" / "bin" / "python") in mcp_text
    assert "-m castrun.mcp_server" in mcp_text
    assert "--origin codebuddy" not in mcp_text
    assert (home / "runtime" / ".venv" / "bin" / "python").is_file()
    assert (home / "runtime" / "current").is_symlink()
    assert (home / "runtime" / "current" / "castrun").is_dir()
    assert str(REAL_HOME / ".castrun") not in dispatch_text
    assert str(REAL_HOME / ".local" / "bin") not in dispatch_text
    assert str(REAL_HOME / ".gemini") not in mcp_text


def test_dev_home_sync_status_and_reset(tmp_path: Path) -> None:
    prod = tmp_path / "prod"
    dev = tmp_path / "dev"
    (prod / "configs").mkdir(parents=True)
    (prod / "config.json").write_text('{"keep": true}\n', encoding="utf-8")
    (prod / "configs" / "cursor.json").write_text('{"ok": 1}\n', encoding="utf-8")
    (prod / "configs" / "notes.txt").write_text("skip\n", encoding="utf-8")
    older = prod / "runs" / "cursor" / "older-run"
    newer = prod / "runs" / "cursor" / "newer-run"
    older.mkdir(parents=True)
    newer.mkdir(parents=True)
    (older / "manifest.json").write_text('{"run_id": "older"}\n', encoding="utf-8")
    (newer / "manifest.json").write_text('{"run_id": "newer"}\n', encoding="utf-8")
    (newer / "tasks" / "a").mkdir(parents=True)
    (newer / "tasks" / "a" / "summary.json").write_text("{}\n", encoding="utf-8")
    os.utime(older / "manifest.json", (1_700_000_000, 1_700_000_000))
    os.utime(newer / "manifest.json", (1_800_000_000, 1_800_000_000))
    before = _snapshot_files(prod)
    env = _sandbox_env(
        tmp_path,
        CASTRUN_PROD_HOME=str(prod),
        CASTRUN_DEV_HOME=str(dev),
    )

    _run(tmp_path, "scripts/dev-home.sh", "sync", env=env)
    assert (dev / "config.json").read_text(encoding="utf-8") == (prod / "config.json").read_text(encoding="utf-8")
    assert (dev / "configs" / "cursor.json").is_file()
    assert not (dev / "configs" / "notes.txt").exists()
    assert not (dev / "runs").exists()

    _run(tmp_path, "scripts/dev-home.sh", "sync", "--with-sample-runs", "1", env=env)
    assert (dev / "runs" / "cursor" / "newer-run" / "manifest.json").is_file()
    assert (dev / "runs" / "cursor" / "newer-run" / "tasks" / "a" / "summary.json").is_file()
    assert not (dev / "runs" / "cursor" / "older-run").exists()
    assert _snapshot_files(prod) == before

    status = _run(tmp_path, "scripts/dev-home.sh", "status", env=env)
    assert str(prod) in status.stdout
    assert str(dev) in status.stdout
    assert "config=yes" in status.stdout

    (dev / "config.json").write_text("mutated\n", encoding="utf-8")
    refused = _run(tmp_path, "scripts/dev-home.sh", "reset", env=env, check=False)
    assert refused.returncode != 0
    assert (dev / "config.json").read_text(encoding="utf-8") == "mutated\n"

    _run(tmp_path, "scripts/dev-home.sh", "reset", "--yes", env=env)
    assert not (dev / "config.json").exists()
    assert not (dev / "runs").exists()
    assert _snapshot_files(prod) == before


def test_dev_ui_preview_check_only_does_not_serve(tmp_path: Path) -> None:
    env = _sandbox_env(tmp_path, CASTRUN_DEV_HOME=str(tmp_path / "dev"))
    env["PORT"] = "18771"
    result = _run(
        tmp_path,
        "scripts/dev-ui-preview.sh",
        "--no-build",
        "--check-only",
        env=env,
        timeout=20,
    )
    assert "127.0.0.1" in result.stdout
    assert "18771" in result.stdout
    assert "monitor.html" in result.stdout
    assert "file://" in result.stdout
    assert str(tmp_path / "dev") in result.stdout


def test_codebuddy_mcp_server_prefers_runtime_then_sibling_venv(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime-root"
    (runtime / "castrun").mkdir(parents=True)
    sibling_python = tmp_path / ".venv" / "bin" / "python"
    root_python = runtime / ".venv" / "bin" / "python"
    marker = tmp_path / "python-marker.txt"
    sibling_python.parent.mkdir(parents=True)
    root_python.parent.mkdir(parents=True)
    sibling_python.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {marker}\n"
        "printf 'PYTHONPATH=%s\\n' \"$PYTHONPATH\" >> "
        f"{marker}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    root_python.write_text("#!/bin/sh\necho wrong > /tmp/castrun-mcp-wrong\nexit 9\n", encoding="utf-8")
    sibling_python.chmod(0o755)
    root_python.chmod(0o755)
    env = _sandbox_env(tmp_path, CASTRUN_RUNTIME=str(runtime))

    result = _run(tmp_path, "codebuddy-plugin/bin/mcp-server", env=env, timeout=10)

    assert result.returncode == 0
    text = marker.read_text(encoding="utf-8")
    assert "-m" in text
    assert "castrun.mcp_server" in text
    assert "--origin" in text
    assert "codebuddy" in text
    assert text.splitlines()[0] != "wrong"
    assert str(runtime) in text.split("PYTHONPATH=", 1)[1]


def test_codebuddy_mcp_server_uses_home_runtime_current(tmp_path: Path) -> None:
    home = tmp_path / "prod"
    release_dir = home / "runtime" / "releases" / "20261204-000000-abc1234"
    (release_dir / "castrun").mkdir(parents=True)
    current = home / "runtime" / "current"
    current.symlink_to("releases/20261204-000000-abc1234")
    python_bin = home / "runtime" / ".venv" / "bin" / "python"
    marker = tmp_path / "home-python.txt"
    python_bin.parent.mkdir(parents=True)
    python_bin.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {marker}\n"
        "printf 'PYTHONPATH=%s\\n' \"$PYTHONPATH\" >> "
        f"{marker}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    python_bin.chmod(0o755)
    env = _sandbox_env(tmp_path, CASTRUN_HOME=str(home))

    _run(tmp_path, "codebuddy-plugin/bin/mcp-server", env=env, timeout=10)

    text = marker.read_text(encoding="utf-8")
    assert "castrun.mcp_server" in text
    assert str(current) in text.split("PYTHONPATH=", 1)[1]
