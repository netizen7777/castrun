"""Pure stdlib cross-platform primitives for process groups, dir links, and venv paths."""

from __future__ import annotations

import asyncio
import ctypes
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_CREATE_NEW_PROCESS_GROUP = 0x00000200
_DETACHED_PROCESS = 0x00000008
_CREATE_NO_WINDOW = 0x08000000

_POSIX_DETACHED_PID_PREFIX = "CASTRUN_DETACHED_PID="
_POSIX_DETACHED_LAUNCHER = (
    "import json, subprocess, sys; "
    "cmd = json.loads(sys.argv[1]); "
    "proc = subprocess.Popen("
    "cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
    "stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True"
    "); "
    f"sys.stdout.write(f'{_POSIX_DETACHED_PID_PREFIX}{{proc.pid}}\\n')"
)


def is_windows() -> bool:
    """Return True when running on Windows."""
    return os.name == "nt" or sys.platform == "win32"


def subprocess_group_kwargs(*, detached: bool = False) -> dict[str, Any]:
    """Return platform-specific kwargs for spawning a subprocess in its own process group."""
    if is_windows():
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", _CREATE_NEW_PROCESS_GROUP)
        if detached:
            flags |= getattr(subprocess, "DETACHED_PROCESS", _DETACHED_PROCESS)
            flags |= getattr(subprocess, "CREATE_NO_WINDOW", _CREATE_NO_WINDOW)
        return {"creationflags": flags}
    return {"start_new_session": True}


def _parse_proc_stat_state(raw_stat: str) -> str:
    """Extract the single-character process state from Linux `/proc/<pid>/stat`."""
    rparen = raw_stat.rfind(")")
    if rparen < 0:
        return ""
    rest = raw_stat[rparen + 1 :].lstrip()
    return rest[:1].upper() if rest else ""


def _is_posix_zombie_pid(pid: int) -> bool:
    """Return True if *pid* is definitively a POSIX zombie/dead process (`Z` / `X`)."""
    if pid <= 0 or pid == os.getpid() or is_windows():
        return False

    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return _parse_proc_stat_state(raw) in ("Z", "X")

    try:
        res = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=1.5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if res.returncode != 0:
        return False
    state = (res.stdout or "").strip().upper()
    return state.startswith("Z")


def spawn_detached_process(
    cmd: Sequence[str],
    *,
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[int | None, str | None]:
    """Spawn a detached background process without leaving an unreaped zombie under long-lived parents.

    On POSIX, spawns a short-lived trampoline child (immediately reaped via `subprocess.run`)
    which starts the real process in its own session and exits so PID 1 / system subreaper
    adopts it. This avoids both unreaped zombies and unsafe direct `os.fork()` in multi-threaded
    Python processes. On Windows, spawns directly with detached creation flags.
    """
    argv = [str(part) for part in cmd]
    if not argv:
        return None, "command must not be empty"

    if is_windows():
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=str(cwd) if cwd is not None else None,
                env=dict(env) if env is not None else None,
                **subprocess_group_kwargs(detached=True),
            )
            return int(proc.pid), None
        except OSError as exc:
            return None, str(exc)

    try:
        res = subprocess.run(
            [sys.executable, "-c", _POSIX_DETACHED_LAUNCHER, json.dumps(argv)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(cwd) if cwd is not None else None,
            env=dict(env) if env is not None else None,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)

    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip() or (
            f"detached launcher exited with code {res.returncode}"
        )
        return None, detail

    for raw_line in reversed((res.stdout or "").splitlines()):
        line = raw_line.strip()
        if line.startswith(_POSIX_DETACHED_PID_PREFIX):
            raw_pid = line[len(_POSIX_DETACHED_PID_PREFIX) :].strip()
            try:
                pid = int(raw_pid)
            except ValueError:
                return None, f"detached launcher returned invalid PID: {raw_pid!r}"
            if pid <= 0:
                return None, f"detached launcher returned invalid PID: {pid}"
            return pid, None
    return None, "detached launcher did not report a child PID"


def pid_alive(
    pid: int,
    *,
    kill_fn: Callable[[int, int], None] | None = None,
) -> bool:
    """Return True if a process with the given PID is currently alive (excluding POSIX zombies)."""
    if pid <= 0:
        return False

    if is_windows():
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return int(kernel32.GetLastError()) == _ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return False
            return int(exit_code.value) == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    killer = os.kill if kill_fn is None else kill_fn
    try:
        killer(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if (kill_fn is None or kill_fn is os.kill) and _is_posix_zombie_pid(pid):
        return False
    return True


def terminate_pid_tree(pid: int, *, force: bool = False) -> bool:
    """Terminate a process (and its process group/tree when possible)."""
    if pid <= 0:
        return False

    if is_windows():
        cmd = ["taskkill", "/T"]
        if force:
            cmd.append("/F")
        cmd.extend(["/PID", str(pid)])
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=10,
            )
            if res.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False

    sig = getattr(signal, "SIGKILL", signal.SIGTERM) if force else signal.SIGTERM
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        return False
    except OSError:
        pgid = None

    try:
        if pgid == pid:
            os.killpg(pgid, sig)
        else:
            os.kill(pid, sig)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def terminate_popen_group(
    proc: subprocess.Popen[Any],
    *,
    grace_seconds: float = 3.0,
) -> None:
    """Cleanly terminate a synchronous Popen subprocess and its process group/tree."""
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except Exception:
            pass

    grace = max(0.0, float(grace_seconds))
    if is_windows():
        pid = proc.pid
        if proc.poll() is None:
            if pid:
                terminate_pid_tree(pid, force=False)
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                if pid:
                    terminate_pid_tree(pid, force=True)
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        return

    pgid = proc.pid
    if proc.poll() is None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass

    # Reap any remaining descendant processes in the process group if still alive.
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        return

    deadline = time.monotonic() + min(1.0, grace)
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError, OSError):
            return
        time.sleep(0.05)

    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


async def terminate_async_process_group(
    proc: asyncio.subprocess.Process,
    *,
    grace_seconds: float = 3.0,
) -> None:
    """Terminate an asyncio subprocess and its entire process group/tree."""
    pid = proc.pid
    if not pid:
        return

    grace = max(0.0, float(grace_seconds))
    if is_windows():
        deadline = time.monotonic() + grace
        try:
            await asyncio.to_thread(terminate_pid_tree, pid, force=False)
            if proc.returncode is None:
                try:
                    proc.terminate()
                except (ProcessLookupError, OSError):
                    pass
            if proc.returncode is None:
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    await asyncio.wait_for(proc.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            try:
                terminate_pid_tree(pid, force=True)
            except Exception:
                pass
            if proc.returncode is None:
                try:
                    proc.kill()
                except (ProcessLookupError, OSError):
                    pass
            raise

        if proc.returncode is None:
            await asyncio.to_thread(terminate_pid_tree, pid, force=True)
            if proc.returncode is None:
                try:
                    proc.kill()
                except (ProcessLookupError, OSError):
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except (asyncio.TimeoutError, OSError):
                    pass
        return

    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, OSError):
        pgid = pid

    def _pg_alive() -> bool:
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    def _signal_pg(sig: int) -> None:
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    _signal_pg(signal.SIGTERM)
    deadline = time.monotonic() + grace
    try:
        if proc.returncode is None:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                await asyncio.wait_for(proc.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                pass
        while _pg_alive() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
    except asyncio.CancelledError:
        _signal_pg(signal.SIGKILL)
        raise

    if proc.returncode is None or _pg_alive():
        _signal_pg(signal.SIGKILL)
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (asyncio.TimeoutError, OSError):
                pass


def is_dir_link(path: Path | str) -> bool:
    """Return True if *path* is a symlink or (on Windows) a directory junction/reparse point."""
    p = Path(path)
    try:
        if p.is_symlink():
            return True
    except OSError:
        return False

    if not is_windows():
        return False

    try:
        st = os.lstat(p)
    except OSError:
        return False
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", _FILE_ATTRIBUTE_REPARSE_POINT)
    file_attrs = getattr(st, "st_file_attributes", 0)
    return bool(file_attrs & reparse_flag)


_CMD_METACHARS = frozenset('&|<>^%!"\r\n\x00')


def _assert_safe_cmd_path(path_str: str, label: str) -> str:
    if any(ch in _CMD_METACHARS for ch in path_str):
        raise ValueError(f"Unsafe character in {label} for Windows cmd execution: {path_str!r}")
    return path_str


def create_dir_link(src: Path | str, dst: Path | str) -> str:
    """Create a directory link at *dst* pointing to *src*. Returns 'symlink' or 'junction'."""
    src_path = Path(src)
    dst_path = Path(dst)
    if not is_windows():
        os.symlink(src_path, dst_path)
        return "symlink"

    try:
        os.symlink(src_path, dst_path, target_is_directory=True)
        return "symlink"
    except OSError as sym_err:
        safe_dst = _assert_safe_cmd_path(str(dst_path), "dst")
        safe_src = _assert_safe_cmd_path(str(src_path), "src")
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", safe_dst, safe_src],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip()
            raise OSError(
                f"Failed to create directory link {dst_path} -> {src_path}: "
                f"symlink error={sym_err}; mklink /J failed ({res.returncode}): {detail}"
            ) from sym_err
        return "junction"


def remove_dir_link(dst: Path | str) -> None:
    """Remove only the directory link itself, never recursing into target contents."""
    dst_path = Path(dst)
    try:
        is_sym = dst_path.is_symlink()
    except OSError:
        is_sym = False

    if is_sym:
        if is_windows():
            try:
                dst_path.unlink()
                return
            except OSError:
                os.rmdir(dst_path)
                return
        dst_path.unlink()
        return

    if is_windows() and is_dir_link(dst_path):
        os.rmdir(dst_path)
        return

    if not os.path.lexists(dst_path):
        return
    raise OSError(f"Refusing to remove non-link path: {dst_path}")


def atomic_switch_dir_link(target: Path | str, link_path: Path | str) -> str:
    """Atomically (or safely with rollback on Windows) switch *link_path* to point to *target*."""
    target_path = Path(target)
    dst_path = Path(link_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)

    if not is_windows():
        tmp_link = dst_path.parent / f".{dst_path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}"
        if os.path.lexists(tmp_link):
            tmp_link.unlink()
        try:
            os.symlink(target_path, tmp_link)
            os.replace(tmp_link, dst_path)
        except Exception:
            if os.path.lexists(tmp_link):
                try:
                    tmp_link.unlink()
                except OSError:
                    pass
            raise
        return "symlink"

    backup_path: Path | None = None
    if os.path.lexists(dst_path):
        if not is_dir_link(dst_path):
            raise OSError(f"Existing path is not a directory link: {dst_path}")
        backup_path = dst_path.parent / f".{dst_path.name}.old.{os.getpid()}"
        if os.path.lexists(backup_path):
            remove_dir_link(backup_path)
        os.rename(dst_path, backup_path)

    try:
        kind = create_dir_link(target_path, dst_path)
    except Exception:
        if backup_path is not None and os.path.lexists(backup_path):
            try:
                os.rename(backup_path, dst_path)
            except OSError:
                pass
        raise

    if backup_path is not None and os.path.lexists(backup_path):
        remove_dir_link(backup_path)
    return kind


def venv_bin_dir(venv_dir: Path | str) -> Path:
    """Return the platform-specific scripts/bin directory of a virtual environment."""
    return Path(venv_dir) / ("Scripts" if is_windows() else "bin")


def venv_python_path(venv_dir: Path | str) -> Path:
    """Return the platform-specific python executable path inside a virtual environment."""
    return venv_bin_dir(venv_dir) / ("python.exe" if is_windows() else "python")


def configure_stdio_utf8() -> None:
    """Ensure stdout/stderr use UTF-8 with replacement fallback to avoid Windows cp1252 crashes."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


@dataclass(frozen=True)
class CowProbeResult:
    """Result of probing strict Copy-on-Write (CoW) clone support between two paths."""

    supported: bool
    backend: str  # "apfs" | "reflink" | "none"
    same_device: bool
    reason: str | None = None


def _find_cow_probe_file(src_path: Path) -> Path | None:
    """Locate an existing regular non-symlink file inside *src_path* (shallow search, read-only)."""
    try:
        if not src_path.is_symlink() and src_path.is_file():
            return src_path
        if not src_path.is_dir():
            return None
    except OSError:
        return None

    subdirs: list[Path] = []
    skipped_dirs = {".git", "node_modules", ".venv"}
    try:
        with os.scandir(src_path) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=False):
                        return Path(entry.path)
                    if (
                        len(subdirs) < 32
                        and entry.name not in skipped_dirs
                        and entry.is_dir(follow_symlinks=False)
                    ):
                        subdirs.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        return None

    for subdir in subdirs:
        try:
            with os.scandir(subdir) as it:
                for entry in it:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            return Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def _cleanup_cow_partial(dst_path: Path) -> None:
    """Remove a partial non-symlink CoW clone destination without following links."""
    try:
        if not os.path.lexists(dst_path):
            return
        if is_dir_link(dst_path):
            return
        if dst_path.is_dir():
            shutil.rmtree(dst_path, ignore_errors=True)
        else:
            dst_path.unlink(missing_ok=True)
    except OSError:
        pass


def probe_cow_support(src_dir: Path | str, dst_parent_dir: Path | str) -> CowProbeResult:
    """Probe whether strict Copy-on-Write cloning is supported from *src_dir* into *dst_parent_dir*.

    Never writes any file into *src_dir*.
    """
    if is_windows():
        return CowProbeResult(False, "none", False, "unsupported_os")

    src = Path(src_dir)
    dst_parent = Path(dst_parent_dir)
    try:
        src_stat = os.stat(src)
        dst_stat = os.stat(dst_parent)
    except OSError:
        return CowProbeResult(False, "none", False, "stat_failed")

    if src_stat.st_dev != dst_stat.st_dev:
        return CowProbeResult(False, "none", False, "cross_volume")

    if sys.platform == "darwin":
        backend = "apfs"
        cmd_prefix = ["cp", "-c"]
    elif sys.platform.startswith("linux"):
        backend = "reflink"
        cmd_prefix = ["cp", "--reflink=always"]
    else:
        return CowProbeResult(False, "none", True, "unsupported_os")

    probe_src = _find_cow_probe_file(src)
    created_temp_src = False
    stamp = f"{os.getpid()}.{time.monotonic_ns()}"
    if probe_src is None:
        probe_src = dst_parent / f".castrun-cow-probe-src.{stamp}"
        try:
            probe_src.write_bytes(b"castrun-cow-probe\n")
            created_temp_src = True
        except OSError:
            return CowProbeResult(False, "none", True, "no_probe_file")

    probe_dst = dst_parent / f".castrun-cow-probe-dst.{stamp}"
    try:
        res = subprocess.run(
            [*cmd_prefix, str(probe_src), str(probe_dst)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return CowProbeResult(False, "none", True, "cow_failed")
    finally:
        _cleanup_cow_partial(probe_dst)
        if created_temp_src:
            _cleanup_cow_partial(probe_src)

    if res.returncode == 0:
        return CowProbeResult(True, backend, True, None)
    return CowProbeResult(False, "none", True, "cow_failed")


def cow_clone_dir(src: Path | str, dst: Path | str) -> tuple[bool, str]:
    """Strictly CoW-clone directory *src* to non-existent *dst* without physical-copy fallback."""
    if is_windows():
        return False, "unsupported_os"

    if sys.platform == "darwin":
        backend = "apfs"
        cmd_prefix = ["cp", "-cR"]
    elif sys.platform.startswith("linux"):
        backend = "reflink"
        cmd_prefix = ["cp", "--reflink=always", "-a"]
    else:
        return False, "unsupported_os"

    src_path = Path(src)
    dst_path = Path(dst)
    if os.path.lexists(dst_path):
        return False, f"Destination already exists: {dst_path}"
    if is_dir_link(src_path) or not src_path.is_dir():
        return False, f"Source is not a real directory: {src_path}"

    try:
        res = subprocess.run(
            [*cmd_prefix, str(src_path), str(dst_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _cleanup_cow_partial(dst_path)
        return False, str(exc)

    if res.returncode != 0:
        _cleanup_cow_partial(dst_path)
        detail = (res.stderr or res.stdout).strip() or f"cp exited with code {res.returncode}"
        return False, detail
    return True, backend
