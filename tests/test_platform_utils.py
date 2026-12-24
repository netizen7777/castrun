"""Tests for cross-platform primitives and Windows/Unix adaptations."""

from __future__ import annotations

import asyncio
import ctypes
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from castrun import platform_utils
from castrun.registry import resolve_binary
from castrun.runtime_env import (
    augment_toolchain_path,
    is_installed_package_path,
    is_runtime_release_path,
    should_warn_source_prod_home,
)
from castrun.worktree import WorktreeManager


def test_subprocess_group_kwargs_unix_and_windows() -> None:
    with patch.object(platform_utils, "is_windows", return_value=False):
        assert platform_utils.subprocess_group_kwargs() == {"start_new_session": True}
        assert platform_utils.subprocess_group_kwargs(detached=True) == {"start_new_session": True}

    with patch.object(platform_utils, "is_windows", return_value=True):
        attached = platform_utils.subprocess_group_kwargs(detached=False)
        detached = platform_utils.subprocess_group_kwargs(detached=True)
        cng = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        dp = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        cnw = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        assert attached == {"creationflags": cng}
        assert detached == {"creationflags": cng | dp | cnw}


def test_pid_alive_unix_and_simulated_win32() -> None:
    assert not platform_utils.pid_alive(0)
    assert not platform_utils.pid_alive(-42)
    assert platform_utils.pid_alive(os.getpid())

    with patch.object(platform_utils, "is_windows", return_value=False):
        if os.name != "nt":
            assert platform_utils.pid_alive(os.getpid())
        assert platform_utils.pid_alive(12345, kill_fn=lambda _p, _s: None)
        assert platform_utils.pid_alive(
            12345,
            kill_fn=MagicMock(side_effect=PermissionError),
        )
        assert not platform_utils.pid_alive(
            12345,
            kill_fn=MagicMock(side_effect=ProcessLookupError),
        )

    # Simulated Win32: STILL_ACTIVE (259) -> True, exited (0) -> False, ERROR_ACCESS_DENIED (5) -> True
    def _make_windll(*, handle: int, exit_code: int = 259, get_exit_ok: int = 1, last_error: int = 0):
        kernel32 = MagicMock()
        kernel32.OpenProcess.return_value = handle
        kernel32.GetLastError.return_value = last_error

        def _get_exit_code(_h, out_ptr):
            out_ptr._obj.value = exit_code
            return get_exit_ok

        kernel32.GetExitCodeProcess.side_effect = _get_exit_code
        return SimpleNamespace(kernel32=kernel32)

    with patch.object(platform_utils, "is_windows", return_value=True):
        fake_alive = _make_windll(handle=99, exit_code=259)
        with patch.object(ctypes, "windll", fake_alive, create=True):
            assert platform_utils.pid_alive(4321)
            fake_alive.kernel32.OpenProcess.assert_called_once_with(0x1000, False, 4321)
            fake_alive.kernel32.CloseHandle.assert_called_once_with(99)

        fake_dead = _make_windll(handle=100, exit_code=0)
        with patch.object(ctypes, "windll", fake_dead, create=True):
            assert not platform_utils.pid_alive(4322)
            fake_dead.kernel32.CloseHandle.assert_called_once_with(100)

        fake_denied = _make_windll(handle=0, last_error=5)
        with patch.object(ctypes, "windll", fake_denied, create=True):
            assert platform_utils.pid_alive(4323)
            fake_denied.kernel32.CloseHandle.assert_not_called()

        fake_missing = _make_windll(handle=0, last_error=87)
        with patch.object(ctypes, "windll", fake_missing, create=True):
            assert not platform_utils.pid_alive(4324)


def test_terminate_pid_tree_unix_and_simulated_win32() -> None:
    assert not platform_utils.terminate_pid_tree(0)

    with patch.object(platform_utils, "is_windows", return_value=False):
        with (
            patch("castrun.platform_utils.os.getpgid", return_value=555, create=True),
            patch("castrun.platform_utils.os.killpg", create=True) as mock_killpg,
            patch("castrun.platform_utils.os.kill") as mock_kill,
        ):
            assert platform_utils.terminate_pid_tree(555, force=False)
            mock_killpg.assert_called_once_with(555, signal.SIGTERM)
            mock_kill.assert_not_called()

        sigkill = getattr(signal, "SIGKILL", 9)
        with (
            patch.object(signal, "SIGKILL", sigkill, create=True),
            patch("castrun.platform_utils.os.getpgid", return_value=999, create=True),
            patch("castrun.platform_utils.os.killpg", create=True) as mock_killpg,
            patch("castrun.platform_utils.os.kill") as mock_kill,
        ):
            assert platform_utils.terminate_pid_tree(555, force=True)
            mock_kill.assert_called_once_with(555, sigkill)
            mock_killpg.assert_not_called()

    with patch.object(platform_utils, "is_windows", return_value=True):
        ok_res = subprocess.CompletedProcess(["taskkill"], 0, "", "")
        with patch("castrun.platform_utils.subprocess.run", return_value=ok_res) as mock_run:
            assert platform_utils.terminate_pid_tree(777, force=False)
            assert mock_run.call_args[0][0] == ["taskkill", "/T", "/PID", "777"]

        with patch("castrun.platform_utils.subprocess.run", return_value=ok_res) as mock_run:
            assert platform_utils.terminate_pid_tree(777, force=True)
            assert mock_run.call_args[0][0] == ["taskkill", "/T", "/F", "/PID", "777"]

        fail_res = subprocess.CompletedProcess(["taskkill"], 128, "", "not found")
        with (
            patch("castrun.platform_utils.subprocess.run", return_value=fail_res),
            patch("castrun.platform_utils.os.kill") as mock_kill,
        ):
            assert platform_utils.terminate_pid_tree(778, force=False)
            mock_kill.assert_called_once_with(778, signal.SIGTERM)


def test_terminate_popen_group_and_async_process_group_simulated_win32() -> None:
    proc = MagicMock()
    proc.pid = 8888
    proc.stdin = MagicMock()
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("cmd", 0.1), 0]

    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch.object(platform_utils, "terminate_pid_tree", return_value=True) as mock_tree,
    ):
        platform_utils.terminate_popen_group(proc, grace_seconds=0.1)

    proc.stdin.close.assert_called_once()
    assert mock_tree.call_args_list[0].args == (8888,)
    assert mock_tree.call_args_list[0].kwargs == {"force": False}
    assert mock_tree.call_args_list[1].args == (8888,)
    assert mock_tree.call_args_list[1].kwargs == {"force": True}
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()

    async def _run_async_cancel() -> None:
        fake_async = MagicMock()
        fake_async.pid = 9999
        fake_async.returncode = None

        async def _hang() -> int:
            await asyncio.sleep(10)
            return 0

        fake_async.wait = _hang
        with (
            patch.object(platform_utils, "is_windows", return_value=True),
            patch.object(platform_utils, "terminate_pid_tree", return_value=True) as mock_atree,
        ):
            task = asyncio.create_task(
                platform_utils.terminate_async_process_group(fake_async, grace_seconds=5.0)
            )
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert any(c.kwargs.get("force") is True for c in mock_atree.call_args_list)
            fake_async.kill.assert_called_once()

    asyncio.run(_run_async_cancel())


@pytest.mark.skipif(sys.platform == "win32", reason="Unix symlink semantics test")
def test_atomic_switch_and_remove_dir_link_preserve_targets_unix(tmp_path: Path) -> None:
    target_a = tmp_path / "release_a"
    target_b = tmp_path / "release_b"
    target_a.mkdir()
    target_b.mkdir()
    marker_a = target_a / "keep_a.txt"
    marker_b = target_b / "keep_b.txt"
    marker_a.write_text("alpha", encoding="utf-8")
    marker_b.write_text("beta", encoding="utf-8")

    link = tmp_path / "runtime" / "current"
    assert platform_utils.atomic_switch_dir_link(target_a, link) == "symlink"
    assert platform_utils.is_dir_link(link)
    assert (link / "keep_a.txt").read_text(encoding="utf-8") == "alpha"

    assert platform_utils.atomic_switch_dir_link(target_b, link) == "symlink"
    assert (link / "keep_b.txt").read_text(encoding="utf-8") == "beta"
    assert marker_a.read_text(encoding="utf-8") == "alpha"

    platform_utils.remove_dir_link(link)
    assert not os.path.lexists(link)
    assert marker_a.read_text(encoding="utf-8") == "alpha"
    assert marker_b.read_text(encoding="utf-8") == "beta"

    # Refuses to remove a real non-link directory
    with pytest.raises(OSError):
        platform_utils.remove_dir_link(target_b)
    assert marker_b.is_file()


def test_dir_link_primitives_simulated_win32(tmp_path: Path) -> None:
    target_a = tmp_path / "rel_a"
    target_b = tmp_path / "rel_b"
    target_a.mkdir()
    target_b.mkdir()
    (target_a / "a.txt").write_text("A", encoding="utf-8")
    (target_b / "b.txt").write_text("B", encoding="utf-8")

    # Junction detection via st_file_attributes reparse point bit
    fake_stat = SimpleNamespace(st_file_attributes=0x0400)
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch.object(Path, "is_symlink", return_value=False),
        patch("castrun.platform_utils.os.lstat", return_value=fake_stat),
    ):
        assert platform_utils.is_dir_link(target_a)

    # create_dir_link falls back to mklink /J when os.symlink raises OSError
    dst = tmp_path / "link_j"
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch("castrun.platform_utils.os.symlink", side_effect=OSError("privilege required")),
        patch(
            "castrun.platform_utils.subprocess.run",
            return_value=subprocess.CompletedProcess(["cmd"], 0, "Junction created", ""),
        ) as mock_mklink,
    ):
        assert platform_utils.create_dir_link(target_a, dst) == "junction"
        assert mock_mklink.call_args[0][0] == ["cmd", "/c", "mklink", "/J", str(dst), str(target_a)]

    # remove_dir_link uses os.rmdir for Windows junction without touching target
    junction_stub = tmp_path / "junction_stub"
    junction_stub.mkdir()
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch.object(platform_utils, "is_dir_link", return_value=True),
    ):
        platform_utils.remove_dir_link(junction_stub)
    assert not junction_stub.exists()
    assert (target_a / "a.txt").read_text(encoding="utf-8") == "A"

    # atomic_switch_dir_link on Windows: rename old -> create new -> remove old; rollback on failure
    current = tmp_path / "current"
    current.symlink_to(target_a, target_is_directory=True)
    with patch.object(platform_utils, "is_windows", return_value=True):
        with patch.object(platform_utils, "create_dir_link", side_effect=OSError("boom")):
            with pytest.raises(OSError, match="boom"):
                platform_utils.atomic_switch_dir_link(target_b, current)
        assert current.is_symlink()
        assert current.resolve() == target_a.resolve()

        def _fake_create(src: Path | str, dst_p: Path | str) -> str:
            os.symlink(src, dst_p, target_is_directory=True)
            return "symlink"

        with patch.object(platform_utils, "create_dir_link", side_effect=_fake_create):
            assert platform_utils.atomic_switch_dir_link(target_b, current) == "symlink"
        assert current.resolve() == target_b.resolve()
        assert not (tmp_path / f".current.old.{os.getpid()}").exists()
        assert (target_a / "a.txt").read_text(encoding="utf-8") == "A"
        assert (target_b / "b.txt").read_text(encoding="utf-8") == "B"


def test_venv_paths_unix_and_windows(tmp_path: Path) -> None:
    venv = tmp_path / ".venv"
    with patch.object(platform_utils, "is_windows", return_value=False):
        assert platform_utils.venv_bin_dir(venv) == venv / "bin"
        assert platform_utils.venv_python_path(venv) == venv / "bin" / "python"
    with patch.object(platform_utils, "is_windows", return_value=True):
        assert platform_utils.venv_bin_dir(venv) == venv / "Scripts"
        assert platform_utils.venv_python_path(venv) == venv / "Scripts" / "python.exe"


def test_runtime_env_installed_package_and_windows_paths(tmp_path: Path) -> None:
    site_pkg = Path("/opt/venv/Lib/site-packages/castrun")
    dist_pkg = Path("/usr/lib/python3/Dist-Packages/castrun")
    src_checkout = Path("/tmp/src-checkout/castrun")
    mixed_release = Path("/opt/Runtime/Releases/20261221/castrun")

    assert is_runtime_release_path(mixed_release)
    assert is_installed_package_path(site_pkg)
    assert is_installed_package_path(dist_pkg)
    assert not is_installed_package_path(src_checkout)

    assert not should_warn_source_prod_home(package_dir=site_pkg, env={})
    assert not should_warn_source_prod_home(package_dir=dist_pkg, env={})
    assert not should_warn_source_prod_home(package_dir=mixed_release, env={})
    assert should_warn_source_prod_home(package_dir=src_checkout, env={})

    local_appdata = tmp_path / "Local"
    roaming_appdata = tmp_path / "Roaming"
    user_home = tmp_path / "User"
    ad_bin = local_appdata / "castrun" / "bin"
    local_bin = user_home / ".local" / "bin"
    npm_bin = roaming_appdata / "npm"
    cargo_bin = user_home / ".cargo" / "bin"
    for d in (ad_bin, local_bin, npm_bin, cargo_bin):
        d.mkdir(parents=True)

    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch.dict(
            os.environ,
            {
                "LOCALAPPDATA": str(local_appdata),
                "APPDATA": str(roaming_appdata),
                "USERPROFILE": str(user_home),
            },
            clear=False,
        ),
    ):
        augmented = augment_toolchain_path(str(tmp_path / "existing"))
    entries = augmented.split(os.pathsep)
    assert str(ad_bin) in entries
    assert str(local_bin) in entries
    assert str(npm_bin) in entries
    assert str(cargo_bin) in entries


def test_worktree_bootstrap_windows_venv_scripts_and_node_modules(tmp_path: Path) -> None:
    src = tmp_path / "src_repo"
    dst = tmp_path / "dst_wt"
    src.mkdir()
    dst.mkdir()

    (src / "node_modules").mkdir()
    (dst / "package.json").write_text('{"name": "demo"}\n', encoding="utf-8")
    (dst / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    scripts_dir = src / ".venv" / "Scripts"
    scripts_dir.mkdir(parents=True)

    mgr = WorktreeManager(home_override=tmp_path / "home")
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch.object(platform_utils, "create_dir_link", return_value="junction") as mock_link,
        patch.dict(os.environ, {"PATH": "/base/bin"}, clear=False),
    ):
        extra_env_untrusted = mgr.bootstrap_worktree(src, dst)
        extra_env_trusted = mgr.bootstrap_worktree(src, dst, trust_repo_hooks=True)

    mock_link.assert_called_with(src / "node_modules", dst / "node_modules")
    assert extra_env_untrusted["VIRTUAL_ENV"] == str((src / ".venv").resolve())
    assert "PATH" not in extra_env_untrusted
    assert extra_env_trusted["VIRTUAL_ENV"] == str((src / ".venv").resolve())
    assert extra_env_trusted["PATH"] == f"{scripts_dir.resolve()}{os.pathsep}/base/bin"


def test_registry_resolve_binary_windows_pathext_and_common_dirs(tmp_path: Path) -> None:
    roaming = tmp_path / "Roaming"
    local = tmp_path / "Local"
    npm_dir = roaming / "npm"
    prog_dir = local / "Programs" / "mytool"
    npm_dir.mkdir(parents=True)
    prog_dir.mkdir(parents=True)

    # Create both extensionless bash shim and .cmd wrapper in npm dir; Windows must pick .cmd
    (npm_dir / "codex").write_text("#!/bin/sh\n", encoding="utf-8")
    codex_cmd = npm_dir / "codex.cmd"
    codex_cmd.write_text("@echo off\r\n", encoding="utf-8")

    prog_exe = prog_dir / "agy.exe"
    prog_exe.write_bytes(b"MZ")

    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch.dict(
            os.environ,
            {
                "APPDATA": str(roaming),
                "LOCALAPPDATA": str(local),
                "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            },
            clear=False,
        ),
    ):
        assert resolve_binary("codex", env_path="") == str(codex_cmd)
        assert resolve_binary("agy", env_path="") == str(prog_exe)
        assert resolve_binary("missing-win-tool", env_path="") is None


def test_terminate_popen_group_real_unix_subprocess() -> None:
    if platform_utils.is_windows():
        pytest.skip("Unix-only real process group test")
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **platform_utils.subprocess_group_kwargs(),
    )
    platform_utils.terminate_popen_group(proc, grace_seconds=1.0)
    assert proc.poll() is not None


def test_configure_stdio_utf8_reconfigures_cp1252_streams() -> None:
    import io

    out_buf = io.BytesIO()
    err_buf = io.BytesIO()
    fake_out = io.TextIOWrapper(out_buf, encoding="cp1252", newline="\n")
    fake_err = io.TextIOWrapper(err_buf, encoding="cp1252", newline="\n")

    with pytest.raises(UnicodeEncodeError):
        fake_out.write("已安装版本")
        fake_out.flush()

    # Reset cleanly after failed cp1252 write
    out_buf = io.BytesIO()
    fake_out = io.TextIOWrapper(out_buf, encoding="cp1252", newline="\n")
    with patch.object(sys, "stdout", fake_out), patch.object(sys, "stderr", fake_err):
        platform_utils.configure_stdio_utf8()
        fake_out.write("已安装版本: v0.1.1\n")
        fake_out.flush()
        fake_err.write("警告: 测试\n")
        fake_err.flush()

    assert out_buf.getvalue().decode("utf-8") == "已安装版本: v0.1.1\n"
    assert err_buf.getvalue().decode("utf-8") == "警告: 测试\n"
