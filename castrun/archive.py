"""Core archive & retention engine for CastRun (pure stdlib, cross-platform)."""

from __future__ import annotations

import contextlib
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterator

from .config import (
    atomic_write_json,
    get_archive_dir,
    get_archive_meta_path,
    get_plans_dir,
    get_runs_dir,
)
from .monitor_config import load_monitor_config
from .origin import normalize_origin, resolve_origin
from .platform_utils import is_windows, pid_alive
from .security import UnsafePathError, ensure_within_dir, validate_safe_id

# Guardrail block codes
BLOCK_ACTIVE_STATUS = "active_status"
BLOCK_UNCLEANED_WORKTREE = "uncleaned_worktree"
BLOCK_REFERENCED_BY_ACTIVE_RUN = "referenced_by_active_run"
BLOCK_PINNED = "pinned"
BLOCK_WITHIN_RECENT_QUOTA = "within_recent_quota"
BLOCK_GIT_TRACKED = "git_tracked"
BLOCK_UNSAFE_PATH = "unsafe_path"
BLOCK_NON_GIT_DEGRADED = "non_git_degraded"

ACTIVE_RUN_STATUSES: frozenset[str] = frozenset({"queued", "running", "pending", "needs_input"})
FAILED_RUN_STATUSES: frozenset[str] = frozenset(
    {"failed", "completed_with_errors", "aborted", "interrupted"}
)
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset(
    {
        "completed",
        "failed",
        "skipped",
        "aborted",
        "interrupted",
        "cancelled",
        "completed_with_errors",
        "error",
    }
)

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.RLock] = {}

_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _utc_now(now: float | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return datetime.fromtimestamp(float(now), tz=timezone.utc)


def _utc_iso(now: float | None = None) -> str:
    return _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_ts(now: float | None = None) -> float:
    return time.time() if now is None else float(now)


def _parse_iso_ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _resolve_origin_strict(origin: str | None) -> str:
    if origin is not None and str(origin).strip():
        return normalize_origin(origin, strict=True)
    return resolve_origin(None)


def load_retention_config(home_override: Path | str | None = None) -> dict[str, Any]:
    """Load effective retention configuration (`monitor.json > config.json > defaults`)."""
    monitor_cfg = load_monitor_config(home_override=home_override)
    return copy.deepcopy(monitor_cfg["retention"])


# ---------------------------------------------------------------------------
# Cross-process archive lock (.archive.lock)
# ---------------------------------------------------------------------------


def _get_thread_lock(lock_path: Path) -> threading.RLock:
    key = str(lock_path.resolve())
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


_LOCK_DEPTH: dict[Path, int] = {}


@contextlib.contextmanager
def _archive_lock(archive_root: Path) -> Iterator[None]:
    """Acquire an exclusive cross-process + in-process lock on `<archive_root>/.archive.lock`."""
    archive_root.mkdir(parents=True, exist_ok=True)
    lock_path = archive_root / ".archive.lock"
    tlock = _get_thread_lock(lock_path)
    with tlock:
        depth = _LOCK_DEPTH.get(lock_path, 0)
        if depth > 0:
            # Re-entrant acquisition by the owning thread: flock on a new fd would self-deadlock.
            _LOCK_DEPTH[lock_path] = depth + 1
            try:
                yield
            finally:
                _LOCK_DEPTH[lock_path] = depth
            return
        _LOCK_DEPTH[lock_path] = 1
        try:
            with _archive_lock_file(lock_path):
                yield
        finally:
            _LOCK_DEPTH.pop(lock_path, None)


@contextlib.contextmanager
def _archive_lock_file(lock_path: Path) -> Iterator[None]:
    if True:
        fh = open(lock_path, "a+b")
        try:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\n")
                fh.flush()
            fh.seek(0)
            if is_windows():
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


# ---------------------------------------------------------------------------
# Archive metadata persistence (index.json, pins.json, audit.jsonl)
# ---------------------------------------------------------------------------


def _index_path(archive_root: Path) -> Path:
    return archive_root / "index.json"


def _pins_path(archive_root: Path) -> Path:
    return archive_root / "pins.json"


def _audit_path(archive_root: Path) -> Path:
    return archive_root / "audit.jsonl"


def _load_index(archive_root: Path, origin: str) -> dict[str, Any]:
    path = _index_path(archive_root)
    if not path.is_file():
        return {"schema_version": 1, "origin": origin, "items": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"schema_version": 1, "origin": origin, "items": {}}
    if not isinstance(raw, dict):
        return {"schema_version": 1, "origin": origin, "items": {}}
    items = raw.get("items")
    if not isinstance(items, dict):
        items = {}
    return {
        "schema_version": 1,
        "origin": str(raw.get("origin") or origin),
        "items": dict(items),
    }


def _save_index(archive_root: Path, index: dict[str, Any]) -> None:
    payload = {
        "schema_version": 1,
        "origin": index.get("origin", "unknown"),
        "items": index.get("items", {}),
    }
    atomic_write_json(_index_path(archive_root), payload)


def _load_pins(archive_root: Path) -> dict[str, Any]:
    path = _pins_path(archive_root)
    if not path.is_file():
        return {"schema_version": 1, "items": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"schema_version": 1, "items": {}}
    if not isinstance(raw, dict):
        return {"schema_version": 1, "items": {}}
    items = raw.get("items")
    if not isinstance(items, dict):
        items = {}
    return {"schema_version": 1, "items": dict(items)}


def _save_pins(archive_root: Path, pins: dict[str, Any]) -> None:
    payload = {
        "schema_version": 1,
        "items": pins.get("items", {}),
    }
    atomic_write_json(_pins_path(archive_root), payload)


def _append_audit(archive_root: Path, record: dict[str, Any]) -> None:
    archive_root.mkdir(parents=True, exist_ok=True)
    path = _audit_path(archive_root)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass


def _is_pinned(
    pins_items: dict[str, Any],
    *,
    item_id: str,
    raw_id: str | None = None,
    entry: dict[str, Any] | None = None,
) -> bool:
    if isinstance(entry, dict) and entry.get("pinned") is True:
        return True
    if item_id in pins_items:
        return True
    if raw_id and raw_id in pins_items:
        return True
    return False


def _cleanup_stale_tmp_files(archive_root: Path) -> list[str]:
    """Remove leftover `*.tar.gz.tmp` files under `archive_root`."""
    removed: list[str] = []
    if not archive_root.is_dir():
        return removed
    for root, _dirs, files in os.walk(archive_root):
        for name in files:
            if name.endswith(".tar.gz.tmp"):
                p = Path(root) / name
                try:
                    p.unlink(missing_ok=True)
                    removed.append(str(p))
                except OSError:
                    pass
    return removed


# ---------------------------------------------------------------------------
# Path safety, sizing, timestamps & tar helpers
# ---------------------------------------------------------------------------


def _dir_size_and_mtime(path: Path) -> tuple[int, float]:
    """Compute total byte size and latest mtime without following symlinks."""
    try:
        lst = os.lstat(path)
    except OSError:
        return 0, 0.0
    if not path.is_dir() or path.is_symlink():
        return int(lst.st_size), float(lst.st_mtime)

    total_size = 0
    max_mtime = float(lst.st_mtime)
    for root, dirs, files in os.walk(path, followlinks=False):
        root_p = Path(root)
        for name in files:
            fp = root_p / name
            try:
                st = os.lstat(fp)
                total_size += int(st.st_size)
                if st.st_mtime > max_mtime:
                    max_mtime = float(st.st_mtime)
            except OSError:
                continue
        for name in dirs:
            dp = root_p / name
            try:
                st = os.lstat(dp)
                if st.st_mtime > max_mtime:
                    max_mtime = float(st.st_mtime)
            except OSError:
                continue
    return total_size, max_mtime


def _has_escaping_symlink(root_dir: Path, boundary_dir: Path) -> bool:
    """Return True if `root_dir` itself or any descendant symlink escapes `boundary_dir`."""
    boundary_resolved = boundary_dir.expanduser().resolve()
    try:
        if root_dir.is_symlink():
            target = root_dir.resolve()
            if not target.is_relative_to(boundary_resolved):
                return True
        else:
            resolved = root_dir.resolve()
            if resolved != boundary_resolved and not resolved.is_relative_to(boundary_resolved):
                return True
    except (OSError, RuntimeError):
        return True

    if root_dir.is_symlink() or not root_dir.is_dir():
        return False

    for cur_root, dirs, files in os.walk(root_dir, followlinks=False):
        cur_p = Path(cur_root)
        for name in (*dirs, *files):
            candidate = cur_p / name
            if candidate.is_symlink():
                try:
                    resolved = candidate.resolve()
                except (OSError, RuntimeError):
                    return True
                if not resolved.is_relative_to(boundary_resolved):
                    return True
    return False


def _workspace_key(workspace_path: Path | str) -> str:
    resolved = str(Path(workspace_path).expanduser().resolve())
    name = Path(resolved).name or "workspace"
    slug = _SAFE_SLUG_RE.sub("-", name).strip(".-").lower()[:24] or "ws"
    if not slug[0].isalnum():
        slug = f"w{slug}"
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:8]
    return validate_safe_id(f"{slug}-{digest}", label="workspace_key")


def _safe_archive_basename(rel_posix: str) -> str:
    slug = _SAFE_SLUG_RE.sub("_", rel_posix.strip("/")).strip("._-")[:48] or "artifact"
    if not slug[0].isalnum():
        slug = f"a{slug}"
    digest = hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[:8]
    return validate_safe_id(f"{slug}-{digest}", label="archive_name")


def _pack_tar_gz_atomic(source_path: Path, target_tar: Path, arc_root_name: str) -> int:
    """Atomically pack `source_path` into `target_tar` via `.tmp`, fsync, verify, os.replace.

    Returns the archive byte size. Leaves `source_path` completely untouched on any error.
    """
    target_tar.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_tar.with_name(f"{target_tar.name}.tmp")
    if tmp_path.exists():
        tmp_path.unlink(missing_ok=True)

    try:
        with open(tmp_path, "wb") as raw_fh:
            with tarfile.open(fileobj=raw_fh, mode="w:gz") as tf:
                if source_path.is_dir() and not source_path.is_symlink():
                    tf.add(source_path, arcname=arc_root_name, recursive=True)
                else:
                    tf.add(source_path, arcname=arc_root_name, recursive=False)
            raw_fh.flush()
            os.fsync(raw_fh.fileno())

        # Verify integrity before atomic replace
        with tarfile.open(tmp_path, mode="r:gz") as tf:
            members = tf.getmembers()
            if not members:
                raise RuntimeError(f"Archive verification failed: empty tar {tmp_path}")
            for member in members:
                if member.isfile():
                    extracted = tf.extractfile(member)
                    if extracted is not None:
                        while extracted.read(65536):
                            pass

        os.replace(tmp_path, target_tar)
        return int(target_tar.stat().st_size)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validate_tar_member(member: tarfile.TarInfo, dest_resolved: Path) -> None:
    """Validate a tar member against traversal, absolute paths, devices, and link escapes."""
    name = member.name
    if not name or "\x00" in name:
        raise UnsafePathError(f"Malicious tar member name: {name!r}")
    if name.startswith("/") or name.startswith("\\") or _WIN_DRIVE_RE.match(name):
        raise UnsafePathError(f"Absolute path blocked in tar member: {name!r}")

    posix_parts = PurePosixPath(name).parts
    win_parts = PureWindowsPath(name).parts
    if ".." in posix_parts or ".." in win_parts:
        raise UnsafePathError(f"Path traversal blocked in tar member: {name!r}")

    if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
        raise UnsafePathError(f"Special device/FIFO blocked in tar member: {name!r}")

    rel = PurePosixPath(*[p for p in posix_parts if p not in ("", ".")])
    if str(rel) in ("", "."):
        if not member.isdir():
            raise UnsafePathError(f"Non-directory root member blocked: {name!r}")
        target = dest_resolved
    else:
        target = (dest_resolved / Path(*rel.parts)).resolve()
        if not target.is_relative_to(dest_resolved):
            raise UnsafePathError(f"Tar member escapes destination: {name!r}")

    if member.issym() or member.islnk():
        link = member.linkname or ""
        if not link or "\x00" in link:
            raise UnsafePathError(f"Invalid link target in tar member: {name!r}")
        if link.startswith("/") or link.startswith("\\") or _WIN_DRIVE_RE.match(link):
            raise UnsafePathError(f"Absolute link target blocked in tar member: {name!r} -> {link!r}")
        if member.issym():
            resolved_link = (target.parent / link).resolve()
        else:
            if ".." in PurePosixPath(link).parts or ".." in PureWindowsPath(link).parts:
                raise UnsafePathError(f"Hardlink traversal blocked in tar member: {name!r} -> {link!r}")
            resolved_link = (dest_resolved / link).resolve()
        if resolved_link != dest_resolved and not resolved_link.is_relative_to(dest_resolved):
            raise UnsafePathError(f"Escaping link blocked in tar member: {name!r} -> {link!r}")


def _safe_extract_tar(tar_path: Path, dest_dir: Path) -> list[str]:
    """Safely extract `tar_path` into `dest_dir`, rejecting any malicious members."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    with tarfile.open(tar_path, mode="r:gz") as tf:
        members = tf.getmembers()
        for member in members:
            _validate_tar_member(member, dest_resolved)
        if sys.version_info >= (3, 12):
            try:
                tf.extractall(dest_resolved, members=members, filter="data")
            except tarfile.FilterError as exc:
                raise UnsafePathError(f"Tar extraction blocked by data filter: {exc}") from exc
        else:
            tf.extractall(dest_resolved, members=members)
        return [m.name for m in members]


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _run_git(repo_path: Path, args: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _is_git_repo(repo_path: Path) -> bool:
    if not repo_path.is_dir():
        return False
    res = _run_git(repo_path, ["rev-parse", "--is-inside-work-tree"])
    return res is not None and res.returncode == 0 and res.stdout.strip().lower() == "true"


def _git_tracked_files(repo_path: Path) -> set[str] | None:
    """Return set of POSIX relative paths tracked by Git, or None if not a Git repo / git missing."""
    if not _is_git_repo(repo_path):
        return None
    res = _run_git(repo_path, ["ls-files", "-z"])
    if res is None or res.returncode != 0:
        return None
    return {item.replace("\\", "/") for item in res.stdout.split("\x00") if item}


def _git_has_branch_prefix(repo_path: Path, pattern: str) -> bool:
    if not _is_git_repo(repo_path):
        return False
    res = _run_git(repo_path, ["branch", "--list", pattern])
    if res is None or res.returncode != 0:
        return False
    return bool(res.stdout.strip())


# ---------------------------------------------------------------------------
# Active run inspection & guardrail checks
# ---------------------------------------------------------------------------


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _read_runner_pid(run_dir: Path) -> int | None:
    pid_file = run_dir / "runner.pid"
    if not pid_file.is_file():
        return None
    try:
        return int(pid_file.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _extract_run_workspace(manifest: dict[str, Any]) -> str:
    routes = manifest.get("routes")
    if isinstance(routes, list):
        for r in routes:
            if isinstance(r, dict):
                wp = str(r.get("workspace_path") or r.get("primary_repo") or "").strip()
                if wp:
                    return wp
    plan = manifest.get("plan")
    if isinstance(plan, dict):
        tasks = plan.get("tasks")
        if isinstance(tasks, list):
            for t in tasks:
                if isinstance(t, dict):
                    ws = str(t.get("workspace") or "").strip()
                    if ws:
                        return ws
    return "_default"


def _collect_run_referenced_paths(manifest: dict[str, Any], run_dir: Path) -> set[Path]:
    """Collect resolved paths referenced by a run's context_files or plan metadata."""
    refs: set[Path] = set()
    plan = manifest.get("plan")
    if isinstance(plan, dict):
        for key in ("source_plan_dir", "plan_dir", "source_dir", "source_plan"):
            val = plan.get(key)
            if isinstance(val, str) and val.strip():
                try:
                    refs.add(Path(val).expanduser().resolve())
                except OSError:
                    pass
        tasks = plan.get("tasks")
        if isinstance(tasks, list):
            for t in tasks:
                if not isinstance(t, dict):
                    continue
                ctx_files = t.get("context_files")
                if isinstance(ctx_files, list):
                    for cf in ctx_files:
                        if isinstance(cf, str) and cf.strip():
                            try:
                                refs.add(Path(cf).expanduser().resolve())
                            except OSError:
                                pass

    for key in ("source_plan_dir", "plan_dir", "source_dir", "source_plan"):
        val = manifest.get(key)
        if isinstance(val, str) and val.strip():
            try:
                refs.add(Path(val).expanduser().resolve())
            except OSError:
                pass

    # Also check <run_dir>/plan.json if manifest omitted extra metadata
    plan_json = _read_json_dict(run_dir / "plan.json")
    if plan_json is not None:
        for key in ("source_plan_dir", "plan_dir", "source_dir", "source_plan"):
            val = plan_json.get(key)
            if isinstance(val, str) and val.strip():
                try:
                    refs.add(Path(val).expanduser().resolve())
                except OSError:
                    pass
    return refs


def _check_run_active(manifest: dict[str, Any], run_dir: Path) -> bool:
    status = str(manifest.get("status") or "").strip().lower()
    if status in ACTIVE_RUN_STATUSES:
        return True

    pid = _read_runner_pid(run_dir)
    if pid is not None and pid_alive(pid):
        return True

    results = manifest.get("results")
    if isinstance(results, dict):
        for res in results.values():
            if isinstance(res, dict):
                t_status = str(res.get("status") or "").strip().lower()
                if t_status and t_status not in TERMINAL_TASK_STATUSES:
                    return True

    tasks_dir = run_dir / "tasks"
    if tasks_dir.is_dir():
        for tdir in tasks_dir.iterdir():
            if not tdir.is_dir():
                continue
            st_obj = _read_json_dict(tdir / "status.json")
            if st_obj is not None:
                t_status = str(st_obj.get("status") or "").strip().lower()
                if t_status and t_status not in TERMINAL_TASK_STATUSES:
                    return True
    return False


def _check_run_uncleaned_worktree(manifest: dict[str, Any], run_id: str) -> bool:
    results = manifest.get("results")
    if not isinstance(results, dict):
        return False

    repo_paths: set[Path] = set()
    routes = manifest.get("routes")
    if isinstance(routes, list):
        for r in routes:
            if isinstance(r, dict):
                pr = str(r.get("primary_repo") or "").strip()
                if pr:
                    repo_paths.add(Path(pr).expanduser())

    has_worktree_usage = False
    for res in results.values():
        if not isinstance(res, dict):
            continue
        worktrees = res.get("worktrees")
        if isinstance(worktrees, dict) and worktrees:
            has_worktree_usage = True
            for _repo_name, wt_val in worktrees.items():
                if isinstance(wt_val, str) and wt_val.strip():
                    if Path(wt_val).expanduser().exists():
                        return True
                elif isinstance(wt_val, dict):
                    wt_path = str(wt_val.get("path") or "").strip()
                    if wt_path and Path(wt_path).expanduser().exists():
                        return True
                    wt_branch = str(wt_val.get("branch") or "").strip()
                    wt_repo = str(wt_val.get("repo") or "").strip()
                    if wt_branch and wt_repo and _git_has_branch_prefix(Path(wt_repo), wt_branch):
                        return True

    if has_worktree_usage:
        for repo_p in repo_paths:
            if _git_has_branch_prefix(repo_p, f"castrun/{run_id}*"):
                return True
    return False


def _path_is_referenced(target: Path, refs: set[Path]) -> bool:
    try:
        target_res = target.expanduser().resolve()
    except OSError:
        return False
    for ref in refs:
        if ref == target_res or ref.is_relative_to(target_res) or target_res.is_relative_to(ref):
            return True
    return False


# ---------------------------------------------------------------------------
# Scanning active runs & plans
# ---------------------------------------------------------------------------


def _scan_runs(
    home_override: Path | str | None,
    origin: str,
    retention: dict[str, Any],
    pins_items: dict[str, Any],
    now_ts: float,
) -> tuple[list[dict[str, Any]], dict[str, set[Path]]]:
    """Scan `<home>/runs/<origin>/` and return (run_entries, run_id -> referenced_paths)."""
    runs_root = get_runs_dir(home_override, origin=origin)
    entries: list[dict[str, Any]] = []
    run_refs: dict[str, set[Path]] = {}

    if not runs_root.is_dir():
        return entries, run_refs

    raw_records: list[dict[str, Any]] = []
    for child in sorted(runs_root.iterdir()):
        if child.name.startswith("."):
            continue
        if not child.is_dir() and not child.is_symlink():
            continue

        run_id = child.name
        item_id = f"run:{run_id}"
        blocked: list[str] = []

        try:
            validate_safe_id(run_id, label="run_id")
            ensure_within_dir(runs_root, child, label="run_dir")
            if _has_escaping_symlink(child, runs_root):
                blocked.append(BLOCK_UNSAFE_PATH)
        except (ValueError, UnsafePathError):
            blocked.append(BLOCK_UNSAFE_PATH)

        manifest = _read_json_dict(child / "manifest.json") if BLOCK_UNSAFE_PATH not in blocked else None
        if manifest is None and BLOCK_UNSAFE_PATH not in blocked:
            # Skip directories without manifest.json
            continue

        size_bytes, dir_mtime = _dir_size_and_mtime(child)
        status = str((manifest or {}).get("status") or "unknown").strip().lower()
        updated_ts = (
            _parse_iso_ts((manifest or {}).get("updated_at"))
            or _parse_iso_ts((manifest or {}).get("created_at"))
            or dir_mtime
        )
        age_days = max(0.0, (now_ts - updated_ts) / 86400.0)
        workspace = _extract_run_workspace(manifest or {})

        if manifest is not None:
            run_refs[run_id] = _collect_run_referenced_paths(manifest, child)
            if _check_run_active(manifest, child):
                blocked.append(BLOCK_ACTIVE_STATUS)
            if _check_run_uncleaned_worktree(manifest, run_id):
                blocked.append(BLOCK_UNCLEANED_WORKTREE)

        if _is_pinned(pins_items, item_id=item_id, raw_id=run_id):
            blocked.append(BLOCK_PINNED)

        threshold_days = (
            int(retention["failed_run_days"])
            if status in FAILED_RUN_STATUSES
            else int(retention["completed_run_days"])
        )
        expired = age_days >= threshold_days

        raw_records.append(
            {
                "item_id": item_id,
                "id": run_id,
                "kind": "run",
                "origin": origin,
                "path": str(child),
                "run_name": str((manifest or {}).get("run_name") or run_id),
                "status": status,
                "workspace": workspace,
                "updated_ts": updated_ts,
                "updated_at": _utc_iso(updated_ts),
                "age_days": round(age_days, 2),
                "threshold_days": threshold_days,
                "expired": expired,
                "size_bytes": size_bytes,
                "blocked_reasons": blocked,
            }
        )

    # Apply keep_recent_per_workspace quota (newest N active runs per workspace)
    keep_recent = int(retention.get("keep_recent_per_workspace", 5))
    if keep_recent > 0:
        by_ws: dict[str, list[dict[str, Any]]] = {}
        for rec in raw_records:
            by_ws.setdefault(rec["workspace"], []).append(rec)
        for ws_recs in by_ws.values():
            ws_recs.sort(key=lambda r: (r["updated_ts"], r["id"]), reverse=True)
            for rec in ws_recs[:keep_recent]:
                if BLOCK_WITHIN_RECENT_QUOTA not in rec["blocked_reasons"]:
                    rec["blocked_reasons"].append(BLOCK_WITHIN_RECENT_QUOTA)

    for rec in raw_records:
        rec["eligible"] = bool(rec["expired"] and not rec["blocked_reasons"])
        entries.append(rec)

    return entries, run_refs


def _scan_plans(
    home_override: Path | str | None,
    origin: str,
    retention: dict[str, Any],
    pins_items: dict[str, Any],
    run_refs: dict[str, set[Path]],
    now_ts: float,
) -> list[dict[str, Any]]:
    """Scan `<home>/plans/<origin>/` and evaluate orphan/reference guardrails."""
    plans_root = get_plans_dir(home_override, origin=origin)
    entries: list[dict[str, Any]] = []
    if not plans_root.is_dir():
        return entries

    threshold_days = int(retention["orphan_plan_days"])

    for child in sorted(plans_root.iterdir()):
        if child.name.startswith("."):
            continue
        plan_key = child.name
        item_id = f"plan:{plan_key}"
        blocked: list[str] = []

        try:
            validate_safe_id(plan_key, label="plan_key")
            ensure_within_dir(plans_root, child, label="plan_path")
            if _has_escaping_symlink(child, plans_root):
                blocked.append(BLOCK_UNSAFE_PATH)
        except (ValueError, UnsafePathError):
            blocked.append(BLOCK_UNSAFE_PATH)

        size_bytes, mtime = _dir_size_and_mtime(child)
        age_days = max(0.0, (now_ts - mtime) / 86400.0)
        expired = age_days >= threshold_days

        referencing_run_ids: list[str] = []
        if BLOCK_UNSAFE_PATH not in blocked:
            for rid, refs in run_refs.items():
                if _path_is_referenced(child, refs):
                    referencing_run_ids.append(rid)
            if referencing_run_ids:
                blocked.append(BLOCK_REFERENCED_BY_ACTIVE_RUN)

        if _is_pinned(pins_items, item_id=item_id, raw_id=plan_key):
            blocked.append(BLOCK_PINNED)

        entries.append(
            {
                "item_id": item_id,
                "id": plan_key,
                "kind": "plan",
                "origin": origin,
                "path": str(child),
                "updated_ts": mtime,
                "updated_at": _utc_iso(mtime),
                "age_days": round(age_days, 2),
                "threshold_days": threshold_days,
                "expired": expired,
                "size_bytes": size_bytes,
                "referencing_run_ids": sorted(referencing_run_ids),
                "blocked_reasons": blocked,
                "eligible": bool(expired and not blocked),
            }
        )

    return entries


# ---------------------------------------------------------------------------
# Public API: scan_archive, get_archive_summary, list_archived, pins
# ---------------------------------------------------------------------------


def scan_archive(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    domains: tuple[str, ...] | list[str] = ("runs", "plans"),
    now: float | None = None,
) -> dict[str, Any]:
    """Scan runtime runs and/or plans for archival eligibility and guardrail status."""
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    retention = load_retention_config(home_override=home_override)
    archive_root = get_archive_dir(home_override, origin=norm_origin)

    stale_cleaned = _cleanup_stale_tmp_files(archive_root)
    pins_items = _load_pins(archive_root)["items"]

    domain_set = {str(d).strip().lower() for d in domains}
    run_entries, run_refs = _scan_runs(home_override, norm_origin, retention, pins_items, now_ts)
    plan_entries: list[dict[str, Any]] = []
    if "plans" in domain_set:
        plan_entries = _scan_plans(home_override, norm_origin, retention, pins_items, run_refs, now_ts)

    all_items: list[dict[str, Any]] = []
    if "runs" in domain_set:
        all_items.extend(run_entries)
    if "plans" in domain_set:
        all_items.extend(plan_entries)

    eligible = [item for item in all_items if item["eligible"]]
    blocked = [item for item in all_items if item["blocked_reasons"]]

    return {
        "origin": norm_origin,
        "scanned_at": _utc_iso(now_ts),
        "retention": retention,
        "runs": run_entries if "runs" in domain_set else [],
        "plans": plan_entries if "plans" in domain_set else [],
        "eligible": eligible,
        "blocked": blocked,
        "stale_tmp_cleaned": stale_cleaned,
    }


def list_archived(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """List archived entries from `<archive_root>/index.json`."""
    norm_origin = _resolve_origin_strict(origin)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    index = _load_index(archive_root, norm_origin)
    pins_items = _load_pins(archive_root)["items"]

    result: list[dict[str, Any]] = []
    for item_id, raw_entry in index["items"].items():
        if not isinstance(raw_entry, dict):
            continue
        if kind and raw_entry.get("kind") != kind:
            continue
        entry = copy.deepcopy(raw_entry)
        entry.setdefault("item_id", item_id)
        entry["pinned"] = _is_pinned(
            pins_items,
            item_id=item_id,
            raw_id=str(entry.get("id") or ""),
            entry=entry,
        )
        result.append(entry)

    result.sort(key=lambda e: str(e.get("archived_at") or ""), reverse=True)
    return result


def get_archive_summary(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Return high-level counts and sizes for active candidates and archived items."""
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    scan = scan_archive(home_override=home_override, origin=norm_origin, now=now_ts)
    archived = list_archived(home_override=home_override, origin=norm_origin)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    pins = _load_pins(archive_root)["items"]

    purge_days = int(scan["retention"]["purge_after_archive_days"])
    purge_eligible_count = 0
    total_archived_bytes = 0
    for entry in archived:
        total_archived_bytes += int(entry.get("archive_size_bytes") or 0)
        if entry.get("pinned"):
            continue
        arch_ts = _parse_iso_ts(entry.get("archived_at")) or now_ts
        if (now_ts - arch_ts) / 86400.0 >= purge_days:
            purge_eligible_count += 1

    return {
        "origin": norm_origin,
        "retention": scan["retention"],
        "active_runs_count": len(scan["runs"]),
        "active_plans_count": len(scan["plans"]),
        "eligible_count": len(scan["eligible"]),
        "eligible_bytes": sum(int(i.get("size_bytes") or 0) for i in scan["eligible"]),
        "blocked_count": len(scan["blocked"]),
        "archived_count": len(archived),
        "archived_bytes": total_archived_bytes,
        "pinned_count": len(pins),
        "purge_eligible_count": purge_eligible_count,
    }


def list_pins(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> list[dict[str, Any]]:
    """List pinned items for an origin."""
    norm_origin = _resolve_origin_strict(origin)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    pins = _load_pins(archive_root)["items"]
    out: list[dict[str, Any]] = []
    for item_id, meta in sorted(pins.items()):
        rec = copy.deepcopy(meta) if isinstance(meta, dict) else {}
        rec["item_id"] = item_id
        out.append(rec)
    return out


def set_pin(
    item_id: str,
    pinned: bool = True,
    *,
    reason: str = "",
    home_override: Path | str | None = None,
    origin: str | None = None,
    operator_surface: str = "cli",
    now: float | None = None,
) -> dict[str, Any]:
    """Pin or unpin an active or archived item to protect it from archive/purge."""
    if not isinstance(item_id, str) or not item_id.strip():
        raise ValueError("item_id must be a non-empty string")
    clean_id = item_id.strip()
    norm_origin = _resolve_origin_strict(origin)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    now_iso = _utc_iso(now)

    with _archive_lock(archive_root):
        pins = _load_pins(archive_root)
        index = _load_index(archive_root, norm_origin)
        changed = False

        if pinned:
            pins["items"][clean_id] = {
                "item_id": clean_id,
                "pinned_at": now_iso,
                "reason": str(reason or ""),
                "operator_surface": operator_surface,
            }
            changed = True
        else:
            if clean_id in pins["items"]:
                pins["items"].pop(clean_id, None)
                changed = True
            # Also clear matching prefixed/unprefixed variants if present
            for key in list(pins["items"].keys()):
                if key.endswith(f":{clean_id}") or clean_id.endswith(f":{key}"):
                    pins["items"].pop(key, None)
                    changed = True

        # Sync pinned flag inside index.json if item is already archived
        index_updated = False
        for idx_key, entry in index["items"].items():
            if not isinstance(entry, dict):
                continue
            if idx_key == clean_id or str(entry.get("id") or "") == clean_id:
                entry["pinned"] = bool(pinned)
                index_updated = True

        _save_pins(archive_root, pins)
        if index_updated:
            _save_index(archive_root, index)

        _append_audit(
            archive_root,
            {
                "ts": now_iso,
                "action": "pin" if pinned else "unpin",
                "origin": norm_origin,
                "item_id": clean_id,
                "reason": str(reason or ""),
                "operator_surface": operator_surface,
            },
        )

    return {
        "item_id": clean_id,
        "origin": norm_origin,
        "pinned": bool(pinned),
        "changed": changed or index_updated,
        "updated_at": now_iso,
    }


# ---------------------------------------------------------------------------
# Atomic archival (runs & plans, with coupled plan/run archival support)
# ---------------------------------------------------------------------------


def _match_requested_id(rec: dict[str, Any], requested: set[str]) -> bool:
    return rec["item_id"] in requested or rec["id"] in requested


def archive_items(
    ids: list[str] | None = None,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    domains: tuple[str, ...] | list[str] = ("runs", "plans"),
    apply: bool = True,
    operator_surface: str = "cli",
    now: float | None = None,
) -> dict[str, Any]:
    """Archive eligible runs/plans atomically with full guardrail enforcement.

    - When `ids` is None: archives items eligible under retention rules.
    - When `ids` is provided: explicitly targets those items; bypasses `within_recent_quota`
      and age threshold, while still strictly enforcing all hard guardrails (`active_status`,
      `uncleaned_worktree`, `referenced_by_active_run`, `pinned`, `unsafe_path`).
    - Coupled archival: if a plan's referencing runs are ALL being archived in the same batch,
      `referenced_by_active_run` is lifted and `related_run_ids` / `related_plan_paths` are recorded.
    """
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    now_dt = _utc_now(now_ts)
    now_iso = _utc_iso(now_ts)
    ym = now_dt.strftime("%Y-%m")
    archive_root = get_archive_dir(home_override, origin=norm_origin)

    explicit_ids: set[str] | None = {s.strip() for s in ids if isinstance(s, str) and s.strip()} if ids is not None else None
    domain_set = {str(d).strip().lower() for d in domains}

    with _archive_lock(archive_root):
        _cleanup_stale_tmp_files(archive_root)
        retention = load_retention_config(home_override=home_override)
        pins_items = _load_pins(archive_root)["items"]
        index = _load_index(archive_root, norm_origin)

        run_entries, run_refs = _scan_runs(home_override, norm_origin, retention, pins_items, now_ts)
        plan_entries = (
            _scan_plans(home_override, norm_origin, retention, pins_items, run_refs, now_ts)
            if "plans" in domain_set
            else []
        )

        # 1. Select candidate runs
        selected_runs: list[dict[str, Any]] = []
        blocked_results: list[dict[str, Any]] = []
        matched_ids: set[str] = set()

        if "runs" in domain_set:
            for rec in run_entries:
                if explicit_ids is not None:
                    if not _match_requested_id(rec, explicit_ids):
                        continue
                    matched_ids.add(rec["item_id"])
                    matched_ids.add(rec["id"])
                    hard_blocks = [b for b in rec["blocked_reasons"] if b != BLOCK_WITHIN_RECENT_QUOTA]
                    if hard_blocks:
                        blocked_results.append(
                            {"item_id": rec["item_id"], "kind": "run", "blocked_reasons": hard_blocks}
                        )
                    else:
                        selected_runs.append(rec)
                else:
                    if rec["eligible"]:
                        selected_runs.append(rec)
                    elif rec["blocked_reasons"]:
                        blocked_results.append(
                            {
                                "item_id": rec["item_id"],
                                "kind": "run",
                                "blocked_reasons": list(rec["blocked_reasons"]),
                            }
                        )

        batch_run_ids = {rec["id"] for rec in selected_runs}

        # 2. Select candidate plans (supporting coupled archival when all referencing runs are in batch)
        selected_plans: list[dict[str, Any]] = []
        if "plans" in domain_set:
            for rec in plan_entries:
                ref_runs = list(rec.get("referencing_run_ids") or [])
                coupled = bool(ref_runs) and all(rid in batch_run_ids for rid in ref_runs)
                effective_blocks = [
                    b
                    for b in rec["blocked_reasons"]
                    if not (coupled and b == BLOCK_REFERENCED_BY_ACTIVE_RUN)
                ]

                if explicit_ids is not None:
                    if not _match_requested_id(rec, explicit_ids):
                        continue
                    matched_ids.add(rec["item_id"])
                    matched_ids.add(rec["id"])
                    if effective_blocks:
                        blocked_results.append(
                            {"item_id": rec["item_id"], "kind": "plan", "blocked_reasons": effective_blocks}
                        )
                    else:
                        rec_copy = dict(rec)
                        rec_copy["related_run_ids"] = sorted(ref_runs) if coupled else []
                        selected_plans.append(rec_copy)
                else:
                    # Rule mode: archive if expired (or coupled with expiring runs) and no effective blocks
                    if (rec["expired"] or coupled) and not effective_blocks:
                        rec_copy = dict(rec)
                        rec_copy["related_run_ids"] = sorted(ref_runs) if coupled else []
                        selected_plans.append(rec_copy)
                    elif effective_blocks:
                        blocked_results.append(
                            {"item_id": rec["item_id"], "kind": "plan", "blocked_reasons": effective_blocks}
                        )

        not_found = (
            sorted(req for req in explicit_ids if req not in matched_ids)
            if explicit_ids is not None
            else []
        )

        if not apply:
            return {
                "origin": norm_origin,
                "dry_run": True,
                "would_archive": [
                    {"item_id": r["item_id"], "kind": r["kind"], "path": r["path"], "size_bytes": r["size_bytes"]}
                    for r in (*selected_runs, *selected_plans)
                ],
                "blocked": blocked_results,
                "not_found": not_found,
            }

        # Build reverse map run_id -> coupled plan paths
        run_to_plan_paths: dict[str, list[str]] = {}
        for prec in selected_plans:
            for rid in prec.get("related_run_ids") or []:
                run_to_plan_paths.setdefault(rid, []).append(prec["path"])

        archived_results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        # 3. Archive runs first, then plans (so plans are only archived if referencing runs succeeded)
        archived_run_ids: set[str] = set()
        for rec in selected_runs:
            src = Path(rec["path"])
            safe_id = validate_safe_id(rec["id"], label="run_id")
            target_tar = ensure_within_dir(
                archive_root,
                archive_root / "runs" / ym / f"{safe_id}.tar.gz",
                label="archive_tar",
            )
            try:
                tar_size = _pack_tar_gz_atomic(src, target_tar, safe_id)
                entry: dict[str, Any] = {
                    "item_id": rec["item_id"],
                    "id": rec["id"],
                    "kind": "run",
                    "origin": norm_origin,
                    "run_name": rec.get("run_name", rec["id"]),
                    "status": rec.get("status", "unknown"),
                    "workspace": rec.get("workspace", "_default"),
                    "original_path": str(src),
                    "archive_path": str(target_tar),
                    "arc_root_name": safe_id,
                    "original_size_bytes": int(rec["size_bytes"]),
                    "archive_size_bytes": tar_size,
                    "archived_at": now_iso,
                    "pinned": False,
                    "related_plan_paths": sorted(set(run_to_plan_paths.get(rec["id"], []))),
                }
                index["items"][rec["item_id"]] = entry
                _save_index(archive_root, index)
            except Exception as exc:
                # Preserve source on any error and clean up newly created tar if index save failed
                try:
                    target_tar.unlink(missing_ok=True)
                except OSError:
                    pass
                index["items"].pop(rec["item_id"], None)
                errors.append({"item_id": rec["item_id"], "error": str(exc)})
                continue

            shutil.rmtree(src)
            archived_run_ids.add(rec["id"])
            _append_audit(
                archive_root,
                {
                    "ts": now_iso,
                    "action": "archive",
                    "origin": norm_origin,
                    "item_id": rec["item_id"],
                    "kind": "run",
                    "original_path": str(src),
                    "archive_path": str(target_tar),
                    "archive_size_bytes": tar_size,
                    "operator_surface": operator_surface,
                },
            )
            archived_results.append(entry)

        for rec in selected_plans:
            rel_runs = list(rec.get("related_run_ids") or [])
            if rel_runs and not all(rid in archived_run_ids for rid in rel_runs):
                blocked_results.append(
                    {
                        "item_id": rec["item_id"],
                        "kind": "plan",
                        "blocked_reasons": [BLOCK_REFERENCED_BY_ACTIVE_RUN],
                    }
                )
                continue

            src = Path(rec["path"])
            safe_id = validate_safe_id(rec["id"], label="plan_key")
            target_tar = ensure_within_dir(
                archive_root,
                archive_root / "plans" / ym / f"{safe_id}.tar.gz",
                label="archive_tar",
            )
            try:
                tar_size = _pack_tar_gz_atomic(src, target_tar, safe_id)
                entry = {
                    "item_id": rec["item_id"],
                    "id": rec["id"],
                    "kind": "plan",
                    "origin": norm_origin,
                    "original_path": str(src),
                    "archive_path": str(target_tar),
                    "arc_root_name": safe_id,
                    "original_size_bytes": int(rec["size_bytes"]),
                    "archive_size_bytes": tar_size,
                    "archived_at": now_iso,
                    "pinned": False,
                    "related_run_ids": rel_runs,
                }
                index["items"][rec["item_id"]] = entry
                _save_index(archive_root, index)
            except Exception as exc:
                try:
                    target_tar.unlink(missing_ok=True)
                except OSError:
                    pass
                index["items"].pop(rec["item_id"], None)
                errors.append({"item_id": rec["item_id"], "error": str(exc)})
                continue

            if src.is_dir() and not src.is_symlink():
                shutil.rmtree(src)
            else:
                src.unlink(missing_ok=True)

            _append_audit(
                archive_root,
                {
                    "ts": now_iso,
                    "action": "archive",
                    "origin": norm_origin,
                    "item_id": rec["item_id"],
                    "kind": "plan",
                    "original_path": str(src),
                    "archive_path": str(target_tar),
                    "archive_size_bytes": tar_size,
                    "related_run_ids": rel_runs,
                    "operator_surface": operator_surface,
                },
            )
            archived_results.append(entry)

    return {
        "origin": norm_origin,
        "dry_run": False,
        "archived": archived_results,
        "blocked": blocked_results,
        "not_found": not_found,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Safe restore
# ---------------------------------------------------------------------------


def _find_index_entry(index_items: dict[str, Any], item_id: str) -> tuple[str, dict[str, Any]] | None:
    if item_id in index_items and isinstance(index_items[item_id], dict):
        return item_id, index_items[item_id]
    for key, val in index_items.items():
        if isinstance(val, dict) and str(val.get("id") or "") == item_id:
            return key, val
    return None


def _allowed_restore_root(
    entry: dict[str, Any],
    home_override: Path | str | None,
    origin: str,
) -> Path:
    kind = str(entry.get("kind") or "")
    if kind == "run":
        return get_runs_dir(home_override, origin=origin)
    if kind == "plan":
        return get_plans_dir(home_override, origin=origin)
    if kind == "repo_temp":
        repo_root = str(entry.get("repo_path") or "").strip()
        if not repo_root:
            raise UnsafePathError("Missing repo_path in archived repo_temp entry")
        return Path(repo_root).expanduser().resolve()
    raise UnsafePathError(f"Unsupported archive entry kind: {kind!r}")


def restore_item(
    item_id: str,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    operator_surface: str = "cli",
    now: float | None = None,
) -> dict[str, Any]:
    """Safely restore an archived item to its original path."""
    norm_origin = _resolve_origin_strict(origin)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    now_iso = _utc_iso(now)

    with _archive_lock(archive_root):
        index = _load_index(archive_root, norm_origin)
        found = _find_index_entry(index["items"], item_id)
        if found is None:
            raise FileNotFoundError(f"Archived item not found: {item_id}")
        key, entry = found

        original_path = Path(str(entry["original_path"])).expanduser()
        archive_path = Path(str(entry["archive_path"])).expanduser()
        ensure_within_dir(archive_root, archive_path, label="archive_path")

        allowed_root = _allowed_restore_root(entry, home_override, norm_origin)
        ensure_within_dir(allowed_root, original_path, label="original_path")

        if os.path.lexists(original_path):
            raise FileExistsError(f"Refusing to restore over existing path: {original_path}")
        if not archive_path.is_file():
            raise FileNotFoundError(f"Archive file missing on disk: {archive_path}")

        original_path.parent.mkdir(parents=True, exist_ok=True)
        staging_dir = original_path.parent / f".castrun-restore-{os.getpid()}-{time.monotonic_ns()}.tmp"
        try:
            _safe_extract_tar(archive_path, staging_dir)
            arc_root = str(entry.get("arc_root_name") or "").strip()
            candidate = staging_dir / arc_root if arc_root else None
            if candidate is not None and os.path.lexists(candidate):
                extracted_root = candidate
            else:
                children = list(staging_dir.iterdir())
                if len(children) != 1:
                    raise RuntimeError(
                        f"Unexpected archive structure in {archive_path}: expected 1 root entry, got {len(children)}"
                    )
                extracted_root = children[0]

            os.replace(extracted_root, original_path)
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

        index["items"].pop(key, None)
        _save_index(archive_root, index)

        try:
            archive_path.unlink(missing_ok=True)
        except OSError:
            pass

        _append_audit(
            archive_root,
            {
                "ts": now_iso,
                "action": "restore",
                "origin": norm_origin,
                "item_id": key,
                "kind": entry.get("kind"),
                "original_path": str(original_path),
                "archive_path": str(archive_path),
                "operator_surface": operator_surface,
            },
        )

    return {
        "item_id": key,
        "kind": entry.get("kind"),
        "origin": norm_origin,
        "restored_path": str(original_path),
        "restored_at": now_iso,
    }


# ---------------------------------------------------------------------------
# Purge & audit
# ---------------------------------------------------------------------------


def purge_items(
    ids: list[str] | None = None,
    *,
    apply: bool = False,
    confirm: bool = False,
    home_override: Path | str | None = None,
    origin: str | None = None,
    operator_surface: str = "cli",
    now: float | None = None,
) -> dict[str, Any]:
    """Permanently purge archived `.tar.gz` bundles (requires `apply=True, confirm=True`)."""
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    now_iso = _utc_iso(now_ts)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    retention = load_retention_config(home_override=home_override)
    purge_days = int(retention["purge_after_archive_days"])

    explicit_ids = (
        {s.strip() for s in ids if isinstance(s, str) and s.strip()} if ids is not None else None
    )
    do_apply = bool(apply and confirm)

    with _archive_lock(archive_root):
        index = _load_index(archive_root, norm_origin)
        pins_items = _load_pins(archive_root)["items"]

        candidates: list[tuple[str, dict[str, Any]]] = []
        blocked: list[dict[str, Any]] = []
        matched: set[str] = set()

        for key, entry in list(index["items"].items()):
            if not isinstance(entry, dict):
                continue
            raw_id = str(entry.get("id") or "")
            if explicit_ids is not None:
                if key not in explicit_ids and raw_id not in explicit_ids:
                    continue
                matched.add(key)
                matched.add(raw_id)
            else:
                arch_ts = _parse_iso_ts(entry.get("archived_at")) or now_ts
                if (now_ts - arch_ts) / 86400.0 < purge_days:
                    continue

            if _is_pinned(pins_items, item_id=key, raw_id=raw_id, entry=entry):
                blocked.append({"item_id": key, "kind": entry.get("kind"), "blocked_reasons": [BLOCK_PINNED]})
                continue
            candidates.append((key, entry))

        not_found = (
            sorted(req for req in explicit_ids if req not in matched)
            if explicit_ids is not None
            else []
        )

        if not do_apply:
            return {
                "origin": norm_origin,
                "dry_run": True,
                "requires_confirmation": True,
                "would_purge": [
                    {
                        "item_id": k,
                        "kind": e.get("kind"),
                        "archive_path": e.get("archive_path"),
                        "archive_size_bytes": e.get("archive_size_bytes", 0),
                    }
                    for k, e in candidates
                ],
                "blocked": blocked,
                "not_found": not_found,
            }

        purged: list[dict[str, Any]] = []
        for key, entry in candidates:
            archive_path = Path(str(entry.get("archive_path") or ""))
            existed = archive_path.is_file()
            if existed:
                ensure_within_dir(archive_root, archive_path, label="archive_path")
                archive_path.unlink(missing_ok=True)
            index["items"].pop(key, None)
            _append_audit(
                archive_root,
                {
                    "ts": now_iso,
                    "action": "purge",
                    "origin": norm_origin,
                    "item_id": key,
                    "kind": entry.get("kind"),
                    "original_path": entry.get("original_path"),
                    "archive_path": str(archive_path),
                    "archive_file_existed": existed,
                    "operator_surface": operator_surface,
                },
            )
            purged.append(
                {
                    "item_id": key,
                    "kind": entry.get("kind"),
                    "archive_path": str(archive_path),
                    "archive_file_existed": existed,
                }
            )

        _save_index(archive_root, index)

    return {
        "origin": norm_origin,
        "dry_run": False,
        "purged": purged,
        "blocked": blocked,
        "not_found": not_found,
    }


# ---------------------------------------------------------------------------
# Repository domain scanning & temp artifact archival
# ---------------------------------------------------------------------------


def _glob_matches_rel(rel_posix: str, pattern: str) -> bool:
    """Match a POSIX relative path against a glob pattern supporting `**`."""
    pat = pattern.strip().replace("\\", "/")
    if not pat:
        return False
    # Direct fnmatch
    if fnmatch.fnmatch(rel_posix, pat):
        return True
    # Support prefix/** matching both direct and nested descendants
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
            return True
    # Support **/middle/** or **/suffix
    if pat.startswith("**/"):
        tail = pat[3:]
        if _glob_matches_rel(rel_posix, tail):
            return True
    return False


def _collapse_repo_matches(repo_root: Path, matched_files: list[str], globs: list[str]) -> list[Path]:
    """Collapse matched files under directory-style temp globs into top-level artifact targets."""
    dir_targets: set[Path] = set()
    file_targets: set[Path] = set()

    for rel in sorted(matched_files):
        full = repo_root / Path(*rel.split("/"))
        parts = rel.split("/")
        collapsed_dir: Path | None = None

        for pat in globs:
            p = pat.strip().replace("\\", "/")
            if not _glob_matches_rel(rel, p):
                continue
            if p.endswith("/**"):
                prefix = p[:-3].rstrip("/")
                if not prefix.startswith("**") and "*" not in prefix:
                    # e.g. ".qa-artifacts/**" -> collapse to ".qa-artifacts/<child>" if nested, else file
                    prefix_parts = prefix.split("/")
                    if len(parts) > len(prefix_parts) + 1:
                        collapsed_dir = repo_root / Path(*parts[: len(prefix_parts) + 1])
                    elif len(parts) == len(prefix_parts) + 1 and (repo_root / Path(*parts)).is_dir():
                        collapsed_dir = repo_root / Path(*parts)
                    break
                if prefix.startswith("**/"):
                    # e.g. "**/*-briefs/**" -> collapse to the directory matching the tail segment
                    dir_glob = prefix[3:]
                    for idx in range(len(parts) - 1):
                        if fnmatch.fnmatch(parts[idx], dir_glob):
                            collapsed_dir = repo_root / Path(*parts[: idx + 1])
                            break
                    if collapsed_dir is not None:
                        break

        if collapsed_dir is not None and collapsed_dir.is_dir():
            dir_targets.add(collapsed_dir)
        else:
            file_targets.add(full)

    # Drop files already covered by a collapsed dir target
    final_targets: list[Path] = list(dir_targets)
    for ft in file_targets:
        if any(ft == dt or ft.is_relative_to(dt) for dt in dir_targets):
            continue
        final_targets.append(ft)

    final_targets.sort(key=lambda p: p.as_posix())
    return final_targets


def _is_path_git_tracked(rel_posix: str, is_dir: bool, tracked_files: set[str]) -> bool:
    if not is_dir:
        return rel_posix in tracked_files
    prefix = rel_posix.rstrip("/") + "/"
    return any(tf == rel_posix or tf.startswith(prefix) for tf in tracked_files)


def scan_repo_artifacts(
    repo_path: Path | str,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Scan a repository for tracked doc warnings (read-only) and untracked temp artifacts.

    Degrades to a read-only report when `repo_path` is not a Git repository or `git` is unavailable.
    """
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    repo_root = Path(repo_path).expanduser().resolve()
    retention = load_retention_config(home_override=home_override)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    pins_items = _load_pins(archive_root)["items"]
    _, run_refs = _scan_runs(home_override, norm_origin, retention, pins_items, now_ts)
    all_active_refs: set[Path] = set()
    for refs in run_refs.values():
        all_active_refs.update(refs)

    tracked_files = _git_tracked_files(repo_root)
    is_git = tracked_files is not None
    degraded = not is_git
    ws_key = _workspace_key(repo_root)

    tracked_globs = list(retention["repo_tracked_globs"])
    temp_globs = list(retention["repo_temp_globs"])
    temp_days = int(retention["repo_temp_days"])
    warn_days = int(retention["repo_tracked_warn_days"])

    matched_tracked_rels: list[str] = []
    matched_temp_rels: list[str] = []

    skip_dirs = {".git", "node_modules", ".venv", "__pycache__"}
    if repo_root.is_dir():
        for cur_root, dirs, files in os.walk(repo_root, followlinks=False):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            cur_p = Path(cur_root)
            for fname in files:
                fp = cur_p / fname
                try:
                    rel_posix = fp.relative_to(repo_root).as_posix()
                except ValueError:
                    continue
                if any(_glob_matches_rel(rel_posix, g) for g in tracked_globs):
                    matched_tracked_rels.append(rel_posix)
                if any(_glob_matches_rel(rel_posix, g) for g in temp_globs):
                    matched_temp_rels.append(rel_posix)

    tracked_warnings: list[dict[str, Any]] = []
    for rel in sorted(set(matched_tracked_rels)):
        fp = repo_root / Path(*rel.split("/"))
        size_bytes, mtime = _dir_size_and_mtime(fp)
        age_days = max(0.0, (now_ts - mtime) / 86400.0)
        is_tracked = bool(tracked_files is not None and rel in tracked_files)
        if age_days >= warn_days or is_tracked:
            tracked_warnings.append(
                {
                    "rel_path": rel,
                    "path": str(fp),
                    "size_bytes": size_bytes,
                    "age_days": round(age_days, 2),
                    "expired": age_days >= warn_days,
                    "git_tracked": is_tracked,
                    "read_only": True,
                    "blocked_reasons": [BLOCK_GIT_TRACKED] if is_tracked else ([BLOCK_NON_GIT_DEGRADED] if degraded else []),
                }
            )

    temp_targets = _collapse_repo_matches(repo_root, matched_temp_rels, temp_globs)
    temp_candidates: list[dict[str, Any]] = []
    for target in temp_targets:
        rel_posix = target.relative_to(repo_root).as_posix()
        item_id = f"repo_temp:{ws_key}:{rel_posix}"
        size_bytes, mtime = _dir_size_and_mtime(target)
        age_days = max(0.0, (now_ts - mtime) / 86400.0)
        expired = age_days >= temp_days
        blocked: list[str] = []

        if degraded:
            blocked.append(BLOCK_NON_GIT_DEGRADED)
        else:
            assert tracked_files is not None
            if _is_path_git_tracked(rel_posix, target.is_dir() and not target.is_symlink(), tracked_files):
                blocked.append(BLOCK_GIT_TRACKED)

        if _has_escaping_symlink(target, repo_root):
            blocked.append(BLOCK_UNSAFE_PATH)

        if BLOCK_UNSAFE_PATH not in blocked and _path_is_referenced(target, all_active_refs):
            blocked.append(BLOCK_REFERENCED_BY_ACTIVE_RUN)

        if _is_pinned(pins_items, item_id=item_id, raw_id=rel_posix):
            blocked.append(BLOCK_PINNED)

        temp_candidates.append(
            {
                "item_id": item_id,
                "id": rel_posix,
                "kind": "repo_temp",
                "origin": norm_origin,
                "workspace_key": ws_key,
                "repo_path": str(repo_root),
                "rel_path": rel_posix,
                "path": str(target),
                "size_bytes": size_bytes,
                "updated_ts": mtime,
                "updated_at": _utc_iso(mtime),
                "age_days": round(age_days, 2),
                "threshold_days": temp_days,
                "expired": expired,
                "blocked_reasons": blocked,
                "eligible": bool(not degraded and expired and not blocked),
            }
        )

    return {
        "origin": norm_origin,
        "repo_path": str(repo_root),
        "workspace_key": ws_key,
        "is_git": is_git,
        "degraded": degraded,
        "read_only": degraded,
        "tracked_warnings": tracked_warnings,
        "temp_candidates": temp_candidates,
        "eligible": [c for c in temp_candidates if c["eligible"]],
        "blocked": [c for c in temp_candidates if c["blocked_reasons"]],
    }


def archive_repo_temp(
    repo_path: Path | str,
    rel_paths: list[str] | None = None,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    apply: bool = True,
    operator_surface: str = "cli",
    now: float | None = None,
) -> dict[str, Any]:
    """Archive untracked temporary artifacts in a Git repository.

    Refuses all writes when the repository is non-Git / git is unavailable or when an artifact
    is Git-tracked, pinned, referenced by an active run, or has unsafe paths.
    """
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    now_iso = _utc_iso(now_ts)
    ym = _utc_now(now_ts).strftime("%Y-%m")
    archive_root = get_archive_dir(home_override, origin=norm_origin)

    scan = scan_repo_artifacts(repo_path, home_override=home_override, origin=norm_origin, now=now_ts)
    if scan["degraded"]:
        return {
            "origin": norm_origin,
            "repo_path": scan["repo_path"],
            "degraded": True,
            "read_only": True,
            "archived": [],
            "blocked": scan["blocked"],
            "not_found": [],
        }

    requested = (
        {p.strip().replace("\\", "/").strip("/") for p in rel_paths if isinstance(p, str) and p.strip()}
        if rel_paths is not None
        else None
    )

    selected: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    matched: set[str] = set()

    for cand in scan["temp_candidates"]:
        if requested is not None:
            if cand["rel_path"] not in requested and cand["item_id"] not in requested:
                continue
            matched.add(cand["rel_path"])
            matched.add(cand["item_id"])
            if cand["blocked_reasons"]:
                blocked.append(
                    {
                        "item_id": cand["item_id"],
                        "rel_path": cand["rel_path"],
                        "blocked_reasons": list(cand["blocked_reasons"]),
                    }
                )
            else:
                selected.append(cand)
        else:
            if cand["eligible"]:
                selected.append(cand)
            elif cand["blocked_reasons"]:
                blocked.append(
                    {
                        "item_id": cand["item_id"],
                        "rel_path": cand["rel_path"],
                        "blocked_reasons": list(cand["blocked_reasons"]),
                    }
                )

    not_found = (
        sorted(r for r in requested if r not in matched) if requested is not None else []
    )

    if not apply:
        return {
            "origin": norm_origin,
            "repo_path": scan["repo_path"],
            "degraded": False,
            "dry_run": True,
            "would_archive": selected,
            "blocked": blocked,
            "not_found": not_found,
        }

    archived: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    ws_key = scan["workspace_key"]

    with _archive_lock(archive_root):
        index = _load_index(archive_root, norm_origin)
        for cand in selected:
            src = Path(cand["path"])
            safe_name = _safe_archive_basename(cand["rel_path"])
            target_tar = ensure_within_dir(
                archive_root,
                archive_root / "repos" / ws_key / ym / f"{safe_name}.tar.gz",
                label="archive_tar",
            )
            arc_root_name = src.name
            try:
                tar_size = _pack_tar_gz_atomic(src, target_tar, arc_root_name)
                entry = {
                    "item_id": cand["item_id"],
                    "id": cand["rel_path"],
                    "kind": "repo_temp",
                    "origin": norm_origin,
                    "workspace_key": ws_key,
                    "repo_path": cand["repo_path"],
                    "rel_path": cand["rel_path"],
                    "original_path": str(src),
                    "archive_path": str(target_tar),
                    "arc_root_name": arc_root_name,
                    "original_size_bytes": int(cand["size_bytes"]),
                    "archive_size_bytes": tar_size,
                    "archived_at": now_iso,
                    "pinned": False,
                }
                index["items"][cand["item_id"]] = entry
                _save_index(archive_root, index)
            except Exception as exc:
                try:
                    target_tar.unlink(missing_ok=True)
                except OSError:
                    pass
                index["items"].pop(cand["item_id"], None)
                errors.append({"item_id": cand["item_id"], "error": str(exc)})
                continue

            if src.is_dir() and not src.is_symlink():
                shutil.rmtree(src)
            else:
                src.unlink(missing_ok=True)

            _append_audit(
                archive_root,
                {
                    "ts": now_iso,
                    "action": "archive",
                    "origin": norm_origin,
                    "item_id": cand["item_id"],
                    "kind": "repo_temp",
                    "original_path": str(src),
                    "archive_path": str(target_tar),
                    "archive_size_bytes": tar_size,
                    "operator_surface": operator_surface,
                },
            )
            archived.append(entry)

    return {
        "origin": norm_origin,
        "repo_path": scan["repo_path"],
        "degraded": False,
        "dry_run": False,
        "archived": archived,
        "blocked": blocked,
        "not_found": not_found,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Read-only preview extraction with 30-minute TTL cache
# ---------------------------------------------------------------------------


def _default_preview_root() -> Path:
    return Path(tempfile.gettempdir()) / "castrun-archive-preview"


def cleanup_stale_previews(
    *,
    preview_root: Path | str | None = None,
    ttl_seconds: int = 1800,
    now: float | None = None,
) -> dict[str, Any]:
    """Prune extracted archive preview directories untouched for longer than `ttl_seconds`."""
    root = Path(preview_root).expanduser().resolve() if preview_root is not None else _default_preview_root()
    now_ts = _now_ts(now)
    removed: list[str] = []
    kept: list[str] = []

    if not root.is_dir():
        return {"removed": removed, "kept": kept}

    for origin_dir in sorted(root.iterdir()):
        if not origin_dir.is_dir():
            continue
        for item_dir in sorted(origin_dir.iterdir()):
            if not item_dir.is_dir():
                continue
            meta = _read_json_dict(item_dir / ".preview-meta.json")
            last_ts: float | None = None
            if meta is not None:
                raw_ts = meta.get("last_accessed_ts")
                if isinstance(raw_ts, (int, float)):
                    last_ts = float(raw_ts)
                else:
                    last_ts = _parse_iso_ts(meta.get("last_accessed_at"))
            if last_ts is None:
                try:
                    last_ts = float(item_dir.stat().st_mtime)
                except OSError:
                    last_ts = 0.0

            if (now_ts - last_ts) > float(ttl_seconds):
                shutil.rmtree(item_dir, ignore_errors=True)
                removed.append(str(item_dir))
            else:
                kept.append(str(item_dir))

    return {"removed": removed, "kept": kept}


def extract_archive_preview(
    item_id: str,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    preview_root: Path | str | None = None,
    ttl_seconds: int = 1800,
    now: float | None = None,
) -> dict[str, Any]:
    """Extract an archived bundle into a cached temp preview dir keyed by `archived_at`."""
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    now_iso = _utc_iso(now_ts)
    archive_root = get_archive_dir(home_override, origin=norm_origin)
    base_preview = (
        Path(preview_root).expanduser().resolve() if preview_root is not None else _default_preview_root()
    )

    cleanup_stale_previews(preview_root=base_preview, ttl_seconds=ttl_seconds, now=now_ts)

    index = _load_index(archive_root, norm_origin)
    found = _find_index_entry(index["items"], item_id)
    if found is None:
        raise FileNotFoundError(f"Archived item not found: {item_id}")
    key, entry = found

    archive_path = Path(str(entry["archive_path"])).expanduser()
    ensure_within_dir(archive_root, archive_path, label="archive_path")
    if not archive_path.is_file():
        raise FileNotFoundError(f"Archive file missing on disk: {archive_path}")

    archived_at = str(entry.get("archived_at") or "")
    safe_preview_id = _safe_archive_basename(key)
    target_dir = ensure_within_dir(
        base_preview,
        base_preview / norm_origin / safe_preview_id,
        label="preview_dir",
    )
    meta_path = target_dir / ".preview-meta.json"

    if target_dir.is_dir():
        existing_meta = _read_json_dict(meta_path)
        if existing_meta is not None and existing_meta.get("archived_at") == archived_at:
            existing_meta["last_accessed_ts"] = now_ts
            existing_meta["last_accessed_at"] = now_iso
            atomic_write_json(meta_path, existing_meta)
            try:
                os.utime(target_dir, (now_ts, now_ts))
            except OSError:
                pass
            return {
                "item_id": key,
                "origin": norm_origin,
                "preview_dir": str(target_dir),
                "archived_at": archived_at,
                "cached": True,
            }
        shutil.rmtree(target_dir, ignore_errors=True)

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = target_dir.parent / f".{safe_preview_id}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    try:
        _safe_extract_tar(archive_path, staging)
        atomic_write_json(
            staging / ".preview-meta.json",
            {
                "item_id": key,
                "origin": norm_origin,
                "archived_at": archived_at,
                "extracted_at": now_iso,
                "last_accessed_ts": now_ts,
                "last_accessed_at": now_iso,
            },
        )
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        os.replace(staging, target_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    return {
        "item_id": key,
        "origin": norm_origin,
        "preview_dir": str(target_dir),
        "archived_at": archived_at,
        "cached": False,
    }


# ---------------------------------------------------------------------------
# Auto-archive with 6-hour cooldown (runtime runs & plans ONLY, never repos/purge)
# ---------------------------------------------------------------------------


def maybe_run_auto_archive(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    cooldown_seconds: int = 21600,
    now: float | None = None,
    operator_surface: str = "auto",
) -> dict[str, Any]:
    """Run auto-archive if enabled and outside cooldown.

    ONLY archives eligible runtime `runs` and `plans`; NEVER touches repo files and NEVER purges.
    """
    norm_origin = _resolve_origin_strict(origin)
    now_ts = _now_ts(now)
    now_iso = _utc_iso(now_ts)
    retention = load_retention_config(home_override=home_override)

    if not retention.get("auto_archive", False):
        return {"ran": False, "reason": "disabled", "origin": norm_origin}

    meta_path = get_archive_meta_path(home_override)
    archive_root = get_archive_dir(home_override, origin=norm_origin)

    with _archive_lock(archive_root):
        meta = _read_json_dict(meta_path) or {"schema_version": 1, "origins": {}}
        origins_meta = meta.get("origins")
        if not isinstance(origins_meta, dict):
            origins_meta = {}
            meta["origins"] = origins_meta

        origin_rec = origins_meta.get(norm_origin)
        last_ts: float | None = None
        if isinstance(origin_rec, dict) and isinstance(origin_rec.get("last_auto_archive_ts"), (int, float)):
            last_ts = float(origin_rec["last_auto_archive_ts"])

        if last_ts is not None and (now_ts - last_ts) < float(cooldown_seconds):
            remaining = max(0.0, float(cooldown_seconds) - (now_ts - last_ts))
            return {
                "ran": False,
                "reason": "cooldown",
                "origin": norm_origin,
                "next_eligible_in_seconds": round(remaining, 2),
            }

        res = archive_items(
            ids=None,
            home_override=home_override,
            origin=norm_origin,
            domains=("runs", "plans"),
            apply=True,
            operator_surface=operator_surface,
            now=now_ts,
        )

        origins_meta[norm_origin] = {
            "last_auto_archive_ts": now_ts,
            "last_auto_archive_at": now_iso,
            "archived_count": len(res.get("archived") or []),
            "blocked_count": len(res.get("blocked") or []),
        }
        meta["schema_version"] = 1
        meta["last_auto_archive_ts"] = now_ts
        meta["last_auto_archive_at"] = now_iso
        atomic_write_json(meta_path, meta)

        return {
            "ran": True,
            "origin": norm_origin,
            "ran_at": now_iso,
            "archived": res.get("archived") or [],
            "blocked": res.get("blocked") or [],
            "errors": res.get("errors") or [],
        }


__all__ = [
    "BLOCK_ACTIVE_STATUS",
    "BLOCK_GIT_TRACKED",
    "BLOCK_NON_GIT_DEGRADED",
    "BLOCK_PINNED",
    "BLOCK_REFERENCED_BY_ACTIVE_RUN",
    "BLOCK_UNCLEANED_WORKTREE",
    "BLOCK_UNSAFE_PATH",
    "BLOCK_WITHIN_RECENT_QUOTA",
    "archive_items",
    "archive_repo_temp",
    "cleanup_stale_previews",
    "extract_archive_preview",
    "get_archive_summary",
    "list_archived",
    "list_pins",
    "load_retention_config",
    "maybe_run_auto_archive",
    "purge_items",
    "restore_item",
    "scan_archive",
    "scan_repo_artifacts",
    "set_pin",
]
