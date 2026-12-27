"""Cross-process workspace write locking and active conflict detection.

Pure stdlib, cross-platform (macOS/Linux/Windows) concurrency guard preventing
multiple ``castrun`` processes from concurrently mutating the same repository
in ``direct`` isolation mode.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import platform_utils
from .config import DEFAULT_CONFIG, get_runs_dir, get_runtime_dir, load_config
from .models import PlanSpec, RouteDecision, RunManifest
from .workspace import resolve_target

ACTIVE_RUN_STATUSES: tuple[str, ...] = ("queued", "running")
_LOCK_RETRY_ATTEMPTS = 4  # 1 initial attempt + up to 3 retries after stale/corrupt cleanup


@dataclass
class WorkspaceConflict:
    """Description of an active conflicting run targeting a writable repository."""

    repo_path: str
    run_id: str
    run_name: str
    origin: str
    pid: int | None
    source: str = "lock"  # "lock" | "manifest"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class WorkspaceConflictError(RuntimeError):
    """Raised when acquiring a direct-write workspace lock hits an active conflict."""

    def __init__(
        self,
        conflicts: Sequence[WorkspaceConflict],
        message: str | None = None,
    ) -> None:
        self.conflicts: list[WorkspaceConflict] = list(conflicts)
        if message is None:
            summary = "; ".join(
                f"{c.repo_path} held by run '{c.run_id}'"
                + (f" ({c.run_name})" if c.run_name else "")
                + (f" [origin={c.origin}]" if c.origin else "")
                + (f" pid={c.pid}" if c.pid is not None else "")
                + f" via {c.source}"
                for c in self.conflicts
            )
            message = f"Workspace direct-write conflict: {summary}" if summary else "Workspace direct-write conflict"
        super().__init__(message)


def canonical_repo_path(path: Path | str) -> str:
    """Resolve *path* to its canonical real absolute path string."""
    raw = str(path).strip()
    if not raw:
        return ""
    expanded = Path(raw).expanduser()
    try:
        return str(expanded.resolve())
    except OSError:
        return os.path.realpath(os.path.abspath(str(expanded)))


def _repo_path_key(canonical_path: str) -> str:
    """Return a platform-normalized comparison key (case-insensitive on Windows)."""
    return os.path.normcase(canonical_path)


def get_workspace_locks_dir(home_override: Path | str | None = None) -> Path:
    """Return ``<runtime>/workspace-locks`` without creating it."""
    return get_runtime_dir(home_override) / "workspace-locks"


def lock_file_path(
    repo_path: Path | str,
    *,
    home_override: Path | str | None = None,
) -> Path:
    """Compute the deterministic lock file path for *repo_path*."""
    canon = canonical_repo_path(repo_path)
    digest = hashlib.sha256(_repo_path_key(canon).encode("utf-8")).hexdigest()[:16]
    return get_workspace_locks_dir(home_override) / f"{digest}.json"


def _parse_pid(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _looks_like_path(identifier: str) -> bool:
    s = str(identifier).strip()
    if not s:
        return False
    return (
        Path(s).is_absolute()
        or s.startswith(("~", "./", "../", ".\\", "..\\"))
        or "/" in s
        or "\\" in s
    )


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _atomic_replace_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically replace *path* with JSON content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.{time.monotonic_ns()}.tmp"
    )
    try:
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except Exception:
        _safe_unlink(tmp_path)
        raise


def _read_lock_file(path: Path, *, retry_empty: bool = False) -> tuple[dict[str, Any] | None, bool]:
    """Read and parse a JSON lock file.

    Returns ``(payload_or_none, exists)`` where ``exists=False`` means the file
    no longer exists on disk and ``(None, True)`` means the file exists but is
    empty, unreadable, or malformed JSON.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True

    if retry_empty and not raw.strip():
        # Brief grace period in case another process just created the file with
        # O_CREAT|O_EXCL and is still flushing its JSON payload.
        time.sleep(0.01)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None, False
        except OSError:
            return None, True

    if not raw.strip():
        return None, True

    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None, True

    return (data, True) if isinstance(data, dict) else (None, True)


def _read_pid_file(path: Path) -> int | None:
    if not path.is_file():
        return None
    try:
        return _parse_pid(path.read_text(encoding="utf-8").strip())
    except OSError:
        return None


def _resolve_role_cfg(role_name: str | None, config: dict[str, Any]) -> dict[str, Any]:
    if not role_name:
        return {}
    roles_cfg = config.get("roles")
    if isinstance(roles_cfg, dict):
        entry = roles_cfg.get(role_name)
        return entry if isinstance(entry, dict) else {}
    default_entry = DEFAULT_CONFIG.get("roles", {}).get(role_name)
    return default_entry if isinstance(default_entry, dict) else {}


def _resolve_task_write_repo_paths(
    workspace: str,
    task_write_repos: Sequence[str],
    route: RouteDecision | None,
    config: dict[str, Any],
) -> list[str]:
    """Resolve canonical writable repository paths for a single direct-write task."""
    ws_info = None
    for candidate in (workspace, route.workspace_path if route else ""):
        cand = str(candidate or "").strip()
        if not cand:
            continue
        try:
            ws_info = resolve_target(cand, config)
            break
        except Exception:
            continue

    identifiers: list[str] = []
    if route is not None and route.write_repos:
        identifiers = [str(x).strip() for x in route.write_repos if str(x).strip()]
    elif task_write_repos:
        identifiers = [str(x).strip() for x in task_write_repos if str(x).strip()]

    resolved: list[str] = []
    if ws_info is not None:
        by_name = {r.name: r.path for r in ws_info.repos}
        by_key = {_repo_path_key(canonical_repo_path(r.path)): r.path for r in ws_info.repos}
        if identifiers:
            for ident in identifiers:
                if ident in by_name:
                    resolved.append(canonical_repo_path(by_name[ident]))
                    continue
                ident_canon = canonical_repo_path(ident)
                ident_key = _repo_path_key(ident_canon)
                if ident_key in by_key:
                    resolved.append(canonical_repo_path(by_key[ident_key]))
                    continue
                matched_base = next(
                    (r.path for r in ws_info.repos if Path(r.path).name == ident),
                    None,
                )
                if matched_base is not None:
                    resolved.append(canonical_repo_path(matched_base))
                    continue
                if _looks_like_path(ident):
                    resolved.append(ident_canon)
        else:
            for repo in ws_info.repos:
                canon = canonical_repo_path(repo.path)
                if canon:
                    resolved.append(canon)
    else:
        for ident in identifiers:
            if _looks_like_path(ident):
                canon = canonical_repo_path(ident)
                if canon:
                    resolved.append(canon)

    if not resolved:
        fallback_candidates: list[str] = []
        if route is not None:
            if route.primary_repo:
                fallback_candidates.append(route.primary_repo)
            elif route.workspace_path and not route.workspace_path.endswith(".code-workspace"):
                fallback_candidates.append(route.workspace_path)
        elif workspace and _looks_like_path(workspace) and not workspace.endswith(".code-workspace"):
            fallback_candidates.append(workspace)
        for fb in fallback_candidates:
            canon = canonical_repo_path(fb)
            if canon:
                resolved.append(canon)
                break

    return resolved


def collect_direct_write_repos(
    plan: PlanSpec,
    routes: Sequence[RouteDecision] | None = None,
    config: dict[str, Any] | None = None,
    *,
    task_ids: Iterable[str] | None = None,
) -> list[str]:
    """Collect deduplicated canonical paths of repos written in ``direct`` mode.

    Tasks that are ``read_only`` (directly or via role preset) or whose effective
    isolation is not ``"direct"`` (e.g. ``"worktree"``) are excluded completely.
    """
    cfg = config if isinstance(config, dict) else DEFAULT_CONFIG
    route_by_id: dict[str, RouteDecision] = {r.task_id: r for r in (routes or ())}
    allowed_ids = set(task_ids) if task_ids is not None else None
    default_single_iso = str(cfg.get("default_single_isolation") or "direct").strip().lower()

    collected: dict[str, str] = {}
    for task in plan.tasks:
        if allowed_ids is not None and task.id not in allowed_ids:
            continue

        route = route_by_id.get(task.id)
        role_name = (route.role if route and route.role else task.role) or None
        role_cfg = _resolve_role_cfg(role_name, cfg)

        effective_read_only = bool(task.read_only) or bool(role_cfg.get("read_only", False))
        if effective_read_only:
            continue

        if route is not None and route.isolation:
            effective_iso = str(route.isolation).strip().lower()
        elif task.isolation:
            effective_iso = str(task.isolation).strip().lower()
        elif role_cfg.get("isolation"):
            effective_iso = str(role_cfg["isolation"]).strip().lower()
        else:
            effective_iso = default_single_iso

        if effective_iso != "direct":
            continue

        for repo_path in _resolve_task_write_repo_paths(
            task.workspace,
            task.write_repos,
            route,
            cfg,
        ):
            if not repo_path:
                continue
            key = _repo_path_key(repo_path)
            collected.setdefault(key, repo_path)

    return [collected[k] for k in sorted(collected)]


def _normalize_target_repos(repo_paths: Iterable[Path | str]) -> dict[str, str]:
    targets: dict[str, str] = {}
    for raw in repo_paths:
        canon = canonical_repo_path(raw)
        if not canon:
            continue
        key = _repo_path_key(canon)
        targets.setdefault(key, canon)
    return targets


def _find_lock_conflicts(
    target_map: dict[str, str],
    *,
    home_override: Path | str | None,
    exclude_run_id: str | None,
    seen: set[tuple[str, str]],
) -> list[WorkspaceConflict]:
    locks_dir = get_workspace_locks_dir(home_override)
    if not locks_dir.is_dir():
        return []

    conflicts: list[WorkspaceConflict] = []
    for lock_file in sorted(locks_dir.glob("*.json")):
        data, exists = _read_lock_file(lock_file, retry_empty=False)
        if not exists or data is None:
            continue

        raw_repo = str(data.get("repo_path") or "").strip()
        if not raw_repo:
            continue
        lock_repo = canonical_repo_path(raw_repo)
        lock_key = _repo_path_key(lock_repo)
        if lock_key not in target_map:
            continue

        run_id = str(data.get("run_id") or "").strip()
        if exclude_run_id and run_id == exclude_run_id:
            continue

        pid = _parse_pid(data.get("pid"))
        if pid is None or not platform_utils.pid_alive(pid):
            continue

        dedup_key = (lock_key, run_id)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        conflicts.append(
            WorkspaceConflict(
                repo_path=target_map[lock_key],
                run_id=run_id or "unknown",
                run_name=str(data.get("run_name") or ""),
                origin=str(data.get("origin") or ""),
                pid=pid,
                source="lock",
            )
        )
    return conflicts


def _find_manifest_conflicts(
    target_map: dict[str, str],
    *,
    home_override: Path | str | None,
    exclude_run_id: str | None,
    seen: set[tuple[str, str]],
) -> list[WorkspaceConflict]:
    runs_root = get_runs_dir(home_override)
    if not runs_root.is_dir():
        return []

    conflicts: list[WorkspaceConflict] = []
    origin_configs: dict[str, dict[str, Any]] = {}

    try:
        origin_dirs = sorted(d for d in runs_root.iterdir() if d.is_dir())
    except OSError:
        return []

    for origin_dir in origin_dirs:
        try:
            run_dirs = sorted(d for d in origin_dir.iterdir() if d.is_dir())
        except OSError:
            continue

        for run_dir in run_dirs:
            if exclude_run_id and run_dir.name == exclude_run_id:
                continue

            manifest_path = run_dir / "manifest.json"
            if not manifest_path.is_file():
                continue

            pid = _read_pid_file(run_dir / "runner.pid")
            pid_is_live = pid is not None and platform_utils.pid_alive(pid)

            try:
                raw_text = manifest_path.read_text(encoding="utf-8")
                if not pid_is_live and "needs_input" not in raw_text:
                    continue
                raw = json.loads(raw_text)
                if not isinstance(raw, dict):
                    continue
                raw_status = str(raw.get("status") or "").strip()
                raw_results = raw.get("results")
                has_task_needs_input = isinstance(raw_results, dict) and any(
                    isinstance(v, dict) and str(v.get("status") or "").strip() == "needs_input"
                    for v in raw_results.values()
                )
                is_needs_input = raw_status == "needs_input" or has_task_needs_input
                is_active_live = pid_is_live and raw_status in ACTIVE_RUN_STATUSES
                if not is_active_live and not is_needs_input:
                    continue
                manifest = RunManifest.from_dict(raw)
            except Exception:
                continue

            if exclude_run_id and manifest.run_id == exclude_run_id:
                continue

            origin_name = (manifest.origin or origin_dir.name).strip()
            if origin_name not in origin_configs:
                try:
                    origin_configs[origin_name] = load_config(home_override, origin=origin_name or None)
                except Exception:
                    origin_configs[origin_name] = DEFAULT_CONFIG

            scope_task_ids: set[str] | None = None
            if not is_active_live:
                needs_input_tids = {
                    tid for tid, res in manifest.results.items() if res.status == "needs_input"
                }
                if needs_input_tids:
                    scope_task_ids = needs_input_tids
                else:
                    terminal_statuses = {
                        "completed",
                        "failed",
                        "verify_failed",
                        "skipped",
                        "cancelled",
                    }
                    scope_task_ids = {
                        t.id
                        for t in manifest.plan.tasks
                        if manifest.results.get(t.id) is None
                        or manifest.results[t.id].status not in terminal_statuses
                    }

            direct_repos = collect_direct_write_repos(
                manifest.plan,
                manifest.routes,
                origin_configs[origin_name],
                task_ids=scope_task_ids,
            )
            conflict_pid = pid if pid_is_live else None
            for repo_path in direct_repos:
                rkey = _repo_path_key(repo_path)
                if rkey not in target_map:
                    continue
                dedup_key = (rkey, manifest.run_id)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                conflicts.append(
                    WorkspaceConflict(
                        repo_path=target_map[rkey],
                        run_id=manifest.run_id,
                        run_name=manifest.run_name,
                        origin=origin_name,
                        pid=conflict_pid,
                        source="manifest",
                    )
                )

    return conflicts


def find_active_workspace_conflicts(
    repo_paths: Iterable[Path | str],
    *,
    home_override: Path | str | None = None,
    exclude_run_id: str | None = None,
) -> list[WorkspaceConflict]:
    """Detect active conflicting runs for *repo_paths*.

    1. Checks live lock files under ``<runtime>/workspace-locks/*.json`` first.
    2. Falls back to scanning ``<home>/runs/*/*/manifest.json`` across all origin
       buckets for active (``queued``/``running``) runs with a live ``runner.pid``
       whose plan writes to any target repo in ``direct`` mode.
    3. Deduplicates results by ``(repo_path, run_id)``.
    """
    target_map = _normalize_target_repos(repo_paths)
    if not target_map:
        return []

    seen: set[tuple[str, str]] = set()
    conflicts = _find_lock_conflicts(
        target_map,
        home_override=home_override,
        exclude_run_id=exclude_run_id,
        seen=seen,
    )
    conflicts.extend(
        _find_manifest_conflicts(
            target_map,
            home_override=home_override,
            exclude_run_id=exclude_run_id,
            seen=seen,
        )
    )
    return conflicts


class WorkspaceRunLock:
    """Cross-platform atomic workspace lock context manager using ``O_CREAT | O_EXCL``.

    Locks are acquired in canonical sorted order across repositories to prevent
    multi-repo deadlocks. Any conflict mid-acquisition triggers immediate rollback
    of already-acquired locks before raising :class:`WorkspaceConflictError`.
    """

    def __init__(
        self,
        repo_paths: Iterable[Path | str],
        *,
        run_id: str,
        run_name: str = "",
        origin: str = "",
        home_override: Path | str | None = None,
        pid: int | None = None,
    ) -> None:
        normalized = _normalize_target_repos(repo_paths)
        self.repo_paths: list[str] = [normalized[k] for k in sorted(normalized)]
        self.run_id = str(run_id).strip()
        self.run_name = str(run_name or "")
        self.origin = str(origin or "")
        self.home_override = home_override
        self.pid = int(pid) if pid is not None else os.getpid()
        self._acquired: list[tuple[str, Path]] = []

    @property
    def lock_paths(self) -> list[Path]:
        """Return currently held lock file paths."""
        return [lp for _, lp in self._acquired]

    def _build_payload(self, repo_path: str) -> dict[str, Any]:
        return {
            "repo_path": repo_path,
            "run_id": self.run_id,
            "run_name": self.run_name,
            "origin": self.origin,
            "pid": self.pid,
            "started_at": time.time(),
            "started_at_iso": _utc_now_iso(),
        }

    def _acquire_single(self, repo_path: str) -> Path:
        lock_path = lock_file_path(repo_path, home_override=self.home_override)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._build_payload(repo_path)
        encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC

        for _ in range(_LOCK_RETRY_ATTEMPTS):
            try:
                fd = os.open(str(lock_path), flags, 0o600)
            except FileExistsError:
                existing, exists = _read_lock_file(lock_path, retry_empty=True)
                if not exists:
                    continue
                if existing is None:
                    _safe_unlink(lock_path)
                    continue

                existing_run_id = str(existing.get("run_id") or "").strip()
                existing_pid = _parse_pid(existing.get("pid"))

                if existing_run_id and self.run_id and existing_run_id == self.run_id:
                    _atomic_replace_json(lock_path, payload)
                    return lock_path

                if existing_pid is not None and platform_utils.pid_alive(existing_pid):
                    conflict = WorkspaceConflict(
                        repo_path=canonical_repo_path(existing.get("repo_path") or repo_path),
                        run_id=existing_run_id or "unknown",
                        run_name=str(existing.get("run_name") or ""),
                        origin=str(existing.get("origin") or ""),
                        pid=existing_pid,
                        source="lock",
                    )
                    raise WorkspaceConflictError([conflict])

                # Dead PID or missing PID -> zombie lock; remove and retry.
                _safe_unlink(lock_path)
                continue
            else:
                fd_owned = True
                try:
                    fh = os.fdopen(fd, "w", encoding="utf-8")
                    fd_owned = False
                    with fh:
                        fh.write(encoded)
                        fh.flush()
                except Exception:
                    if fd_owned:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    _safe_unlink(lock_path)
                    raise
                return lock_path

        existing, _ = _read_lock_file(lock_path, retry_empty=False)
        conflict = WorkspaceConflict(
            repo_path=repo_path,
            run_id=str((existing or {}).get("run_id") or "unknown"),
            run_name=str((existing or {}).get("run_name") or ""),
            origin=str((existing or {}).get("origin") or ""),
            pid=_parse_pid((existing or {}).get("pid")),
            source="lock",
        )
        raise WorkspaceConflictError([conflict])

    def acquire(self) -> WorkspaceRunLock:
        """Acquire locks for all configured repositories in deterministic sorted order."""
        if not self.repo_paths:
            return self

        for repo_path in self.repo_paths:
            try:
                lock_path = self._acquire_single(repo_path)
                self._acquired.append((repo_path, lock_path))
            except Exception:
                self.release()
                raise

        target_map = {_repo_path_key(rp): rp for rp in self.repo_paths}
        manifest_conflicts = _find_manifest_conflicts(
            target_map,
            home_override=self.home_override,
            exclude_run_id=self.run_id or None,
            seen=set(),
        )
        if manifest_conflicts:
            self.release()
            raise WorkspaceConflictError(manifest_conflicts)

        return self

    def release(self) -> None:
        """Release acquired locks after verifying each still belongs to ``(run_id, pid)``."""
        held = list(reversed(self._acquired))
        self._acquired.clear()

        for _, lock_path in held:
            data, exists = _read_lock_file(lock_path, retry_empty=False)
            if not exists or data is None:
                continue
            owner_run_id = str(data.get("run_id") or "").strip()
            owner_pid = _parse_pid(data.get("pid"))
            if owner_run_id == self.run_id and owner_pid == self.pid:
                _safe_unlink(lock_path)

    def __enter__(self) -> WorkspaceRunLock:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
