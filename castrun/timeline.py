"""Real-time event timeline parsing, run listing, artifact loading, and process termination."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from . import platform_utils, security
from .config import load_config, parse_jsonc
from .i18n import get_runtime_lang, normalize_lang, t, use_lang
from .models import RunManifest, TaskResult
from .origin import resolve_origin
from .store import RunStore
from .usage import summarize_run_usage

_ACTIVE_RUN_STATUSES = frozenset({"queued", "running", "pending"})


def _norm_path(raw: str) -> str:
    try:
        return str(Path(raw).expanduser().resolve())
    except Exception:
        return os.path.normpath(os.path.expanduser(raw))


def _normalize_workspace_input(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    if val.lower().startswith("file://"):
        parsed = urlparse(val)
        path_part = unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            path_part = f"//{parsed.netloc}{path_part}"
        val = path_part or val
    return _norm_path(val)


def read_code_workspace_folders(ws_path: Path | str) -> list[str]:
    """Read and normalize folder paths declared in a .code-workspace file."""
    ws_file = Path(_normalize_workspace_input(str(ws_path))) if isinstance(ws_path, str) else ws_path
    if not str(ws_file).endswith(".code-workspace") or not ws_file.is_file():
        return []
    try:
        data = parse_jsonc(ws_file.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    folders = data.get("folders", []) if isinstance(data, dict) else []
    if not isinstance(folders, list):
        return []
    resolved: list[str] = []
    for item in folders:
        if not isinstance(item, dict):
            continue
        fp = str(item.get("path") or "").strip()
        if not fp:
            continue
        p = Path(fp).expanduser()
        if not p.is_absolute():
            p = ws_file.parent / p
        resolved.append(_norm_path(str(p)))
    return resolved


def _build_workspace_index(
    config: dict[str, Any],
) -> tuple[dict[str, str], dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """Build lightweight project lookup tables from config without spawning subprocesses."""
    alias_to_path: dict[str, str] = {}
    ws_path_to_alias: dict[str, tuple[str, str]] = {}
    folder_to_alias: dict[str, tuple[str, str]] = {}

    raw_workspaces = config.get("workspaces") or {}
    if not isinstance(raw_workspaces, dict):
        return alias_to_path, ws_path_to_alias, folder_to_alias

    for alias, entry in raw_workspaces.items():
        raw_path = entry.get("path") if isinstance(entry, dict) else entry
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        norm_ws = _norm_path(raw_path.strip())
        alias_str = str(alias)
        alias_to_path[alias_str] = norm_ws
        ws_path_to_alias[norm_ws] = (alias_str, norm_ws)

        ws_file = Path(norm_ws)
        if norm_ws.endswith(".code-workspace") and ws_file.is_file():
            for folder_norm in read_code_workspace_folders(ws_file):
                folder_to_alias[folder_norm] = (alias_str, norm_ws)
        else:
            folder_to_alias[norm_ws] = (alias_str, norm_ws)

    return alias_to_path, ws_path_to_alias, folder_to_alias


def resolve_workspace_filter(
    workspace_file: str | None = None,
    workspace_folders: list[str] | tuple[str, ...] | None = None,
    config: dict[str, Any] | None = None,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Resolve active workspace context into project keys, paths, and display label."""
    if config is None:
        try:
            cfg = load_config(home_override, origin=resolve_origin(origin))
        except Exception:
            cfg = {}
    else:
        cfg = config

    alias_to_path, ws_path_to_alias, folder_to_alias = _build_workspace_index(cfg)

    matched_keys: list[str] = []
    matched_paths: list[str] = []
    seen_keys: set[str] = set()
    seen_paths: set[str] = set()
    file_label: str | None = None
    folder_labels: list[str] = []

    def _add_key(key: str) -> None:
        if key and key not in seen_keys:
            seen_keys.add(key)
            matched_keys.append(key)

    def _add_path(path: str) -> None:
        if path and path not in seen_paths:
            seen_paths.add(path)
            matched_paths.append(path)

    def _add_alias_hit(alias: str, ws_path: str) -> None:
        _add_key(f"ws:{alias}")
        _add_path(ws_path)
        for folder, (f_alias, _) in folder_to_alias.items():
            if f_alias == alias:
                _add_path(folder)

    raw_ws_file = str(workspace_file).strip() if isinstance(workspace_file, str) else ""
    if raw_ws_file:
        if raw_ws_file in alias_to_path:
            ws_path = alias_to_path[raw_ws_file]
            _add_alias_hit(raw_ws_file, ws_path)
            file_label = raw_ws_file
        else:
            norm_ws = _normalize_workspace_input(raw_ws_file)
            if norm_ws:
                _add_path(norm_ws)
                if norm_ws in ws_path_to_alias:
                    alias, ws_path = ws_path_to_alias[norm_ws]
                    _add_alias_hit(alias, ws_path)
                    file_label = alias
                elif not norm_ws.endswith(".code-workspace"):
                    hit = _match_folder_prefix(norm_ws, folder_to_alias)
                    if hit:
                        alias, ws_path = hit
                        _add_alias_hit(alias, ws_path)
                        file_label = alias
                    else:
                        _add_key(norm_ws)
                        file_label = Path(norm_ws).name or norm_ws
                else:
                    _add_key(norm_ws)
                    file_label = Path(norm_ws).stem or norm_ws
                    for folder in read_code_workspace_folders(norm_ws):
                        _add_path(folder)
                        hit = _match_folder_prefix(folder, folder_to_alias)
                        if hit:
                            alias, ws_path = hit
                            _add_alias_hit(alias, ws_path)

    if isinstance(workspace_folders, str):
        raw_folders: list[str] = [workspace_folders]
    elif isinstance(workspace_folders, (list, tuple)):
        raw_folders = [str(item) for item in workspace_folders if isinstance(item, str)]
    else:
        raw_folders = []

    for raw_folder in raw_folders:
        norm_f = _normalize_workspace_input(raw_folder)
        if not norm_f:
            continue
        _add_path(norm_f)
        if norm_f in ws_path_to_alias:
            alias, ws_path = ws_path_to_alias[norm_f]
            _add_alias_hit(alias, ws_path)
            folder_labels.append(alias)
        else:
            hit = _match_folder_prefix(norm_f, folder_to_alias)
            if hit:
                alias, ws_path = hit
                _add_alias_hit(alias, ws_path)
                folder_labels.append(alias)
            else:
                _add_key(norm_f)
                folder_labels.append(Path(norm_f).name or norm_f)

    workspace_label: str | None = file_label
    if not workspace_label and folder_labels:
        uniq_labels = list(dict.fromkeys(lbl for lbl in folder_labels if lbl))
        if len(uniq_labels) == 1:
            workspace_label = uniq_labels[0]
        elif uniq_labels:
            workspace_label = f"{uniq_labels[0]} (+{len(uniq_labels) - 1})"

    return {
        "matched_project_keys": matched_keys,
        "matched_paths": matched_paths,
        "workspace_label": workspace_label,
    }


def _match_folder_prefix(
    norm_candidate: str,
    folder_to_alias: dict[str, tuple[str, str]],
) -> tuple[str, str] | None:
    if norm_candidate in folder_to_alias:
        return folder_to_alias[norm_candidate]
    best_len = -1
    best_hit: tuple[str, str] | None = None
    for folder, hit in folder_to_alias.items():
        prefix = folder.rstrip("/") + "/"
        if norm_candidate.startswith(prefix) and len(folder) > best_len:
            best_len = len(folder)
            best_hit = hit
    return best_hit


def _resolve_run_project(
    manifest: RunManifest,
    alias_to_path: dict[str, str],
    ws_path_to_alias: dict[str, tuple[str, str]],
    folder_to_alias: dict[str, tuple[str, str]],
) -> dict[str, Any]:
    """Resolve owning main-agent project metadata for grouping in UI."""
    repos = sorted({w for r in manifest.routes for w in (r.write_repos or []) if w})

    # 1. Task workspace matches configured alias
    for task in manifest.plan.tasks:
        ws = (task.workspace or "").strip()
        if ws and ws in alias_to_path:
            return {
                "project_key": f"ws:{ws}",
                "project_label": ws,
                "project_path": alias_to_path[ws],
                "repos": repos,
            }

    # 2. Route workspace_path matches configured workspace path
    for r in manifest.routes:
        wp = (r.workspace_path or "").strip()
        if wp:
            norm_wp = _norm_path(wp)
            if norm_wp in ws_path_to_alias:
                alias, ws_path = ws_path_to_alias[norm_wp]
                return {
                    "project_key": f"ws:{alias}",
                    "project_label": alias,
                    "project_path": ws_path,
                    "repos": repos,
                }

    # 3. Route workspace_path or primary_repo matches folder inside configured .code-workspace
    for r in manifest.routes:
        for cand in (r.workspace_path, r.primary_repo):
            c = (cand or "").strip()
            if not c:
                continue
            hit = _match_folder_prefix(_norm_path(c), folder_to_alias)
            if hit:
                alias, ws_path = hit
                return {
                    "project_key": f"ws:{alias}",
                    "project_label": alias,
                    "project_path": ws_path,
                    "repos": repos,
                }

    # 4. Route workspace_path is an unconfigured .code-workspace file
    for r in manifest.routes:
        wp = (r.workspace_path or "").strip()
        if wp and wp.endswith(".code-workspace"):
            norm_wp = _norm_path(wp)
            return {
                "project_key": norm_wp,
                "project_label": Path(norm_wp).stem or norm_wp,
                "project_path": norm_wp,
                "repos": repos,
            }

    # 5. Fallback to workspace_path / primary_repo / task.workspace
    candidates = [
        *(r.workspace_path for r in manifest.routes),
        *(r.primary_repo for r in manifest.routes),
        *(t.workspace for t in manifest.plan.tasks),
    ]
    for raw in candidates:
        val = (raw or "").strip()
        if not val:
            continue
        if "/" in val or "\\" in val or val.startswith("~"):
            norm = _norm_path(val)
            return {
                "project_key": norm,
                "project_label": Path(norm).name or norm,
                "project_path": norm,
                "repos": repos,
            }
        return {
            "project_key": f"ws:{val}",
            "project_label": val,
            "project_path": "",
            "repos": repos,
        }

    return {
        "project_key": "unknown",
        "project_label": t("timeline.unclassified_project"),
        "project_label_key": "unclassified_project",
        "project_path": "",
        "repos": repos,
    }


def _is_pid_alive(pid: int | None) -> bool:
    if pid is None:
        return False
    return platform_utils.pid_alive(pid)


def _parse_timestamp(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    return ts if ts > 0 else None


def _compute_live_elapsed(
    started_at: Any,
    live: dict[str, Any] | None,
    task_dir: Path | str | None,
    *,
    now: float,
    runner_dead: bool = False,
) -> float | None:
    """Compute live elapsed seconds for an active task.

    When ``runner_dead`` is True (runner.pid exists and the process is no longer
    alive), freeze the end timestamp at the latest known activity timestamp
    (``started_at``, ``live.updated_at``, or task log mtimes) capped at ``now``.
    When ``runner_dead`` is False, preserve the standard ``now - started_at``
    calculation for compatibility with live runners and fixtures without a PID.
    """
    start_ts = _parse_timestamp(started_at)
    if start_ts is None:
        return None

    now_ts = float(now)
    if not runner_dead:
        return round(max(0.0, now_ts - start_ts), 1)

    candidates: list[float] = [start_ts]
    if isinstance(live, dict):
        updated_ts = _parse_timestamp(live.get("updated_at"))
        if updated_ts is not None:
            candidates.append(updated_ts)

    tdir = Path(task_dir) if task_dir is not None else None
    if tdir is not None and tdir.is_dir():
        activity_files: list[Path] = []
        status_file = tdir / "status.json"
        if status_file.is_file():
            activity_files.append(status_file)
        activity_files.extend(tdir.glob("events*.jsonl"))
        activity_files.extend(tdir.glob("stderr*.log"))
        for fpath in activity_files:
            try:
                mtime = fpath.stat().st_mtime
            except OSError:
                continue
            if mtime > 0:
                candidates.append(mtime)

    frozen_end = min(now_ts, max(candidates))
    return round(max(0.0, frozen_end - start_ts), 1)


def _resolve_task_role(route: Any, task: Any, roles_cfg: dict[str, Any] | None) -> tuple[Any, Any]:
    """Match get_run_live_detail: route role, else task role; label falls back to roles config."""
    role = (route.role if route else None) or task.role or None
    if isinstance(role, str):
        role = role.strip() or None
    role_label = (route.role_label if route else None) or None
    if isinstance(role_label, str):
        role_label = role_label.strip() or None
    if role and not role_label:
        cfg_role = (roles_cfg or {}).get(role)
        if isinstance(cfg_role, dict):
            role_label = str(cfg_role.get("label") or "").strip() or None
    return role, role_label


def _latest_active_event(task_dir: Path) -> tuple[str | None, str | None]:
    """Read only the newest events*.jsonl and return its last timeline kind/title."""
    ev_files = _collect_event_files(task_dir)
    if not ev_files:
        return None, None
    items = parse_task_timeline([ev_files[-1]], max_items=1)
    if not items:
        return None, None
    last = items[-1]
    kind = last.get("kind")
    title = last.get("title")
    return (kind if isinstance(kind, str) else None), (title if isinstance(title, str) else None)


_BLOCKING_TASK_STATUSES = frozenset({"failed", "verify_failed", "skipped"})


def _live_overrides_result(
    manifest_status: str,
    res: TaskResult | None,
    live: dict[str, Any],
) -> bool:
    """Return True when live status.json should take precedence over manifest.results."""
    if res is None:
        return True
    return (
        manifest_status in _ACTIVE_RUN_STATUSES
        and str(live.get("status") or "") == "running"
    )


def _stale_skipped_task_ids(
    manifest: RunManifest,
    live_by_id: dict[str, dict[str, Any]],
) -> set[str]:
    """Identify stale 'skipped' results from an earlier run when no upstream is currently failing."""
    if manifest.status not in _ACTIVE_RUN_STATUSES:
        return set()

    task_by_id = {t.id: t for t in manifest.plan.tasks}
    memo: dict[str, str] = {}
    visiting: set[str] = set()

    def effective_status(tid: str) -> str:
        if tid in memo:
            return memo[tid]
        res = manifest.results.get(tid)
        live = live_by_id.get(tid) or {}
        if _live_overrides_result(manifest.status, res, live):
            st = str(live.get("status") or "pending")
            memo[tid] = st
            return st
        assert res is not None
        if res.status != "skipped":
            memo[tid] = res.status
            return res.status
        task = task_by_id.get(tid)
        deps = list(task.depends_on or []) if task else []
        if not deps or tid in visiting:
            memo[tid] = res.status
            return res.status
        visiting.add(tid)
        try:
            upstream_failed = any(effective_status(dep) in _BLOCKING_TASK_STATUSES for dep in deps)
        finally:
            visiting.remove(tid)
        st = "skipped" if upstream_failed else "pending"
        memo[tid] = st
        return st

    return {
        t.id
        for t in manifest.plan.tasks
        if (r := manifest.results.get(t.id)) is not None
        and r.status == "skipped"
        and effective_status(t.id) == "pending"
    }


def _summarize_active_tasks(
    manifest: RunManifest,
    store: RunStore,
    now: float,
    roles_cfg: dict[str, Any] | None = None,
    *,
    runner_dead: bool = False,
) -> list[dict[str, Any]]:
    """Lightweight per-task summary for active runs. Inactive runs skip all task IO."""
    if manifest.status not in _ACTIVE_RUN_STATUSES:
        return []

    route_map = {r.task_id: r for r in manifest.routes}
    live_by_id = {
        task.id: (store.load_task_status(manifest.run_id, task.id) or {})
        for task in manifest.plan.tasks
    }
    stale_skipped = _stale_skipped_task_ids(manifest, live_by_id)
    summaries: list[dict[str, Any]] = []
    for task in manifest.plan.tasks:
        route = route_map.get(task.id)
        res = manifest.results.get(task.id)
        live = live_by_id[task.id]
        tdir = store.task_dir(manifest.run_id, task.id)
        is_stale_skipped = task.id in stale_skipped
        use_live = _live_overrides_result(manifest.status, res, live) or is_stale_skipped
        if not use_live and res is not None:
            status = res.status
            worker = res.worker
            model = res.model
            elapsed = res.duration_seconds
            fallback_from = res.fallback_from
        else:
            status = "pending" if is_stale_skipped else str(live.get("status") or "pending")
            worker = live.get("worker") or (route.worker if route else "-")
            model = live.get("model") or (route.model if route else "-")
            started_at = None if is_stale_skipped else live.get("started_at")
            elapsed = _compute_live_elapsed(
                started_at,
                None if is_stale_skipped else live,
                tdir,
                now=now,
                runner_dead=runner_dead,
            )
            fallback_from = None if is_stale_skipped else live.get("fallback_from")

        elapsed_frozen = bool(runner_dead and status in _ACTIVE_RUN_STATUSES)
        role, role_label = _resolve_task_role(route, task, roles_cfg)
        latest_kind = None
        latest_title = None
        if use_live and not is_stale_skipped and status in _ACTIVE_RUN_STATUSES:
            latest_kind, latest_title = _latest_active_event(tdir)

        summaries.append(
            {
                "task_id": task.id,
                "status": status,
                "worker": worker,
                "model": model,
                "role": role,
                "role_label": role_label,
                "read_only": bool(task.read_only),
                "depends_on": list(task.depends_on or []),
                "resource_locks": list(task.resource_locks or []),
                "fallback_from": fallback_from,
                "elapsed_seconds": elapsed,
                "elapsed_frozen": elapsed_frozen,
                "latest_kind": latest_kind,
                "latest_title": latest_title,
            }
        )
    return summaries


def _collect_needs_input_tasks(
    manifest: RunManifest,
    store: RunStore,
    active_tasks: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract redacted needs_input task summaries for a run without marking paused runs as failed."""
    ordered_ids: list[str] = [t.id for t in manifest.plan.tasks]
    for tid in manifest.results:
        if tid not in ordered_ids:
            ordered_ids.append(tid)

    active_by_id = {
        str(t.get("task_id") or ""): t
        for t in (active_tasks or [])
        if isinstance(t, dict)
    }
    route_map = {r.task_id: r for r in manifest.routes}
    task_map = {t.id: t for t in manifest.plan.tasks}

    items: list[dict[str, Any]] = []
    for tid in ordered_ids:
        res = manifest.results.get(tid)
        live: dict[str, Any] | None = None

        if tid in active_by_id:
            eff_status = str(active_by_id[tid].get("status") or "")
        elif res is not None:
            eff_status = res.status
        elif manifest.status == "needs_input":
            live = store.load_task_status(manifest.run_id, tid) or {}
            eff_status = str(live.get("status") or "")
        else:
            eff_status = ""

        if eff_status != "needs_input":
            continue

        pq_dict: dict[str, Any] | None = None
        if res is not None and res.pending_question is not None:
            pq_dict = res.pending_question.to_dict()
        else:
            if live is None:
                live = store.load_task_status(manifest.run_id, tid) or {}
            raw_pq = live.get("pending_question")
            if isinstance(raw_pq, dict):
                pq_dict = raw_pq

        raw_question = str((pq_dict or {}).get("question") or "")
        raw_asked_at = str((pq_dict or {}).get("asked_at") or "")
        raw_context = str((pq_dict or {}).get("context") or "")
        raw_options = (pq_dict or {}).get("options") or []
        options = (
            [
                {
                    "id": str(o.get("id") or ""),
                    "label": security.redact_secrets(str(o.get("label") or "")),
                    "recommended": bool(o.get("recommended", False)),
                }
                for o in raw_options
                if isinstance(o, dict)
            ]
            if isinstance(raw_options, list)
            else []
        )
        allow_free_text = (
            bool(pq_dict.get("allow_free_text", True))
            if isinstance(pq_dict, dict) and pq_dict.get("allow_free_text") is not None
            else True
        )

        active_item = active_by_id.get(tid) or {}
        route = route_map.get(tid)
        task = task_map.get(tid)
        role = (
            active_item.get("role")
            or (route.role if route else None)
            or (task.role if task else None)
            or None
        )
        role_label = (
            active_item.get("role_label")
            or (route.role_label if route else None)
            or None
        )
        worker = (
            active_item.get("worker")
            or (res.worker if res is not None else None)
            or (route.worker if route else None)
            or "-"
        )

        items.append(
            {
                "task_id": tid,
                "question": security.redact_secrets(raw_question),
                "asked_at": security.redact_secrets(raw_asked_at),
                "context": security.redact_secrets(raw_context),
                "options": options,
                "allow_free_text": allow_free_text,
                "role": role,
                "role_label": role_label,
                "worker": worker,
            }
        )
    return items


def list_runs(
    limit: int = 30,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> list[dict[str, Any]]:
    """Scan ~/.castrun/runs/<origin>/*/manifest.json and return summaries newest-first."""
    with use_lang(get_runtime_lang(home_override=home_override)):
        return _list_runs_impl(limit=limit, home_override=home_override, origin=origin)


def _list_runs_impl(
    limit: int = 30,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> list[dict[str, Any]]:
    store = RunStore(home_override=home_override, origin=origin)
    run_dirs = store.iter_run_dirs()
    if not run_dirs:
        return []

    try:
        cfg = load_config(home_override, origin=store.origin)
        alias_to_path, ws_path_to_alias, folder_to_alias = _build_workspace_index(cfg)
    except Exception:
        cfg = {}
        alias_to_path, ws_path_to_alias, folder_to_alias = {}, {}, {}
    roles_cfg = cfg.get("roles") if isinstance(cfg, dict) and isinstance(cfg.get("roles"), dict) else {}

    entries: list[tuple[float, dict[str, Any]]] = []

    for rdir in run_dirs:
        mpath = rdir / "manifest.json"
        try:
            raw = json.loads(mpath.read_text(encoding="utf-8"))
            manifest = RunManifest.from_dict(raw)
            mtime = mpath.stat().st_mtime
        except Exception:
            continue

        pid = store.load_runner_pid(manifest.run_id)
        pid_alive = _is_pid_alive(pid) if pid is not None else False
        runner_dead = pid is not None and not pid_alive
        notif = store.load_notifications(manifest.run_id) or {}
        project_meta = _resolve_run_project(
            manifest, alias_to_path, ws_path_to_alias, folder_to_alias
        )

        task_count = len(manifest.plan.tasks)
        workers = sorted({r.worker for r in manifest.routes if r.worker})
        active_tasks = (
            _summarize_active_tasks(
                manifest,
                store,
                time.time(),
                roles_cfg=roles_cfg,
                runner_dead=runner_dead,
            )
            if manifest.status in _ACTIVE_RUN_STATUSES
            else []
        )
        if active_tasks:
            completed_count = sum(1 for t in active_tasks if t["status"] == "completed")
            failed_count = sum(
                1 for t in active_tasks if t["status"] in ("failed", "verify_failed", "skipped")
            )
        else:
            completed_count = sum(1 for r in manifest.results.values() if r.status == "completed")
            failed_count = sum(
                1 for r in manifest.results.values() if r.status in ("failed", "verify_failed", "skipped")
            )

        needs_input_tasks = _collect_needs_input_tasks(
            manifest,
            store,
            active_tasks=active_tasks or None,
        )
        needs_input_count = len(needs_input_tasks)

        full_usage = summarize_run_usage(
            manifest.results.get(task.id) or {}
            for task in manifest.plan.tasks
        )
        usage_summary = {
            "has_usage": full_usage["has_usage"],
            "tasks_with_usage": full_usage["tasks_with_usage"],
            "tasks_total": full_usage["tasks_total"],
            "totals": full_usage["totals"],
        }

        entries.append(
            (
                mtime,
                {
                    "run_id": manifest.run_id,
                    "run_name": manifest.run_name,
                    "status": manifest.status,
                    "mode": manifest.mode,
                    "scene": manifest.scene,
                    "created_at": manifest.created_at,
                    "updated_at": manifest.updated_at,
                    "runner_pid": pid,
                    "runner_alive": pid_alive,
                    "task_count": task_count,
                    "completed_count": completed_count,
                    "failed_count": failed_count,
                    "needs_input_count": needs_input_count,
                    "needs_input_tasks": needs_input_tasks,
                    "workers": workers,
                    "active_tasks": active_tasks,
                    "usage_summary": usage_summary,
                    "auto_conversation_id": notif.get("auto_conversation_id"),
                    "origin": notif.get("origin") or manifest.origin or None,
                    "auto_conversation_error": notif.get("auto_conversation_error"),
                    **project_meta,
                },
            )
        )

    entries.sort(key=lambda item: (item[1].get("updated_at") or "", item[0]), reverse=True)
    top = [item[1] for item in entries[: max(1, limit)]]
    pinned_ids: set[str] = set()
    try:
        from .archive import list_pins

        for pin in list_pins(home_override=home_override, origin=store.origin):
            for key in ("item_id", "id"):
                val = str(pin.get(key) or "")
                if val:
                    pinned_ids.add(val)
                    pinned_ids.add(val.split(":", 1)[-1])
    except Exception:
        pinned_ids = set()
    for row in top:
        row["pinned"] = str(row.get("run_id")) in pinned_ids
    return top


def _short_arg_summary(args: Any) -> str:
    if not isinstance(args, dict):
        return str(args or "")[:140]
    for key in ("Path", "path", "file_path", "target_file", "CommandLine", "command", "cmd", "query", "pattern"):
        if key in args and args[key]:
            return f"{key}={str(args[key])[:140]}"
    parts = [f"{k}={str(v)[:50]}" for k, v in list(args.items())[:3]]
    return ", ".join(parts)[:160]


def _append_timeline_item(
    items: list[dict[str, Any]],
    *,
    source: str,
    kind: str,
    title: str | None = None,
    title_key: str | None = None,
    title_params: dict[str, Any] | None = None,
    detail: str,
    timestamp: str | None = None,
    merge_delta: bool = False,
    lang: str | None = None,
) -> None:
    if merge_delta and items and items[-1]["kind"] == kind and items[-1]["source"] == source:
        prev = items[-1]["detail"]
        if len(prev) < 6000:
            items[-1]["detail"] = prev + detail
        if timestamp:
            items[-1]["timestamp"] = timestamp
        return

    params = dict(title_params) if title_params else {}
    resolved_title = (
        t(f"timeline.{title_key}", lang=lang, **params)
        if title_key is not None
        else (title if title is not None else "")
    )
    entry: dict[str, Any] = {
        "seq": len(items) + 1,
        "source": source,
        "kind": kind,
        "title": resolved_title,
        "detail": detail[:6000],
        "timestamp": timestamp,
    }
    if title_key is not None:
        entry["title_key"] = title_key
        entry["title_params"] = params
    items.append(entry)


def _format_ts(raw_ts: Any) -> str | None:
    if isinstance(raw_ts, str) and raw_ts:
        return raw_ts
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        sec = raw_ts / 1000.0 if raw_ts > 1e12 else float(raw_ts)
        return time.strftime("%H:%M:%S", time.localtime(sec))
    return None


def parse_task_timeline(
    events_files: list[Path],
    max_items: int = 150,
    *,
    lang: str | None = None,
) -> list[dict[str, Any]]:
    """Parse Antigravity, Cursor, and CodeBuddy NDJSON event files into a unified timeline."""
    items: list[dict[str, Any]] = []
    active_lang = normalize_lang(lang) or get_runtime_lang()

    for ev_file in events_files:
        if not ev_file.is_file():
            continue
        source = ev_file.name
        seen_acp_tool_calls: set[str] = set()
        for raw in ev_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                _append_timeline_item(
                    items,
                    source=source,
                    kind="system",
                    title_key="output",
                    detail=line[:300],
                    lang=active_lang,
                )
                continue
            if not isinstance(obj, dict):
                continue

            ts = _format_ts(obj.get("__timestamp") or obj.get("timestamp_ms"))

            # 1. Antigravity (`agy`) events
            ev = obj.get("event")
            if ev == "init":
                init_obj = obj.get("init") or {}
                _append_timeline_item(
                    items,
                    source=source,
                    kind="init",
                    title_key="session_start",
                    title_params={"model": init_obj.get("model", "-")},
                    detail=f"cwd={init_obj.get('cwd', '-')}",
                    timestamp=ts,
                    lang=active_lang,
                )
                continue

            if ev == "step_update":
                su = obj.get("step_update") or {}
                st = str(su.get("step_type") or "")
                delta = su.get("text_delta")
                if st == "agent_response" and isinstance(delta, str) and delta:
                    _append_timeline_item(
                        items,
                        source=source,
                        kind="reply",
                        title_key="reply",
                        detail=delta,
                        timestamp=ts,
                        merge_delta=True,
                        lang=active_lang,
                    )
                elif st == "thinking" and isinstance(delta, str) and delta:
                    _append_timeline_item(
                        items,
                        source=source,
                        kind="thinking",
                        title_key="thinking",
                        detail=delta,
                        timestamp=ts,
                        merge_delta=True,
                        lang=active_lang,
                    )
                elif st and st != "user_input":
                    state = su.get("state", "")
                    _append_timeline_item(
                        items,
                        source=source,
                        kind="tool" if "tool" in st.lower() else "system",
                        title_key="step",
                        title_params={"name": st},
                        detail=f"state={state}" if state else "",
                        timestamp=ts,
                        lang=active_lang,
                    )
                continue

            if ev == "result":
                res = obj.get("result") or {}
                _append_timeline_item(
                    items,
                    source=source,
                    kind="result",
                    title_key="result",
                    title_params={"status": res.get("status", "DONE")},
                    detail=str(res.get("response") or "")[:500],
                    timestamp=ts,
                    lang=active_lang,
                )
                continue

            if ev == "error":
                err = obj.get("error")
                msg = err.get("message") if isinstance(err, dict) else str(err or obj)
                _append_timeline_item(
                    items,
                    source=source,
                    kind="error",
                    title_key="error",
                    detail=str(msg),
                    timestamp=ts,
                    lang=active_lang,
                )
                continue

            # 2. Cursor (`agent`) & CodeBuddy (`codebuddy`) events
            typ = obj.get("type")
            if typ == "system":
                sub = str(obj.get("subtype") or "")
                if sub == "init":
                    _append_timeline_item(
                        items,
                        source=source,
                        kind="init",
                        title_key="session_start",
                        title_params={"model": obj.get("model", "-")},
                        detail=f"session={obj.get('session_id', '-')}",
                        timestamp=ts,
                        lang=active_lang,
                    )
                elif sub == "usage_update":
                    continue
                elif sub:
                    _append_timeline_item(
                        items,
                        source=source,
                        kind="system",
                        title_key="system",
                        title_params={"name": sub},
                        detail="",
                        timestamp=ts,
                        lang=active_lang,
                    )
                continue

            if typ == "thinking":
                sub = str(obj.get("subtype") or "")
                txt = str(obj.get("text") or "")
                if sub == "delta" and txt:
                    _append_timeline_item(
                        items,
                        source=source,
                        kind="thinking",
                        title_key="thinking",
                        detail=txt,
                        timestamp=ts,
                        merge_delta=True,
                        lang=active_lang,
                    )
                continue

            if typ == "assistant":
                msg = obj.get("message") or {}
                for block in msg.get("content") or []:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "thinking":
                        t_txt = str(block.get("thinking") or "")
                        if t_txt:
                            _append_timeline_item(
                                items,
                                source=source,
                                kind="thinking",
                                title_key="thinking",
                                detail=t_txt,
                                timestamp=ts,
                                merge_delta=True,
                                lang=active_lang,
                            )
                    elif btype == "tool_use":
                        name = str(block.get("name") or "tool")
                        _append_timeline_item(
                            items,
                            source=source,
                            kind="tool",
                            title_key="call_tool",
                            title_params={"name": name},
                            detail=_short_arg_summary(block.get("input")),
                            timestamp=ts,
                            lang=active_lang,
                        )
                    elif btype == "text":
                        t_txt = str(block.get("text") or "")
                        if t_txt:
                            _append_timeline_item(
                                items,
                                source=source,
                                kind="reply",
                                title_key="reply",
                                detail=t_txt,
                                timestamp=ts,
                                merge_delta=True,
                                lang=active_lang,
                            )
                continue

            if typ == "tool_call":
                sub = str(obj.get("subtype") or "")
                tc = obj.get("tool_call") or {}
                if isinstance(tc, dict) and tc:
                    tool_key = next(iter(tc.keys()))
                    tool_body = tc.get(tool_key)
                    args = tool_body.get("args") if isinstance(tool_body, dict) else tool_body
                    if sub != "completed":
                        _append_timeline_item(
                            items,
                            source=source,
                            kind="tool",
                            title_key="tool",
                            title_params={"name": tool_key},
                            detail=_short_arg_summary(args),
                            timestamp=ts,
                            lang=active_lang,
                        )
                continue

            if typ == "acp_init":
                model = obj.get("model") or "-"
                sess_id = obj.get("session_id") or "-"
                cwd = obj.get("cwd") or ""
                detail = f"session={sess_id}" + (f" cwd={cwd}" if cwd else "")
                _append_timeline_item(
                    items,
                    source=source,
                    kind="init",
                    title_key="session_start",
                    title_params={"model": model},
                    detail=detail,
                    timestamp=ts,
                    lang=active_lang,
                )
                continue

            if typ == "acp_update":
                upd = obj.get("update") if isinstance(obj.get("update"), dict) else {}
                utype = str(obj.get("update_type") or upd.get("sessionUpdate") or upd.get("type") or "")
                text = obj.get("text")
                if not isinstance(text, str):
                    content = upd.get("content")
                    if isinstance(content, dict):
                        text = str(content.get("text") or "")
                    elif isinstance(content, str):
                        text = content
                    else:
                        text = str(upd.get("text") or "")

                if utype == "agent_message_chunk":
                    if text:
                        _append_timeline_item(
                            items,
                            source=source,
                            kind="reply",
                            title_key="reply",
                            detail=text,
                            timestamp=ts,
                            merge_delta=True,
                            lang=active_lang,
                        )
                elif utype == "agent_thought_chunk":
                    if text:
                        _append_timeline_item(
                            items,
                            source=source,
                            kind="thinking",
                            title_key="thinking",
                            detail=text,
                            timestamp=ts,
                            merge_delta=True,
                            lang=active_lang,
                        )
                elif utype in ("tool_call", "tool_call_update"):
                    tc_id = str(obj.get("tool_call_id") or upd.get("toolCallId") or upd.get("id") or "")
                    t_title = str(obj.get("title") or upd.get("title") or upd.get("name") or "")
                    t_kind = str(obj.get("kind") or upd.get("kind") or "")
                    t_status = str(obj.get("status") or upd.get("status") or "")
                    raw_input = obj.get("raw_input") if "raw_input" in obj else upd.get("rawInput")
                    if utype == "tool_call" and tc_id:
                        seen_acp_tool_calls.add(tc_id)
                    skip_dup_update = (
                        utype == "tool_call_update"
                        and tc_id
                        and tc_id in seen_acp_tool_calls
                        and t_status.lower() not in ("failed", "error")
                    )
                    if not skip_dup_update:
                        if tc_id:
                            seen_acp_tool_calls.add(tc_id)
                        label = t_title or t_kind or "tool"
                        detail_parts: list[str] = []
                        if t_kind and t_kind != label:
                            detail_parts.append(f"kind={t_kind}")
                        if t_status:
                            detail_parts.append(f"status={t_status}")
                        if raw_input:
                            detail_parts.append(_short_arg_summary(raw_input))
                        _append_timeline_item(
                            items,
                            source=source,
                            kind="tool",
                            title_key="tool",
                            title_params={"name": label},
                            detail=" ".join(detail_parts),
                            timestamp=ts,
                            lang=active_lang,
                        )
                elif utype == "plan":
                    entries = upd.get("entries") or obj.get("entries") or []
                    summary = ", ".join(
                        str(e.get("content") or e.get("title") or "")[:60]
                        for e in entries[:4]
                        if isinstance(e, dict)
                    )
                    _append_timeline_item(
                        items,
                        source=source,
                        kind="system",
                        title_key="plan_update",
                        detail=summary,
                        timestamp=ts,
                        lang=active_lang,
                    )
                continue

            if typ == "permission_denied":
                p_kind = str(obj.get("kind") or "unknown")
                p_title = str(obj.get("title") or p_kind)
                reason = str(obj.get("reason") or "read_only")
                detail = f"kind={p_kind} reason={reason}"
                if p_title and p_title != p_kind:
                    detail = f"{p_title} ({detail})"
                _append_timeline_item(
                    items,
                    source=source,
                    kind="error",
                    title_key="permission_blocked",
                    title_params={"name": p_title},
                    detail=detail,
                    timestamp=ts,
                    lang=active_lang,
                )
                continue

            if typ == "needs_input":
                raw_q = obj.get("question")
                if isinstance(raw_q, dict):
                    q_text = str(raw_q.get("question") or "")
                    q_ctx = str(raw_q.get("context") or "")
                    q_asked_at = raw_q.get("asked_at")
                else:
                    q_text = str(raw_q or obj.get("text") or obj.get("message") or "")
                    q_ctx = str(obj.get("context") or "")
                    q_asked_at = obj.get("asked_at")
                detail_parts = [p.strip() for p in (q_text, q_ctx) if p and p.strip()]
                detail = security.redact_secrets("\n".join(detail_parts))
                ask_ts = ts or _format_ts(q_asked_at)
                _append_timeline_item(
                    items,
                    source=source,
                    kind="needs_input",
                    title_key="needs_input",
                    detail=detail,
                    timestamp=ask_ts,
                    lang=active_lang,
                )
                continue

            if typ == "user_reply":
                if obj.get("abort"):
                    detail = "[aborted]"
                else:
                    ans_text = str(
                        obj.get("answer")
                        or obj.get("reply")
                        or obj.get("selected_option")
                        or obj.get("text")
                        or ""
                    ).strip()
                    selected_opt = str(obj.get("selected_option") or "").strip()
                    if (
                        selected_opt
                        and ans_text
                        and not ans_text.startswith(f"[{selected_opt}]")
                        and ans_text != selected_opt
                    ):
                        detail = f"[{selected_opt}] {ans_text}"
                    else:
                        detail = ans_text
                    if obj.get("escalate"):
                        detail = f"{detail} [escalate]".strip()
                detail = security.redact_secrets(detail)
                reply_ts = ts or _format_ts(obj.get("replied_at"))
                _append_timeline_item(
                    items,
                    source=source,
                    kind="reply",
                    title_key="user_reply",
                    detail=detail,
                    timestamp=reply_ts,
                    lang=active_lang,
                )
                continue

            if typ == "result":
                is_err = bool(obj.get("is_error", False))
                _append_timeline_item(
                    items,
                    source=source,
                    kind="error" if is_err else "result",
                    title_key="result",
                    title_params={"status": obj.get("subtype", "done")},
                    detail=str(obj.get("result") or obj.get("error") or "")[:500],
                    timestamp=ts,
                    lang=active_lang,
                )
                continue

            if typ == "error":
                _append_timeline_item(
                    items,
                    source=source,
                    kind="error",
                    title_key="error",
                    detail=str(obj.get("error") or obj.get("message") or obj),
                    timestamp=ts,
                    lang=active_lang,
                )

    if len(items) > max_items:
        items = items[-max_items:]
        for idx, item in enumerate(items, start=1):
            item["seq"] = idx
    return items


def _collect_event_files(task_dir: Path) -> list[Path]:
    if not task_dir.is_dir():
        return []
    files = list(task_dir.glob("events*.jsonl"))
    files.sort(key=lambda p: p.stat().st_mtime)
    return files


def _load_task_checkpoint_summaries(
    store: RunStore,
    run_id: str,
    task_id: str,
    res: TaskResult | None,
) -> list[dict[str, Any]]:
    """Build lightweight checkpoint summaries (repo, created_at, was_dirty) for a task."""
    ckpt_map: dict[str, str] = dict(res.checkpoints) if res and res.checkpoints else {}
    ckpt_dir = store.run_dir(run_id) / "checkpoints" / task_id
    if ckpt_dir.is_dir():
        for candidate in sorted(ckpt_dir.glob("*.json")):
            if candidate.name.startswith("pre-rollback-"):
                continue
            try:
                raw_meta = json.loads(candidate.read_text(encoding="utf-8"))
                rname = str(raw_meta.get("repo_name") or candidate.stem) if isinstance(raw_meta, dict) else candidate.stem
            except Exception:
                rname = candidate.stem
            ckpt_map.setdefault(rname, str(candidate))

    summaries: list[dict[str, Any]] = []
    for repo_name, ckpt_path_str in sorted(ckpt_map.items()):
        created_at: str | None = None
        was_dirty = False
        try:
            meta = json.loads(Path(ckpt_path_str).read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                raw_ts = meta.get("created_at")
                created_at = str(raw_ts) if raw_ts is not None else None
                was_dirty = bool(meta.get("was_dirty", False))
        except Exception:
            pass
        summaries.append(
            {
                "repo": repo_name,
                "created_at": created_at,
                "was_dirty": was_dirty,
            }
        )
    return summaries


def get_active_resource_locks(
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> list[dict[str, Any]]:
    """Aggregate resource_locks currently held by running tasks across active runs."""
    store = RunStore(home_override=home_override, origin=origin)
    run_dirs = store.iter_run_dirs()
    if not run_dirs:
        return []

    active_locks: list[dict[str, Any]] = []
    for rdir in run_dirs:
        mpath = rdir / "manifest.json"
        try:
            raw = json.loads(mpath.read_text(encoding="utf-8"))
            manifest = RunManifest.from_dict(raw)
        except Exception:
            continue

        if manifest.status not in _ACTIVE_RUN_STATUSES:
            continue

        pid = store.load_runner_pid(manifest.run_id)
        if pid is not None and not _is_pid_alive(pid):
            continue

        route_map = {r.task_id: r for r in manifest.routes}
        for task in manifest.plan.tasks:
            locks = [str(lk).strip() for lk in (task.resource_locks or []) if str(lk).strip()]
            if not locks:
                continue
            res = manifest.results.get(task.id)
            live = store.load_task_status(manifest.run_id, task.id) or {}
            if not _live_overrides_result(manifest.status, res, live) and res is not None:
                status = res.status
                worker = res.worker
                model = res.model
            else:
                route = route_map.get(task.id)
                status = str(live.get("status") or "pending")
                worker = str(live.get("worker") or (route.worker if route else "-"))
                model = str(live.get("model") or (route.model if route else "-"))

            if status != "running":
                continue

            seen_task_locks: set[str] = set()
            for lock_name in locks:
                if lock_name in seen_task_locks:
                    continue
                seen_task_locks.add(lock_name)
                active_locks.append(
                    {
                        "lock": lock_name,
                        "run_id": manifest.run_id,
                        "run_name": manifest.run_name,
                        "task_id": task.id,
                        "worker": worker,
                        "model": model,
                        "started_at": live.get("started_at"),
                    }
                )

    active_locks.sort(key=lambda item: (item["lock"], item["run_id"], item["task_id"]))
    return active_locks


def get_run_live_detail(
    run_id: str,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Return full live status, task timelines, and execution metadata for one run."""
    with use_lang(get_runtime_lang(home_override=home_override)):
        return _get_run_live_detail_impl(run_id, home_override=home_override, origin=origin)


def get_run_detail_from_dir(
    run_dir: Path,
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    archived: bool = False,
    archive_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return run detail for a directory-backed run (active run dir or extracted archive preview)."""
    with use_lang(get_runtime_lang(home_override=home_override)):
        return _get_run_live_detail_impl(
            run_dir.name,
            home_override=home_override,
            origin=origin,
            run_dir=run_dir,
            archived=archived,
            archive_meta=archive_meta,
        )


def _get_run_live_detail_impl(
    run_id: str,
    home_override: Path | str | None = None,
    origin: str | None = None,
    *,
    run_dir: Path | None = None,
    archived: bool = False,
    archive_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    store = RunStore(home_override=home_override, origin=origin)
    if run_dir is not None:
        store.runs_root = Path(run_dir).parent
    manifest = store.load_manifest(run_id)
    try:
        cfg = load_config(home_override, origin=store.origin)
        alias_to_path, ws_path_to_alias, folder_to_alias = _build_workspace_index(cfg)
    except Exception:
        cfg = {}
        alias_to_path, ws_path_to_alias, folder_to_alias = {}, {}, {}
    roles_cfg = cfg.get("roles") if isinstance(cfg, dict) and isinstance(cfg.get("roles"), dict) else {}
    project_meta = _resolve_run_project(
        manifest, alias_to_path, ws_path_to_alias, folder_to_alias
    )
    pid = store.load_runner_pid(run_id)
    pid_alive = _is_pid_alive(pid) if pid is not None else False
    runner_dead = pid is not None and not pid_alive
    if archived:
        pid_alive = False
        runner_dead = False
    notif = store.load_notifications(run_id)
    runner_log_tail = store.read_runner_log_tail(run_id, max_lines=30)

    route_map = {r.task_id: r for r in manifest.routes}
    live_by_id = {
        task.id: (store.load_task_status(run_id, task.id) or {})
        for task in manifest.plan.tasks
    }
    stale_skipped = _stale_skipped_task_ids(manifest, live_by_id)
    now = time.time()
    tasks_out: list[dict[str, Any]] = []

    for task in manifest.plan.tasks:
        route = route_map.get(task.id)
        res = manifest.results.get(task.id)
        live = live_by_id[task.id]
        tdir = store.task_dir(run_id, task.id)
        ev_files = _collect_event_files(tdir)
        timeline = parse_task_timeline(ev_files, max_items=150)

        is_stale_skipped = task.id in stale_skipped
        use_live = _live_overrides_result(manifest.status, res, live) or is_stale_skipped
        if not use_live and res is not None:
            status = res.status
            worker = res.worker
            model = res.model
            elapsed = res.duration_seconds
            changed_files = res.changed_files
            out_of_bounds = res.out_of_bounds_files
            read_violations = res.read_repo_violations
            verify_exit = res.verify_exit_code
            verify_out = res.verify_output[:2000]
            attempts = res.attempts
            usage = res.usage
            error = res.error
            session_id = res.session_id
            fallback_from = res.fallback_from
            worktrees = res.worktrees
            response_summary = res.response_summary[:2000]
            pending_question = (
                security.redact_deep(res.pending_question.to_dict())
                if res.pending_question is not None
                else None
            )
            ask_history = security.redact_deep([q.to_dict() for q in (res.ask_history or [])])
            ask_count = int(res.ask_count or 0)
        else:
            status = "pending" if is_stale_skipped else str(live.get("status") or "pending")
            worker = str(live.get("worker") or (route.worker if route else "-"))
            model = str(live.get("model") or (route.model if route else "-"))
            started_at = None if is_stale_skipped else live.get("started_at")
            elapsed = _compute_live_elapsed(
                started_at,
                None if is_stale_skipped else live,
                tdir,
                now=now,
                runner_dead=runner_dead,
            )
            changed_files = {}
            out_of_bounds = {}
            read_violations = {}
            verify_exit = None
            verify_out = ""
            attempts = []
            usage = {}
            error = None
            session_id = None
            fallback_from = None if is_stale_skipped else live.get("fallback_from")
            worktrees = {}
            response_summary = ""
            raw_live_pq = None if is_stale_skipped else live.get("pending_question")
            pending_question = (
                security.redact_deep(dict(raw_live_pq))
                if isinstance(raw_live_pq, dict)
                else None
            )
            ask_history = (
                security.redact_deep([q.to_dict() for q in (res.ask_history or [])])
                if (res is not None and not is_stale_skipped)
                else []
            )
            raw_live_cnt = None if is_stale_skipped else live.get("ask_count")
            live_cnt = (
                int(raw_live_cnt)
                if isinstance(raw_live_cnt, int) and not isinstance(raw_live_cnt, bool)
                else 0
            )
            res_cnt = int(res.ask_count or 0) if (res is not None and not is_stale_skipped) else 0
            ask_count = max(live_cnt, res_cnt)

        # Build repo_name -> root path mapping so UI can open changed files in aux pane
        repo_roots: dict[str, str] = {}
        if worktrees:
            repo_roots.update(worktrees)
        elif route and route.primary_repo:
            if route.write_repos:
                repo_roots[route.write_repos[0]] = route.primary_repo

        diff_file = tdir / "diff.patch"
        has_diff = diff_file.is_file() and diff_file.stat().st_size > 0
        checkpoints = _load_task_checkpoint_summaries(store, run_id, task.id, res)
        rolled_back = bool(res.rolled_back) if res is not None else False

        role, role_label = _resolve_task_role(route, task, roles_cfg)
        elapsed_frozen = bool(runner_dead and status in _ACTIVE_RUN_STATUSES)

        tasks_out.append(
            {
                "task_id": task.id,
                "status": status,
                "worker": worker,
                "model": model,
                "track": route.track if route else "-",
                "role": role,
                "role_label": role_label,
                "depends_on": list(task.depends_on or []),
                "resource_locks": list(task.resource_locks or []),
                "read_only": bool(task.read_only),
                "isolation": route.isolation if route else "-",
                "elapsed_seconds": elapsed,
                "elapsed_frozen": elapsed_frozen,
                "session_id": session_id,
                "fallback_from": fallback_from,
                "changed_files": changed_files,
                "out_of_bounds_files": out_of_bounds,
                "read_repo_violations": read_violations,
                "verify_cmd": task.verify_cmd,
                "verify_exit_code": verify_exit,
                "verify_output": verify_out,
                "attempts": attempts,
                "usage": usage,
                "error": error,
                "response_summary": response_summary,
                "repo_roots": repo_roots,
                "has_diff": has_diff,
                "checkpoints": checkpoints,
                "rolled_back": rolled_back,
                "pending_question": pending_question,
                "ask_history": ask_history,
                "ask_count": ask_count,
                "timeline": timeline,
            }
        )

    active_resource_locks = sorted(
        {
            str(lk).strip()
            for t in tasks_out
            if t["status"] == "running"
            for lk in (t.get("resource_locks") or [])
            if str(lk).strip()
        }
    )
    usage_summary = summarize_run_usage(tasks_out)
    needs_input_count = sum(1 for t in tasks_out if t["status"] == "needs_input")

    detail = {
        "run_id": manifest.run_id,
        "run_name": manifest.run_name,
        "status": manifest.status,
        "mode": manifest.mode,
        "scene": manifest.scene,
        "round": manifest.round,
        "track_override": manifest.track_override,
        "after_guidance": manifest.after_guidance,
        "created_at": manifest.created_at,
        "updated_at": manifest.updated_at,
        "runner_pid": pid,
        "runner_alive": pid_alive,
        "needs_input_count": needs_input_count,
        "notifications": notif,
        "runner_log_tail": runner_log_tail,
        "active_resource_locks": active_resource_locks,
        "usage_summary": usage_summary,
        "tasks": tasks_out,
        **project_meta,
    }
    if archived:
        detail["archived"] = True
        detail["archive_meta"] = archive_meta
        detail["runner_alive"] = False
    return detail


def get_task_artifacts(
    run_id: str,
    task_id: str,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Load diff.patch, stderr logs, prompt.md, and runner.log tail for a task."""
    store = RunStore(home_override=home_override, origin=origin)
    return get_task_artifacts_from_dir(store.run_dir(run_id), task_id)


def get_task_artifacts_from_dir(run_dir: Path, task_id: str) -> dict[str, Any]:
    """Load task artifacts from a directory-backed run (active or extracted archive preview)."""
    run_dir = Path(run_dir)
    run_id = run_dir.name
    store = RunStore()
    store.runs_root = run_dir.parent
    tdir = store.task_dir(run_id, task_id)
    diff_path = tdir / "diff.patch"
    prompt_path = tdir / "prompt.md"

    diff_text = ""
    diff_truncated = False
    max_bytes = 256 * 1024
    if diff_path.is_file():
        raw = diff_path.read_text(encoding="utf-8", errors="replace")
        if len(raw.encode("utf-8")) > max_bytes:
            diff_text = raw[:max_bytes] + "\n... [diff truncated at 256KB] ..."
            diff_truncated = True
        else:
            diff_text = raw

    stderr_logs: dict[str, str] = {}
    for sf in sorted(tdir.glob("stderr*.log")):
        txt = sf.read_text(encoding="utf-8", errors="replace").strip()
        if txt:
            stderr_logs[sf.name] = "\n".join(txt.splitlines()[-80:])[-12000:]

    prompt_text = ""
    if prompt_path.is_file():
        prompt_text = prompt_path.read_text(encoding="utf-8", errors="replace")[:24000]

    return {
        "run_id": run_id,
        "task_id": task_id,
        "diff_patch": diff_text,
        "diff_truncated": diff_truncated,
        "stderr_logs": stderr_logs,
        "prompt": prompt_text,
        "runner_log_tail": store.read_runner_log_tail(run_id, max_lines=50),
    }


def _mark_unfinished_tasks_failed(manifest: RunManifest, error_msg: str) -> None:
    """Populate failed TaskResult entries for any tasks still without a terminal result."""
    route_map = {r.task_id: r for r in manifest.routes}
    for task in manifest.plan.tasks:
        existing = manifest.results.get(task.id)
        if existing is None or existing.status in _ACTIVE_RUN_STATUSES:
            route = route_map.get(task.id)
            manifest.results[task.id] = TaskResult(
                task_id=task.id,
                status="failed",
                worker=route.worker if route else "-",
                model=route.model if route else "-",
                error=error_msg,
            )


def kill_run_process(
    run_id: str,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Terminate a detached background runner process, or archive a zombie active run."""
    store = RunStore(home_override=home_override, origin=origin)
    manifest = store.load_manifest(run_id)
    pid = store.load_runner_pid(run_id)
    if pid is None or not _is_pid_alive(pid):
        if manifest.status in _ACTIVE_RUN_STATUSES:
            manifest.status = "failed"
            _mark_unfinished_tasks_failed(manifest, "Stopped: runner process not running")
            store.save_manifest(manifest)
            return {
                "run_id": run_id,
                "killed": False,
                "archived": True,
                "reason": "process not running; marked failed",
                "status": manifest.status,
            }
        return {
            "run_id": run_id,
            "killed": False,
            "archived": False,
            "reason": "process not running",
            "status": manifest.status,
        }

    try:
        terminated = platform_utils.terminate_pid_tree(pid, force=False)
    except Exception as exc:
        return {"run_id": run_id, "killed": False, "reason": str(exc), "status": manifest.status}

    if not terminated:
        return {
            "run_id": run_id,
            "killed": False,
            "reason": f"failed to terminate process {pid}",
            "status": manifest.status,
        }

    manifest.status = "failed"
    _mark_unfinished_tasks_failed(manifest, "Stopped by user")
    store.save_manifest(manifest)
    return {"run_id": run_id, "killed": True, "pid": pid, "status": manifest.status}
