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


def test_probe_cow_support_windows_returns_unsupported_os(tmp_path: Path) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "sample.txt").write_text("hello", encoding="utf-8")

    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch("castrun.platform_utils.subprocess.run") as mock_run,
    ):
        res = platform_utils.probe_cow_support(src, dst)

    assert res == platform_utils.CowProbeResult(
        supported=False,
        backend="none",
        same_device=False,
        reason="unsupported_os",
    )
    mock_run.assert_not_called()


def test_probe_cow_support_cross_volume_returns_cross_volume(tmp_path: Path) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()

    def _fake_stat(path: Path | str, *args, **kwargs):
        p = Path(path)
        if p == src:
            return SimpleNamespace(st_dev=1001)
        if p == dst:
            return SimpleNamespace(st_dev=2002)
        return os.stat(path)

    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch("castrun.platform_utils.os.stat", side_effect=_fake_stat),
        patch("castrun.platform_utils.subprocess.run") as mock_run,
    ):
        res = platform_utils.probe_cow_support(src, dst)

    assert res == platform_utils.CowProbeResult(
        supported=False,
        backend="none",
        same_device=False,
        reason="cross_volume",
    )
    mock_run.assert_not_called()


def test_probe_cow_support_darwin_apfs_and_no_writes_to_src(tmp_path: Path) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "nested").mkdir(parents=True)
    dst.mkdir()
    probe_file = src / "nested" / "marker.txt"
    probe_file.write_text("immutable-src", encoding="utf-8")

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        # Simulate cp creating the probe target file
        Path(cmd[-1]).write_text("cloned", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "darwin"),
        patch("castrun.platform_utils.subprocess.run", side_effect=_fake_run),
    ):
        res = platform_utils.probe_cow_support(src, dst)

    assert res == platform_utils.CowProbeResult(
        supported=True,
        backend="apfs",
        same_device=True,
        reason=None,
    )
    assert len(captured_cmds) == 1
    assert captured_cmds[0][:3] == ["cp", "-c", str(probe_file)]
    assert Path(captured_cmds[0][3]).parent == dst
    # Source directory remained untouched and destination temporary probe was cleaned up
    assert sorted(p.relative_to(src).as_posix() for p in src.rglob("*")) == ["nested", "nested/marker.txt"]
    assert list(dst.iterdir()) == []


def test_probe_cow_support_linux_reflink_empty_src_and_failures(tmp_path: Path) -> None:
    src = tmp_path / "empty_src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()

    captured_cmds: list[list[str]] = []

    def _fake_ok(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        assert Path(cmd[2]).parent == dst
        assert Path(cmd[3]).parent == dst
        Path(cmd[3]).write_bytes(b"ok")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "linux"),
        patch("castrun.platform_utils.subprocess.run", side_effect=_fake_ok),
    ):
        res_ok = platform_utils.probe_cow_support(src, dst)

    assert res_ok == platform_utils.CowProbeResult(
        supported=True,
        backend="reflink",
        same_device=True,
        reason=None,
    )
    assert captured_cmds[0][:2] == ["cp", "--reflink=always"]
    assert list(src.iterdir()) == []
    assert list(dst.iterdir()) == []

    # Failure returns cow_failed and cleans up temporary files
    fail_res = subprocess.CompletedProcess(["cp"], 1, "", "Operation not supported")
    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "linux"),
        patch("castrun.platform_utils.subprocess.run", return_value=fail_res),
    ):
        res_fail = platform_utils.probe_cow_support(src, dst)

    assert res_fail == platform_utils.CowProbeResult(
        supported=False,
        backend="none",
        same_device=True,
        reason="cow_failed",
    )
    assert list(src.iterdir()) == []
    assert list(dst.iterdir()) == []

    # Other POSIX OS returns unsupported_os
    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "freebsd14"),
        patch("castrun.platform_utils.subprocess.run") as mock_run,
    ):
        res_other = platform_utils.probe_cow_support(src, dst)

    assert not res_other.supported
    assert res_other.backend == "none"
    assert res_other.reason == "unsupported_os"
    mock_run.assert_not_called()


def test_cow_clone_dir_commands_and_cleanup_on_failure(tmp_path: Path) -> None:
    src = tmp_path / "src_nm"
    src.mkdir()
    (src / "pkg.json").write_text('{"name":"demo"}', encoding="utf-8")

    # macOS command
    dst_mac = tmp_path / "dst_mac"
    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "darwin"),
        patch(
            "castrun.platform_utils.subprocess.run",
            return_value=subprocess.CompletedProcess(["cp"], 0, "", ""),
        ) as mock_run,
    ):
        ok, _msg = platform_utils.cow_clone_dir(src, dst_mac)
    assert ok
    assert mock_run.call_args[0][0] == ["cp", "-cR", str(src), str(dst_mac)]

    # Linux command
    dst_linux = tmp_path / "dst_linux"
    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "linux"),
        patch(
            "castrun.platform_utils.subprocess.run",
            return_value=subprocess.CompletedProcess(["cp"], 0, "", ""),
        ) as mock_run,
    ):
        ok, _msg = platform_utils.cow_clone_dir(src, dst_linux)
    assert ok
    assert mock_run.call_args[0][0] == ["cp", "--reflink=always", "-a", str(src), str(dst_linux)]

    # Windows unsupported
    dst_win = tmp_path / "dst_win"
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch("castrun.platform_utils.subprocess.run") as mock_run,
    ):
        ok, reason = platform_utils.cow_clone_dir(src, dst_win)
    assert not ok
    assert reason == "unsupported_os"
    mock_run.assert_not_called()

    # Existing destination is rejected
    existing_dst = tmp_path / "existing_dst"
    existing_dst.mkdir()
    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "darwin"),
        patch("castrun.platform_utils.subprocess.run") as mock_run,
    ):
        ok, err = platform_utils.cow_clone_dir(src, existing_dst)
    assert not ok
    assert "exists" in err.lower()
    mock_run.assert_not_called()

    # Partial destination is cleaned up on non-zero exit
    partial_dst = tmp_path / "partial_dst"

    def _fail_with_partial(cmd, **kwargs):
        partial_dst.mkdir(parents=True, exist_ok=True)
        (partial_dst / "half.txt").write_text("partial", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 1, "", "clonefile failed: ENOTSUP")

    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "darwin"),
        patch("castrun.platform_utils.subprocess.run", side_effect=_fail_with_partial),
    ):
        ok, err = platform_utils.cow_clone_dir(src, partial_dst)
    assert not ok
    assert "ENOTSUP" in err
    assert not os.path.lexists(partial_dst)


@pytest.mark.skipif(sys.platform != "darwin", reason="Real APFS CoW test runs on macOS")
def test_cow_real_apfs_clone_isolation_on_macos(tmp_path: Path) -> None:
    src_repo = tmp_path / "repo"
    dst_wt = tmp_path / "wt"
    src_nm = src_repo / "node_modules" / "demo-pkg"
    src_nm.mkdir(parents=True)
    dst_wt.mkdir()
    (src_nm / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")

    probe = platform_utils.probe_cow_support(src_repo, dst_wt)
    if not probe.supported:
        pytest.skip(f"Filesystem at tmp_path does not support APFS CoW: {probe.reason}")

    assert probe.backend == "apfs"
    dst_nm = dst_wt / "node_modules"
    ok, err = platform_utils.cow_clone_dir(src_repo / "node_modules", dst_nm)
    assert ok, err
    assert (dst_nm / "demo-pkg" / "index.js").read_text(encoding="utf-8") == "module.exports = 1;\n"
    # Mutating clone must not mutate original
    (dst_nm / "demo-pkg" / "index.js").write_text("module.exports = 2;\n", encoding="utf-8")
    assert (src_nm / "index.js").read_text(encoding="utf-8") == "module.exports = 1;\n"


def test_posix_zombie_pid_detection_linux_and_macos() -> None:
    assert platform_utils._parse_proc_stat_state("1234 (node) Z 1 1 1") == "Z"
    assert platform_utils._parse_proc_stat_state("1234 (node (worker 1)) X 1 1 1") == "X"
    assert platform_utils._parse_proc_stat_state("1234 (python3) S 1 1 1") == "S"
    assert platform_utils._parse_proc_stat_state("malformed") == ""

    # Simulated Linux /proc/<pid>/stat
    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "linux"),
        patch.object(Path, "read_text", return_value="9999 (node (overlay)) Z 1 9999 9999"),
    ):
        assert platform_utils._is_posix_zombie_pid(9999) is True

    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "linux"),
        patch.object(Path, "read_text", return_value="9999 (node) S 1 9999 9999"),
    ):
        assert platform_utils._is_posix_zombie_pid(9999) is False

    # Simulated macOS `ps -o stat= -p <pid>`
    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "darwin"),
        patch(
            "castrun.platform_utils.subprocess.run",
            return_value=subprocess.CompletedProcess(["ps"], 0, "Z+\n", ""),
        ),
    ):
        assert platform_utils._is_posix_zombie_pid(9999) is True

    with (
        patch.object(platform_utils, "is_windows", return_value=False),
        patch.object(sys, "platform", "darwin"),
        patch(
            "castrun.platform_utils.subprocess.run",
            return_value=subprocess.CompletedProcess(["ps"], 0, "Ss\n", ""),
        ),
    ):
        assert platform_utils._is_posix_zombie_pid(9999) is False

    # Current process and Windows are never reported as POSIX zombies
    assert platform_utils._is_posix_zombie_pid(os.getpid()) is False
    with patch.object(platform_utils, "is_windows", return_value=True):
        assert platform_utils._is_posix_zombie_pid(9999) is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX zombie process semantics only")
def test_pid_alive_rejects_real_posix_zombie() -> None:
    import time as _time

    proc = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Wait until the exited unreaped child transitions into zombie state
        deadline = _time.monotonic() + 5.0
        while _time.monotonic() < deadline:
            if platform_utils._is_posix_zombie_pid(proc.pid):
                break
            _time.sleep(0.02)
        assert platform_utils._is_posix_zombie_pid(proc.pid), "Expected unreaped exited child to be zombie"
        # os.kill(pid, 0) still succeeds on a POSIX zombie, but pid_alive() must return False
        os.kill(proc.pid, 0)
        assert platform_utils.pid_alive(proc.pid) is False
    finally:
        proc.wait(timeout=5)


def test_spawn_detached_process_windows_and_validation() -> None:
    pid, err = platform_utils.spawn_detached_process([])
    assert pid is None
    assert err

    fake_proc = SimpleNamespace(pid=43210)
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch("castrun.platform_utils.subprocess.Popen", return_value=fake_proc) as mock_popen,
    ):
        pid, err = platform_utils.spawn_detached_process(["node", "daemon.mjs"])
    assert pid == 43210
    assert err is None
    mock_popen.assert_called_once()
    assert "creationflags" in mock_popen.call_args.kwargs


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX detached reparenting test only")
def test_spawn_detached_process_avoids_zombie_under_long_lived_parent() -> None:
    import time as _time

    pid, err = platform_utils.spawn_detached_process(
        [sys.executable, "-c", "import time; time.sleep(0.05)"]
    )
    assert err is None
    assert isinstance(pid, int) and pid > 0

    # Must not be a direct child of the current process (trampoline was reaped & grandchild reparented)
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)

    # Once the short-lived grandchild exits, it must be reaped cleanly without turning into a zombie
    deadline = _time.monotonic() + 5.0
    while _time.monotonic() < deadline and platform_utils.pid_alive(pid):
        _time.sleep(0.03)
    assert platform_utils.pid_alive(pid) is False
    assert platform_utils._is_posix_zombie_pid(pid) is False

