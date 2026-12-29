"""Core async DAG scheduler, fallback, boundary auditing, resume, and merge engine."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from . import platform_utils, security
from .ask_protocol import (
    build_ask_prompt_section,
    build_reply_followup_prompt,
    parse_castrun_ask,
    resolve_reply_payload,
)
from .checkpoint import create_git_checkpoint, restore_git_checkpoint
from .config import (
    atomic_write_json,
    clamp_effort_for_model,
    is_isolated_track,
    load_config,
    load_repo_override,
)
from .context_adapters import compose_task_prompt
from .fs_guard import DirSnapshot, capture_snapshot, diff_snapshot
from .models import (
    DevServerSpec,
    PlanSpec,
    QuotaSnapshot,
    RepoInfo,
    RouteDecision,
    RunManifest,
    TaskQuestion,
    TaskResult,
    TaskSpec,
    WorkspaceInfo,
)
from .notify import notify_run_needs_input
from .origin import resolve_origin
from .quota import (
    choose_route,
    classify_agy_pool,
    get_quota_snapshot,
    is_model_in_cooldown,
    load_quota_state,
    pick_fallback_route,
    record_cooldown,
    resolve_model_chain,
    resolve_model_for_worker,
)
from .report_protocol import cross_check_report_diff, parse_castrun_report
from .runners import get_runner
from .runners.base import RunContext, execute_process
from .run_guard import WorkspaceRunLock, collect_direct_write_repos
from .runtime_env import sanitize_child_python_env
from .store import RunStore, make_run_id, utc_now_iso
from .usage import merge_usage
from .workspace import _match_path_rule, inspect_repo, resolve_target, resolve_track, select_task_repos
from .worktree import (
    WorktreeManager,
    audit_read_repos,
    capture_git_baseline,
    collect_diff_and_audit,
    path_matches_owned,
)


_ACTIVE_INPROCESS_RUNS_LOCK = threading.Lock()
_ACTIVE_INPROCESS_RUNS: set[tuple[str, str]] = set()
_DEFAULT_REPLY_POLL_INTERVAL = 0.25


def resolve_effective_allow_ask(
    task: TaskSpec,
    config: dict[str, Any] | None = None,
    *,
    mode: str = "run",
) -> bool:
    """Resolve whether a task may pause execution with a castrun-ask question."""
    if task.allow_ask is not None:
        return bool(task.allow_ask)
    if mode == "cast" or task.read_only:
        return False
    cfg = config if isinstance(config, dict) else {}
    return bool(cfg.get("allow_ask", True))


def _reply_poll_interval(config: dict[str, Any] | None) -> float:
    raw = (config or {}).get("reply_poll_interval_seconds")
    if raw is not None and not isinstance(raw, bool):
        try:
            val = float(raw)
            if val > 0:
                return min(val, 5.0)
        except (TypeError, ValueError):
            pass
    return _DEFAULT_REPLY_POLL_INTERVAL


def _compute_ancestors(tasks: list[TaskSpec]) -> dict[str, set[str]]:
    by_id = {t.id: t for t in tasks}
    for t in tasks:
        for dep in t.depends_on:
            if dep not in by_id:
                raise ValueError(f"Task '{t.id}' depends on unknown task '{dep}'")

    ancestors: dict[str, set[str]] = {}
    visiting: set[str] = set()

    def _dfs(tid: str) -> set[str]:
        if tid in ancestors:
            return ancestors[tid]
        if tid in visiting:
            raise ValueError(f"Cycle detected in depends_on involving task '{tid}'")
        visiting.add(tid)
        acc: set[str] = set()
        for dep in by_id[tid].depends_on:
            acc.add(dep)
            acc.update(_dfs(dep))
        visiting.remove(tid)
        ancestors[tid] = acc
        return acc

    for t in tasks:
        _dfs(t.id)
    return ancestors


def _watchdog_for(worker: str, config: dict[str, Any]) -> tuple[int | None, int | None]:
    watchdog_cfg = config.get("watchdog") or {}
    wd = watchdog_cfg.get(worker) or watchdog_cfg.get("_default") or {}
    first = int(wd.get("first_activity_seconds") or 0) or None
    idle = int(wd.get("idle_seconds") or 0) or None
    return first, idle


def _effective_timeout(task: Any, config: dict[str, Any], *, at_least_default: bool = False) -> int:
    default = int(config.get("default_timeout_seconds") or 2400)
    own = task.timeout_seconds
    if own is None:
        return default
    return max(int(own), default) if at_least_default else int(own)


def task_may_use_antigravity(task: TaskSpec, track_name: str, config: dict[str, Any]) -> bool:
    """True when routing may still select the Antigravity worker."""
    raw_allowed = config.get("allowed_workers")
    if isinstance(raw_allowed, (list, tuple)):
        allowed = [w.strip() for w in raw_allowed if isinstance(w, str) and w.strip()]
        if allowed and "antigravity" not in allowed:
            return False
    if task.worker:
        return task.worker == "antigravity"
    tracks = config.get("tracks") or {}
    track_cfg = tracks.get(track_name) or tracks.get(config.get("default_track", "default"), {})
    preferred = [str(w) for w in (track_cfg or {}).get("preferred_workers", ["antigravity", "cursor"])]
    return "antigravity" in preferred


_NPX_LEAD = re.compile(
    r"^npx(?:\s+(?:--yes|-y|--no-install))*\s+(?P<tool>\S+)(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)


def _package_manager(repo: Path) -> str | None:
    """packageManager field, then pnpm, yarn, and npm lockfiles."""
    pkg_path = repo / "package.json"
    if pkg_path.is_file():
        try:
            data = json.loads(pkg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            name = str(data.get("packageManager") or "").split("@", 1)[0].strip().lower()
            if name in {"pnpm", "yarn", "npm"}:
                return name
    if (repo / "pnpm-lock.yaml").is_file():
        return "pnpm"
    if (repo / "yarn.lock").is_file():
        return "yarn"
    if (repo / "package-lock.json").is_file() or (repo / "npm-shrinkwrap.json").is_file():
        return "npm"
    return None


def _npx_tool_is_pinned(tool: str) -> bool:
    """eslint@8 asks npx for a registry copy. @scope/name is a package name."""
    if tool.startswith("@"):
        return "@" in tool[1:]
    return "@" in tool


def adapt_npx_command(cmd: str, repo: Path | str) -> str:
    """Rewrite a leading npx invocation to the repo's package manager."""
    match = _NPX_LEAD.match(cmd.strip())
    if match is None:
        return cmd
    tool = match.group("tool")
    if _npx_tool_is_pinned(tool):
        return cmd
    manager = _package_manager(Path(repo))
    if manager is None:
        return cmd
    rest = match.group("rest")
    if manager == "npm":
        return f"npm exec -- {tool}{rest}"
    return f"{manager} exec {tool}{rest}"


def _resolve_verify(
    task: TaskSpec,
    write_repo_paths: list[Any],
    repo_dir: Path | str | None = None,
    *,
    home_override: Path | str | None = None,
    trust_repo_hooks: bool = False,
) -> tuple[str | None, bool]:
    """Return the verify command and whether a non-zero exit fails the task.

    Repository-level `.castrun.json` `verify_cmd` hooks are ignored unless the
    repository hooks are explicitly trusted, the task is writable (`read_only=False`),
    and global `pause_writes` is not active.
    """
    cmd: str | None = None
    strict = bool(task.verify_strict)
    if task.verify_cmd:
        cmd = task.verify_cmd
    elif (
        write_repo_paths
        and not task.read_only
        and not security.is_writes_paused(home_override)
    ):
        repo_path = write_repo_paths[0].path
        if security.is_repo_hooks_trusted(
            repo_path,
            home_override=home_override,
            explicit_trust=trust_repo_hooks,
        ):
            override = load_repo_override(repo_path)
            raw = override.get("verify_cmd")
            if raw:
                cmd = str(raw)
                strict = bool(task.verify_strict or override.get("verify_strict", False))
    if cmd and repo_dir:
        cmd = adapt_npx_command(cmd, repo_dir)
    return cmd, strict


MAX_VERIFY_OUTPUT_CHARS = 8000
VERIFY_OUTPUT_HEAD_CHARS = 1500


def _truncate_verify_output(
    output: str,
    *,
    limit: int = MAX_VERIFY_OUTPUT_CHARS,
    head_chars: int = VERIFY_OUTPUT_HEAD_CHARS,
) -> str:
    """Keep both head and tail when verification output exceeds *limit*.

    Real failure details (tracebacks, pytest summaries, lint totals) almost
    always appear at the tail; slicing ``output[:limit]`` drops them.
    """
    if len(output) <= limit:
        return output
    if limit <= 0:
        return ""
    effective_head = min(max(head_chars, 0), limit // 3)
    omitted = len(output) - limit
    for _ in range(3):
        marker = f"\n... [truncated {omitted} chars; showing head + tail] ...\n"
        budget = limit - len(marker)
        if budget <= 0:
            return output[-limit:]
        h = min(effective_head, budget // 3)
        tail_len = budget - h
        new_omitted = len(output) - h - tail_len
        if new_omitted == omitted:
            break
        omitted = new_omitted
    marker = f"\n... [truncated {omitted} chars; showing head + tail] ...\n"
    budget = limit - len(marker)
    if budget <= 0:
        return output[-limit:]
    h = min(effective_head, budget // 3)
    tail_len = budget - h
    if h == 0:
        return marker + output[-tail_len:]
    return output[:h] + marker + output[-tail_len:]


_VERIFY_SHELL_NO_SUCH_FILE_RE = re.compile(
    r"(?:^|\n)\s*(?:[^\s:\n]*[/\\])?(?:sh|bash|dash|zsh|ksh|ash|fish|env)(?:\.exe)?:"
    r"(?:[^\n]*:\s*no such file or directory\b|\s*(?:\d+:)?\s*no such file or directory:)",
    re.IGNORECASE,
)


def _classify_verify_error(exit_code: int | None, output: str) -> str | None:
    """Classify a verify_cmd exit code and output into a structured error kind."""
    if exit_code in (None, 0):
        return None
    if exit_code in (127, 9009):
        return "command_not_found"
    if exit_code == 126:
        return "permission_denied"
    text = output or ""
    lowered = text.lower()
    if (
        "command not found" in lowered
        or "is not recognized as an internal or external command" in lowered
        or _VERIFY_SHELL_NO_SUCH_FILE_RE.search(text)
    ):
        return "command_not_found"
    if "permission denied" in lowered:
        return "permission_denied"
    return "test_failed"


def _final_task_status(is_error: bool, verify_exit_code: int | None, verify_strict: bool) -> str:
    if is_error:
        return "failed"
    if verify_strict and verify_exit_code not in (None, 0):
        return "verify_failed"
    return "completed"


def _is_worker_failure(res: Any) -> bool:
    """Failure that should trigger same-worker model fallback (stall or zero-output error)."""
    if not res.is_error:
        return False
    if getattr(res, "skip_cooldown", False):
        return False
    if res.stalled:
        return True
    return not (res.response_text or "").strip()


_TRANSIENT_SNIPPETS = (
    "econnreset",
    "econnrefused",
    "etimedout",
    "eai_again",
    "enotfound",
    "ehostunreach",
    "connection reset",
    "connection refused",
    "connection aborted",
    "connection timed out",
    "socket hang up",
    "tls handshake",
    "ssl",
    "network error",
    "fetch failed",
    "temporary failure in name resolution",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
)
_TRANSIENT_HTTP_RE = re.compile(r"\b(?:502|503|504|429)\b")
_NON_RETRY_RE = re.compile(
    r"("
    r"\b400\b|\b401\b|\b403\b|\b404\b|"
    r"typeerror|syntaxerror|pytest|permission denied|unauthorized|forbidden"
    r")",
    re.IGNORECASE,
)


def _is_transient_network_error(res: Any) -> bool:
    """True only for explicit transient network failures, never code or permission errors."""
    if not res.is_error:
        return False
    parts = [str(getattr(res, "error_message", "") or "")]
    stderr = getattr(res, "filtered_stderr", None)
    if not stderr:
        stderr = getattr(res, "stderr", None)
    if stderr:
        text = str(stderr)
        lines = text.splitlines()
        tail = "\n".join(lines[-40:]) if len(lines) > 40 else text
        parts.append(tail[-4000:])
    haystack = "\n".join(parts)
    if _NON_RETRY_RE.search(haystack):
        return False
    lowered = haystack.lower()
    if _TRANSIENT_HTTP_RE.search(lowered):
        return True
    return any(snippet in lowered for snippet in _TRANSIENT_SNIPPETS)


def _network_retry_settings(config: dict[str, Any]) -> tuple[int, float, float]:
    raw = config.get("network_retry") or {}
    if not isinstance(raw, dict):
        raw = {}
    max_retries = max(0, int(raw.get("max_retries", 2)))
    base_delay = float(raw.get("base_delay_seconds", 3.0))
    max_delay = float(raw.get("max_delay_seconds", 20.0))
    return max_retries, base_delay, max_delay


def _tasks_to_rerun(
    tasks: list[TaskSpec],
    results: dict[str, TaskResult],
    include_verify_failed: bool,
) -> set[str]:
    """Failed, interrupted, and downstream tasks. Completed tasks stay put."""
    keep = {"completed"}
    if not include_verify_failed:
        keep.add("verify_failed")
    seeds: set[str] = set()
    for task in tasks:
        res = results.get(task.id)
        status = res.status if res is not None else ""
        if status not in keep:
            seeds.add(task.id)
    dependents: dict[str, list[str]] = defaultdict(list)
    for task in tasks:
        for dep in task.depends_on:
            dependents[dep].append(task.id)
    rerun = set(seeds)
    stack = list(seeds)
    while stack:
        current = stack.pop()
        for child in dependents.get(current, []):
            if child not in rerun:
                rerun.add(child)
                stack.append(child)
    return rerun


def _stamp_manifest_finished_at(store: RunStore, manifest: RunManifest) -> None:
    finished = utc_now_iso()
    setattr(manifest, "finished_at", finished)
    path = store.run_dir(manifest.run_id) / "manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["finished_at"] = finished
    atomic_write_json(path, data)


_NPMRC_REGISTRY_RE = re.compile(r"^\s*(?:@[^:\s]+:)?registry\s*=", re.MULTILINE)


def _resolve_npm_registry_env(
    track: str,
    repo_paths: list[str],
    config: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Return configured npm_config_registry env unless repo .npmrc, track config, or path rules skip it."""
    cfg = config or {}
    track_cfg = (cfg.get("tracks") or {}).get(track) or {}
    bootstrap_cfg = cfg.get("bootstrap") if isinstance(cfg.get("bootstrap"), dict) else {}
    registry_url = str(
        track_cfg.get("npm_registry")
        or cfg.get("npm_registry")
        or bootstrap_cfg.get("npm_registry")
        or ""
    ).strip()
    if not registry_url:
        return {}

    for rp in repo_paths:
        npmrc = Path(rp) / ".npmrc"
        if npmrc.is_file():
            try:
                content = npmrc.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if _NPMRC_REGISTRY_RE.search(content):
                return {}

    if "skip_npm_mirror" in track_cfg and track_cfg.get("skip_npm_mirror") is not None:
        if bool(track_cfg.get("skip_npm_mirror")):
            return {}
    elif is_isolated_track(track_cfg):
        return {}

    if cfg:
        skip_paths = cfg.get("skip_npm_mirror_paths") or []
        path_rules = cfg.get("path_rules") or []
        for rp in repo_paths:
            for pattern in skip_paths:
                pat = str(pattern or "").strip()
                if pat and _match_path_rule(rp, pat):
                    return {}
            for rule in path_rules:
                if not isinstance(rule, dict):
                    continue
                pat = str(rule.get("match") or "").strip()
                if not pat:
                    continue
                rule_skip = rule.get("skip_npm_mirror")
                rule_track_cfg = (cfg.get("tracks") or {}).get(str(rule.get("track") or ""))
                should_skip = rule_skip is True or (
                    rule_skip is None and is_isolated_track(rule_track_cfg)
                )
                if should_skip and _match_path_rule(rp, pat):
                    return {}

    return {"npm_config_registry": registry_url}


def _resolve_worker_option(
    task_value: str | None,
    worker_name: str,
    profile_name: str,
    option_key: str,
    config: dict[str, Any],
) -> str | None:
    """Resolve task-level override or per-worker/per-profile option from config.worker_options."""
    if task_value is not None and str(task_value).strip():
        return str(task_value).strip()
    worker_cfg = (config.get("worker_options") or {}).get(worker_name) or {}
    if not isinstance(worker_cfg, dict):
        return None
    raw = worker_cfg.get(option_key)
    if isinstance(raw, dict):
        raw = raw.get(profile_name) if profile_name in raw else raw.get("default")
    if raw is None:
        return None
    val = str(raw).strip()
    return val or None


_ROLE_OPT_FIELDS = (
    "worker",
    "model",
    "profile",
    "track",
    "isolation",
    "context_window",
    "effort",
    "timeout_seconds",
    "max_turns",
)


def apply_role_defaults(
    task: TaskSpec,
    config: dict[str, Any],
    override: dict[str, Any] | None = None,
) -> tuple[TaskSpec, str | None]:
    """Expand a TaskSpec using precedence: override > explicit task fields > role preset > track defaults.

    resource_locks from role preset, task, and override are merged and deduplicated.
    Returns (expanded_task, role_label).
    """
    ov = dict(override or {})
    raw_role = ov.get("role", task.role)
    role_name = str(raw_role).strip() if raw_role is not None else ""
    if not role_name:
        merged = {**task.to_dict(), **ov}
        merged["role"] = None
        return TaskSpec.from_dict(merged), None

    roles_cfg = config.get("roles") or {}
    if role_name not in roles_cfg:
        raise ValueError(
            f"Unknown role '{role_name}' for task '{task.id}'. "
            f"Available roles: {sorted(roles_cfg.keys())}"
        )
    role_cfg = roles_cfg[role_name] or {}
    role_label = str(role_cfg.get("label") or role_name)

    base = task.to_dict()
    merged = dict(base)

    # Apply non-special override keys first
    special_keys = set(_ROLE_OPT_FIELDS) | {"role", "read_only", "enable_mcp", "allow_fallback", "resource_locks"}
    for k, v in ov.items():
        if k not in special_keys:
            merged[k] = v

    for field_name in _ROLE_OPT_FIELDS:
        if field_name in ov and ov[field_name] is not None:
            merged[field_name] = ov[field_name]
        elif base.get(field_name) is not None:
            merged[field_name] = base[field_name]
        elif role_cfg.get(field_name) is not None:
            merged[field_name] = role_cfg[field_name]

    # Boolean fields: explicit override > explicit True on task > role preset default
    if "read_only" in ov and ov["read_only"] is not None:
        merged["read_only"] = bool(ov["read_only"])
    elif task.read_only:
        merged["read_only"] = True
    elif "read_only" in role_cfg:
        merged["read_only"] = bool(role_cfg["read_only"])

    if "enable_mcp" in ov and ov["enable_mcp"] is not None:
        merged["enable_mcp"] = bool(ov["enable_mcp"])
    elif task.enable_mcp:
        merged["enable_mcp"] = True
    elif "enable_mcp" in role_cfg:
        merged["enable_mcp"] = bool(role_cfg["enable_mcp"])

    if "allow_fallback" in ov and ov["allow_fallback"] is not None:
        merged["allow_fallback"] = bool(ov["allow_fallback"])
    elif not task.allow_fallback:
        merged["allow_fallback"] = False
    elif "allow_fallback" in role_cfg:
        merged["allow_fallback"] = bool(role_cfg["allow_fallback"])

    # Merge and deduplicate resource_locks preserving order
    combined_locks: list[str] = []
    for src in (role_cfg.get("resource_locks") or [], task.resource_locks, ov.get("resource_locks") or []):
        for lk in src:
            s = str(lk).strip()
            if s and s not in combined_locks:
                combined_locks.append(s)
    merged["resource_locks"] = combined_locks
    merged["role"] = role_name

    return TaskSpec.from_dict(merged), role_label


def _looks_like_external_path(identifier: str) -> bool:
    s = str(identifier).strip()
    if not s:
        return False
    return s.startswith(("~", "/", "./", "../")) or os.sep in s


def _resolve_task_repos(
    ws_info: WorkspaceInfo,
    task: TaskSpec,
) -> tuple[list[RepoInfo], list[RepoInfo]]:
    """Select writable and read-only repos, allowing external directory paths (e.g. planner out_dir)."""
    by_name = {r.name: r for r in ws_info.repos}
    by_path = {str(Path(r.path).resolve()): r for r in ws_info.repos}

    def _find_or_external(identifier: str) -> RepoInfo:
        if identifier in by_name:
            return by_name[identifier]
        resolved_id = str(Path(identifier).expanduser().resolve())
        if resolved_id in by_path:
            return by_path[resolved_id]
        for repo in ws_info.repos:
            if Path(repo.path).name == identifier:
                return repo
        if _looks_like_external_path(identifier):
            safe_ext = security.assert_safe_path(identifier)
            return inspect_repo(str(safe_ext))
        raise KeyError(
            f"Repo '{identifier}' not found in workspace '{ws_info.alias}'. "
            f"Available: {[r.name for r in ws_info.repos]}"
        )

    if task.write_repos:
        write_repos = [_find_or_external(name) for name in task.write_repos]
    else:
        write_repos = list(ws_info.repos)
    for wr in write_repos:
        security.assert_safe_path(wr.path)

    write_paths = {r.path for r in write_repos}
    if task.read_repos:
        read_repos: list[RepoInfo] = []
        seen_read: set[str] = set()
        for name in task.read_repos:
            repo = _find_or_external(name)
            if repo.path not in write_paths and repo.path not in seen_read:
                seen_read.add(repo.path)
                read_repos.append(repo)
    else:
        read_repos = [r for r in ws_info.repos if r.path not in write_paths]
    for rr in read_repos:
        security.assert_safe_path(rr.path)

    return write_repos, read_repos


def _is_within_any(target: Path, roots: list[Path]) -> bool:
    for root in roots:
        if target == root or root in target.parents:
            return True
    return False


def _collect_external_context_dirs(
    context_files: list[str],
    mounted_dirs: list[str],
) -> list[str]:
    """Return deduplicated parent directories of external context_files not yet inside mounted_dirs."""
    mounted_paths = [Path(d).expanduser().resolve() for d in mounted_dirs if d]
    primary_root = mounted_paths[0] if mounted_paths else None
    extra: list[str] = []
    seen: set[Path] = set()
    for cf in context_files:
        s = str(cf or "").strip()
        if not s:
            continue
        p = Path(s).expanduser()
        if not p.is_absolute():
            if primary_root is not None:
                security.assert_safe_path(primary_root / p)
            continue
        resolved = security.assert_safe_path(p)
        parent = resolved if resolved.is_dir() else resolved.parent
        if parent in seen or _is_within_any(parent, mounted_paths):
            continue
        seen.add(parent)
        extra.append(str(parent))
    return extra


def _snapshot_non_git_dir(dir_path: Path | str) -> dict[str, tuple[int, int]]:
    """Capture (mtime_ns, size) for files under a non-git directory."""
    root = Path(dir_path)
    snap: dict[str, tuple[int, int]] = {}
    if not root.is_dir():
        return snap
    for item in root.rglob("*"):
        if not item.is_file():
            continue
        try:
            st = item.stat()
            rel = item.relative_to(root).as_posix()
            snap[rel] = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
    return snap


def _diff_non_git_dir(
    dir_path: Path | str,
    before: dict[str, tuple[int, int]],
    owned_paths: list[str],
) -> tuple[list[str], list[str]]:
    """Compute newly created or modified files inside a non-git writable directory."""
    after = _snapshot_non_git_dir(dir_path)
    changed = sorted(rel for rel, sig in after.items() if before.get(rel) != sig)
    out_of_bounds = [f for f in changed if not path_matches_owned(f, owned_paths)]
    return changed, out_of_bounds


def _capture_read_only_snapshots(
    primary_dir: str,
    write_dirs: list[str],
) -> list[DirSnapshot]:
    """Capture deduplicated fs_guard snapshots for a read-only task."""
    snapshots: list[DirSnapshot] = []
    seen: set[str] = set()
    for raw_dir in [primary_dir, *write_dirs]:
        if not raw_dir:
            continue
        resolved = str(Path(raw_dir).resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        snapshots.append(capture_snapshot(resolved))
    return snapshots


def _diff_read_only_snapshots(
    snapshots: list[DirSnapshot],
    diff_chunks: list[str],
) -> tuple[list[str], bool]:
    """Diff captured read-only snapshots and return (touched_files, read_only_violation)."""
    all_touched: set[str] = set()
    for snap in snapshots:
        try:
            all_touched.update(diff_snapshot(snap))
        except Exception as guard_exc:
            diff_chunks.append(
                f"# Warning: failed to run fs_guard diff on {snap.root}: {guard_exc}\n"
            )
    touched = sorted(all_touched)
    return touched, bool(touched)


class DispatcherEngine:
    """Orchestrates planning previews, DAG execution, resume/escalation, merge, and cleanup."""

    def __init__(
        self,
        home_override: Path | str | None = None,
        origin: str | None = None,
        trust_repo_hooks: bool = False,
    ) -> None:
        self.home_override = home_override
        self.origin = resolve_origin(origin)
        self.trust_repo_hooks = bool(trust_repo_hooks)
        self.store = RunStore(home_override=home_override, origin=self.origin)
        self.wt_manager = WorktreeManager(home_override=home_override, origin=self.origin)

    def resolve_plan(
        self,
        plan: PlanSpec,
        refresh_quota: bool = False,
        overrides: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[QuotaSnapshot, list[RouteDecision]]:
        """Resolve workspaces, tracks, isolation modes, and worker/model routes for a plan."""
        config = load_config(self.home_override, origin=self.origin)
        ancestors = _compute_ancestors(plan.tasks)
        task_overrides = overrides or {}

        resolved_items: list[dict[str, Any]] = []
        repo_writers: dict[str, list[str]] = defaultdict(list)

        for orig_task in plan.tasks:
            task, role_label = apply_role_defaults(orig_task, config, task_overrides.get(orig_task.id))
            ws_info: WorkspaceInfo = resolve_target(task.workspace, config)
            write_repos, read_repos = _resolve_task_repos(ws_info, task)
            track_name, track_reason = resolve_track(task, ws_info, write_repos, config)
            if not task.read_only:
                for wr in write_repos:
                    repo_writers[wr.path].append(task.id)
            resolved_items.append(
                {
                    "task": task,
                    "role_label": role_label,
                    "ws": ws_info,
                    "write_repos": write_repos,
                    "read_repos": read_repos,
                    "track": track_name,
                    "track_reason": track_reason,
                }
            )

        needs_agy = any(
            task_may_use_antigravity(item["task"], item["track"], config) for item in resolved_items
        )
        quota = get_quota_snapshot(
            config,
            force_refresh=refresh_quota and needs_agy,
            home_override=self.home_override,
            fetch=needs_agy,
        )

        # Determine which tasks share a writable repository concurrently (neither is ancestor of the other)
        conflicted_tasks: set[str] = set()
        for repo_path, writer_ids in repo_writers.items():
            if len(writer_ids) < 2:
                continue
            for i, tid_a in enumerate(writer_ids):
                for tid_b in writer_ids[i + 1 :]:
                    if tid_a not in ancestors[tid_b] and tid_b not in ancestors[tid_a]:
                        conflicted_tasks.add(tid_a)
                        conflicted_tasks.add(tid_b)

        default_single_iso = str(config.get("default_single_isolation", "direct"))
        routes: list[RouteDecision] = []

        for item in resolved_items:
            task: TaskSpec = item["task"]
            ws_info: WorkspaceInfo = item["ws"]
            write_repos = item["write_repos"]
            read_repos = item["read_repos"]
            track_name = item["track"]
            track_reason = item["track_reason"]

            auto_upgraded = False
            if task.read_only:
                isolation = "direct"
            elif task.id in conflicted_tasks:
                isolation = "worktree"
                if task.isolation != "worktree":
                    auto_upgraded = True
            elif task.isolation:
                isolation = task.isolation
            else:
                isolation = default_single_iso

            # Ensure all writable repos are git repos when using worktree
            if isolation == "worktree" and any(not r.is_git for r in write_repos):
                isolation = "direct"
                auto_upgraded = False

            primary_repo = write_repos[0].path if write_repos else ws_info.repos[0].path
            ws_path = ws_info.workspace_file or (ws_info.repos[0].path if ws_info.repos else primary_repo)

            decision = choose_route(
                task=task,
                track_name=track_name,
                track_reason=track_reason,
                quota=quota,
                config=config,
                workspace_path=ws_path,
                primary_repo=primary_repo,
                write_repos=[r.name for r in write_repos],
                read_repos=[r.name for r in read_repos],
                isolation=isolation,
                auto_upgraded_worktree=auto_upgraded,
            )
            decision.role = task.role
            decision.role_label = item["role_label"]
            routes.append(decision)

        return quota, routes

    @staticmethod
    def _run_verify_cmd(verify_cmd: str, cwd: Path, extra_env: dict[str, str]) -> tuple[int, str]:
        from .runtime_env import augment_toolchain_path

        base_env = sanitize_child_python_env(os.environ)
        merged_env = {**base_env, **extra_env}
        merged_env["PATH"] = augment_toolchain_path(
            merged_env.get("PATH"),
            home=merged_env.get("HOME") or None,
        )
        proc = subprocess.run(
            verify_cmd,
            shell=True,
            cwd=str(cwd),
            env=merged_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        combined = "\n".join(p for p in [proc.stdout.strip(), proc.stderr.strip()] if p)
        return proc.returncode, _truncate_verify_output(combined)

    async def _execute_single_task(
        self,
        run_id: str,
        task: TaskSpec,
        route: RouteDecision,
        manifest: RunManifest,
        config: dict[str, Any],
        locks: dict[str, asyncio.Lock],
        manifest_lock: asyncio.Lock,
    ) -> TaskResult:
        ws_info = resolve_target(task.workspace, config)
        write_repo_objs, read_repo_objs = _resolve_task_repos(ws_info, task)

        if not task.read_only and security.is_writes_paused(self.home_override):
            pause_state = security.get_writes_paused_state(self.home_override)
            reason = pause_state.get("reason") or "pause_writes enabled"
            err_msg = f"Writes are paused ({reason}); blocked writable task '{task.id}'"
            now_ts = time.time()
            blocked_result = TaskResult(
                task_id=task.id,
                status="failed",
                worker=route.worker,
                model=route.model,
                error=err_msg,
            )
            async with manifest_lock:
                self.store.save_task_summary(run_id, blocked_result)
                self.store.save_task_status(
                    run_id,
                    task.id,
                    {
                        "task_id": task.id,
                        "status": "failed",
                        "worker": route.worker,
                        "model": route.model,
                        "started_at": now_ts,
                        "updated_at": now_ts,
                        "error": err_msg,
                    },
                )
                manifest.results[task.id] = blocked_result
                self.store.save_manifest(manifest)
            return blocked_result

        copy_env = bool(config.get("bootstrap", {}).get("copy_env_files", True))

        exec_write_dirs: dict[str, str] = {}
        exec_read_dirs: dict[str, str] = {r.name: r.path for r in read_repo_objs}
        worktrees_created: dict[str, str] = {}
        checkpoints_created: dict[str, str] = {}
        base_heads: dict[str, str] = {}
        initial_dirty_map: dict[str, set[str]] = {}
        non_git_snapshots: dict[str, dict[str, tuple[int, int]]] = {}
        extra_env: dict[str, str] = {}

        # Prepare working directories
        if not task.read_only and route.isolation == "worktree":
            for repo in write_repo_objs:
                wt_path, _branch, base_head = self.wt_manager.create_worktree(
                    repo_path=repo.path,
                    run_id=run_id,
                    task_id=task.id,
                    repo_name=repo.name,
                )
                env_updates = self.wt_manager.bootstrap_worktree(
                    src_repo=repo.path,
                    dst_worktree=wt_path,
                    strategy=task.bootstrap_strategy,
                    owned_paths=task.owned_paths,
                    copy_env_files=copy_env,
                    trust_repo_hooks=self.trust_repo_hooks,
                )
                extra_env.update(env_updates)
                wt_baseline = capture_git_baseline(wt_path)
                exec_write_dirs[repo.name] = str(wt_path)
                worktrees_created[repo.name] = str(wt_path)
                base_heads[repo.name] = base_head
                initial_dirty_map[repo.name] = set(wt_baseline["dirty_files"])
        else:
            for repo in write_repo_objs:
                if not task.read_only and not repo.is_git:
                    Path(repo.path).mkdir(parents=True, exist_ok=True)
                baseline = capture_git_baseline(repo.path)
                exec_write_dirs[repo.name] = repo.path
                if baseline["is_git"]:
                    if baseline["head"]:
                        base_heads[repo.name] = baseline["head"]
                    initial_dirty_map[repo.name] = set(baseline["dirty_files"])
                    if not task.read_only and baseline["head"]:
                        ckpt_dir = self.store.run_dir(run_id) / "checkpoints" / task.id
                        ckpt_meta = create_git_checkpoint(repo.path, ckpt_dir, repo.name)
                        checkpoints_created[repo.name] = str(ckpt_meta["checkpoint_path"])
                else:
                    non_git_snapshots[repo.name] = _snapshot_non_git_dir(repo.path)
                # Only expose repo .venv when task is writable; never prepend untrusted .venv/bin to PATH
                if not task.read_only:
                    venv_dir = Path(repo.path) / ".venv"
                    if venv_dir.is_dir():
                        extra_env["VIRTUAL_ENV"] = str(venv_dir)
                        if self.trust_repo_hooks:
                            venv_bin = platform_utils.venv_bin_dir(venv_dir)
                            if venv_bin.is_dir():
                                extra_env["PATH"] = f"{venv_bin}{os.pathsep}{os.environ.get('PATH', '')}"

        # Capture read-only baselines
        if "npm_config_registry" not in extra_env:
            extra_env.update(
                _resolve_npm_registry_env(route.track, [r.path for r in write_repo_objs], config)
            )

        read_baselines: dict[str, dict[str, Any]] = {}
        for r in read_repo_objs:
            b = capture_git_baseline(r.path)
            b["path"] = r.path
            read_baselines[r.name] = b

        primary_exec_dir = (
            exec_write_dirs[write_repo_objs[0].name]
            if write_repo_objs
            else ws_info.repos[0].path
        )
        fs_guard_snapshots = (
            _capture_read_only_snapshots(
                primary_exec_dir,
                [exec_write_dirs[r.name] for r in write_repo_objs if r.name in exec_write_dirs],
            )
            if task.read_only
            else []
        )
        add_dirs: list[str] = []
        for name, p in exec_write_dirs.items():
            if p != primary_exec_dir:
                add_dirs.append(p)
        for name, p in exec_read_dirs.items():
            if p != primary_exec_dir and p not in add_dirs:
                add_dirs.append(p)
        for ext_dir in _collect_external_context_dirs(
            task.context_files, [primary_exec_dir, *add_dirs]
        ):
            if ext_dir not in add_dirs:
                add_dirs.append(ext_dir)

        dep_summaries = {
            dep_id: manifest.results[dep_id]
            for dep_id in task.depends_on
            if dep_id in manifest.results
        }
        verify_cmd, verify_strict = _resolve_verify(
            task,
            write_repo_objs,
            primary_exec_dir,
            home_override=self.home_override,
            trust_repo_hooks=self.trust_repo_hooks,
        )
        prev_res = manifest.results.get(task.id)
        prev_ask_count = int(prev_res.ask_count) if prev_res is not None else 0
        prev_ask_history = list(prev_res.ask_history) if prev_res is not None else []
        effective_allow_ask = resolve_effective_allow_ask(task, config, mode=manifest.mode)
        full_prompt = compose_task_prompt(
            task=task,
            route=route,
            dependency_summaries=dep_summaries,
            execution_write_dirs=exec_write_dirs,
            execution_read_dirs=exec_read_dirs,
            verify_command=verify_cmd,
            shared_context=manifest.plan.shared_context,
        )
        if effective_allow_ask and task.max_asks > 0 and prev_ask_count < task.max_asks:
            ask_section = build_ask_prompt_section(
                max_asks=task.max_asks,
                ask_count=prev_ask_count,
            )
            if ask_section:
                full_prompt = f"{full_prompt}\n\n{ask_section}"
        self.store.save_task_prompt(run_id, task.id, full_prompt)

        tdir = self.store.task_dir(run_id, task.id)
        events_path = tdir / "events.jsonl"
        stderr_path = tdir / "stderr.log"

        active_worker = route.worker
        active_model = route.model
        active_effort: str | None = None
        fallback_from: str | None = None
        profile_for_chain = task.profile or str(
            config.get("tracks", {}).get(route.track, {}).get("default_profile", "fast")
        )

        async def _invoke_worker(worker_name: str, model_id: str, suffix: str = "") -> Any:
            nonlocal active_effort
            runner = get_runner(worker_name, home_override=self.home_override)
            first_to, idle_to = _watchdog_for(worker_name, config)
            ctx_window = _resolve_worker_option(
                task.context_window, worker_name, profile_for_chain, "context_window", config
            )
            raw_eff = _resolve_worker_option(
                task.effort, worker_name, profile_for_chain, "effort", config
            )
            eff, _clamp_reason = clamp_effort_for_model(raw_eff, model_id, config)
            active_effort = eff
            ctx = RunContext(
                first_activity_timeout=first_to,
                idle_timeout=idle_to,
                task_id=task.id,
                prompt=full_prompt,
                primary_dir=primary_exec_dir,
                add_dirs=add_dirs,
                model=model_id,
                timeout_seconds=_effective_timeout(task, config),
                max_turns=task.max_turns,
                read_only=task.read_only,
                enable_mcp=task.enable_mcp,
                extra_env=extra_env,
                context_window=ctx_window,
                effort=eff,
                title=task.prompt,
            )
            ev = events_path if not suffix else tdir / f"events.{suffix}.jsonl"
            er = stderr_path if not suffix else tdir / f"stderr.{suffix}.log"
            return await execute_process(runner, ctx, ev, er)

        # Acquire sorted resource locks if any (e.g., ["browser"])
        sorted_locks = [locks[name] for name in sorted(set(task.resource_locks))]
        started_at = time.time()
        try:
            async with _AsyncMultiLock(sorted_locks):
                async with manifest_lock:
                    self.store.save_task_status(
                        run_id,
                        task.id,
                        {
                            "task_id": task.id,
                            "status": "running",
                            "worker": active_worker,
                            "model": active_model,
                            "started_at": started_at,
                            "updated_at": started_at,
                        },
                    )

                async with contextlib.AsyncExitStack() as dev_stack:
                    if task.dev_server is not None:
                        if task.read_only:
                            raise _DevServerStartError(
                                f"dev_server is not allowed on read-only task '{task.id}'"
                            )
                        if security.is_writes_paused(self.home_override):
                            raise _DevServerStartError(
                                f"Writes are paused; blocked starting dev_server for task '{task.id}'"
                            )
                        await dev_stack.enter_async_context(
                            _managed_dev_server(
                                task.dev_server,
                                primary_exec_dir,
                                tdir,
                                extra_env,
                            )
                        )

                    # Same-worker model fallback chain (skip models in cooldown up-front)
                    chain = resolve_model_chain(active_worker, profile_for_chain, task.model, config)
                    if active_model not in chain:
                        chain = [active_model] + chain
                    snap = load_quota_state(self.home_override)
                    usable = [m for m in chain if not is_model_in_cooldown(snap, active_worker, m)]
                    if usable and active_model not in usable:
                        active_model = usable[0]
                    remaining = [m for m in (usable or chain) if m != active_model]
                    cooldown_mins_m = int(config.get("quota_policy", {}).get("model_cooldown_minutes", 10))
                    attempts: list[dict[str, Any]] = []

                    async with manifest_lock:
                        self.store.save_task_status(
                            run_id,
                            task.id,
                            {
                                "task_id": task.id,
                                "status": "running",
                                "worker": active_worker,
                                "model": active_model,
                                "started_at": started_at,
                                "updated_at": time.time(),
                            },
                        )
                    proc_res = await _invoke_worker(active_worker, active_model)
                    attempts.append(
                        {
                            "worker": active_worker,
                            "model": active_model,
                            "duration_seconds": proc_res.duration_seconds,
                            "ok": not proc_res.is_error,
                            "stalled": proc_res.stalled,
                            "error": proc_res.error_message,
                            "usage": dict(getattr(proc_res, "usage", {}) or {}),
                        }
                    )
                    net_retries, net_base, net_cap = _network_retry_settings(config)
                    net_idx = 0
                    while (
                        net_idx < net_retries
                        and not proc_res.rate_limited
                        and _is_transient_network_error(proc_res)
                    ):
                        delay = min(net_cap, net_base * (2 ** net_idx))
                        await asyncio.sleep(delay)
                        net_idx += 1
                        proc_res = await _invoke_worker(
                            active_worker, active_model, suffix=f"netretry{net_idx}"
                        )
                        attempts.append(
                            {
                                "worker": active_worker,
                                "model": active_model,
                                "duration_seconds": proc_res.duration_seconds,
                                "ok": not proc_res.is_error,
                                "stalled": proc_res.stalled,
                                "error": proc_res.error_message,
                                "retry_reason": "transient_network",
                                "usage": dict(getattr(proc_res, "usage", {}) or {}),
                            }
                        )
                    fb_idx = 0
                    while task.allow_fallback and remaining and _is_worker_failure(proc_res):
                        nxt = remaining.pop(0)
                        fb_idx += 1
                        record_cooldown(
                            active_worker,
                            active_model,
                            cooldown_mins_m,
                            f"Model failure during task {task.id}: {proc_res.error_message}",
                            home_override=self.home_override,
                        )
                        fallback_from = f"{active_worker}:{active_model}"
                        active_model = nxt
                        async with manifest_lock:
                            self.store.save_task_status(
                                run_id,
                                task.id,
                                {
                                    "task_id": task.id,
                                    "status": "running",
                                    "worker": active_worker,
                                    "model": active_model,
                                    "started_at": started_at,
                                    "updated_at": time.time(),
                                },
                            )
                        proc_res = await _invoke_worker(active_worker, active_model, suffix=f"model{fb_idx}")
                        attempts.append(
                            {
                                "worker": active_worker,
                                "model": active_model,
                                "duration_seconds": proc_res.duration_seconds,
                                "ok": not proc_res.is_error,
                                "stalled": proc_res.stalled,
                                "error": proc_res.error_message,
                                "usage": dict(getattr(proc_res, "usage", {}) or {}),
                            }
                        )

                    # Rate-limit waterfall across preferred workers when allowed by track config
                    tried: set[tuple[str, str | None]] = {
                        (
                            active_worker,
                            classify_agy_pool(active_model) if active_worker == "antigravity" else None,
                        )
                    }
                    rl_idx = 0
                    cooldown_mins = int(config.get("quota_policy", {}).get("cooldown_minutes", 30))
                    track_cfg = (config.get("tracks") or {}).get(route.track) or {}
                    allow_rl_fallback = bool(
                        track_cfg.get("allow_rate_limit_fallback", track_cfg.get("allow_auto_escalate", True))
                    )
                    while proc_res.rate_limited and task.allow_fallback and allow_rl_fallback:
                        pool = classify_agy_pool(active_model) if active_worker == "antigravity" else None
                        record_cooldown(
                            active_worker,
                            pool,
                            cooldown_mins,
                            f"Rate limit during task {task.id}",
                            home_override=self.home_override,
                        )
                        snap = load_quota_state(self.home_override)
                        nxt = pick_fallback_route(route.track, profile_for_chain, tried, snap, config)
                        if nxt is None:
                            break
                        alt_worker, alt_model, alt_pool = nxt
                        rl_idx += 1
                        fallback_from = fallback_from or f"{active_worker}:{active_model}"
                        active_worker = alt_worker
                        active_model = alt_model
                        tried.add((active_worker, alt_pool))
                        async with manifest_lock:
                            self.store.save_task_status(
                                run_id,
                                task.id,
                                {
                                    "task_id": task.id,
                                    "status": "running",
                                    "worker": active_worker,
                                    "model": active_model,
                                    "started_at": started_at,
                                    "updated_at": time.time(),
                                },
                            )
                        proc_res = await _invoke_worker(
                            active_worker, active_model, suffix=f"fallback{rl_idx}"
                        )
                        attempts.append(
                            {
                                "worker": active_worker,
                                "model": active_model,
                                "duration_seconds": proc_res.duration_seconds,
                                "ok": not proc_res.is_error,
                                "stalled": proc_res.stalled,
                                "error": proc_res.error_message,
                                "usage": dict(getattr(proc_res, "usage", {}) or {}),
                            }
                        )
        except _DevServerStartError as dev_exc:
            now_ts = time.time()
            failed_result = TaskResult(
                task_id=task.id,
                status="failed",
                worker=active_worker,
                model=active_model,
                duration_seconds=max(0.0, now_ts - started_at),
                worktrees=worktrees_created,
                base_heads=base_heads,
                error=str(dev_exc),
                attempts=[],
                checkpoints=checkpoints_created,
            )
            async with manifest_lock:
                self.store.save_task_summary(run_id, failed_result)
                self.store.save_task_status(
                    run_id,
                    task.id,
                    {
                        "task_id": task.id,
                        "status": "failed",
                        "worker": active_worker,
                        "model": active_model,
                        "started_at": started_at,
                        "updated_at": now_ts,
                        "error": str(dev_exc),
                    },
                )
                manifest.results[task.id] = failed_result
                self.store.save_manifest(manifest)
            return failed_result

        # Audit changes & run verify_cmd
        changed_files: dict[str, list[str]] = {}
        out_of_bounds: dict[str, list[str]] = {}
        diff_chunks: list[str] = []

        for repo in write_repo_objs:
            exec_dir = exec_write_dirs[repo.name]
            try:
                if repo.name in non_git_snapshots:
                    c_files, oob_files = _diff_non_git_dir(
                        exec_dir,
                        non_git_snapshots[repo.name],
                        task.owned_paths,
                    )
                    patch = ""
                else:
                    c_files, oob_files, patch = collect_diff_and_audit(
                        work_path=exec_dir,
                        base_head=base_heads.get(repo.name),
                        owned_paths=task.owned_paths,
                        initial_dirty=initial_dirty_map.get(repo.name),
                    )
                if c_files:
                    changed_files[repo.name] = c_files
                if oob_files:
                    out_of_bounds[repo.name] = oob_files
                if patch.strip():
                    diff_chunks.append(f"### Repo: {repo.name} ({exec_dir}) ###\n{patch}")
            except Exception as audit_exc:
                diff_chunks.append(
                    f"### Repo: {repo.name} ({exec_dir}) ###\n"
                    f"# Warning: failed to collect diff for repo {repo.name}: {audit_exc}\n"
                )

        try:
            read_violations = audit_read_repos(read_baselines)
        except Exception as audit_exc:
            read_violations = {}
            diff_chunks.append(
                f"# Warning: failed to audit read-only repos: {audit_exc}\n"
            )

        touched_files: list[str] = []
        read_only_violation = False
        if task.read_only and fs_guard_snapshots:
            touched_files, read_only_violation = _diff_read_only_snapshots(
                fs_guard_snapshots, diff_chunks
            )

        self.store.save_task_diff(run_id, task.id, "\n".join(diff_chunks))

        total_usage: dict[str, Any] = {}
        if attempts:
            for att in attempts:
                att_usage = att.get("usage")
                if isinstance(att_usage, dict) and att_usage:
                    total_usage = merge_usage(total_usage, att_usage, accumulate=True)
        else:
            total_usage = dict(getattr(proc_res, "usage", {}) or {})

        parsed_question: TaskQuestion | None = None
        if (
            effective_allow_ask
            and prev_ask_count < task.max_asks
            and not proc_res.is_error
            and proc_res.exit_code == 0
        ):
            parsed_question = parse_castrun_ask(
                proc_res.response_text or "",
                ask_round=prev_ask_count + 1,
            )

        if parsed_question is not None:
            new_ask_count = prev_ask_count + 1
            suspended = TaskResult(
                task_id=task.id,
                status="needs_input",
                worker=active_worker,
                model=active_model,
                session_id=proc_res.session_id,
                exit_code=proc_res.exit_code,
                duration_seconds=proc_res.duration_seconds,
                response_summary=proc_res.response_text[:4000],
                worktrees=worktrees_created,
                base_heads=base_heads,
                changed_files=changed_files,
                out_of_bounds_files=out_of_bounds,
                read_repo_violations=read_violations,
                verify_exit_code=None,
                verify_output="",
                verify_error_kind=None,
                rate_limited=proc_res.rate_limited,
                fallback_from=fallback_from,
                error=None,
                usage=total_usage,
                attempts=attempts,
                touched_files=touched_files,
                read_only_violation=read_only_violation,
                checkpoints=checkpoints_created,
                rolled_back=False,
                pending_question=parsed_question,
                ask_history=prev_ask_history,
                ask_count=new_ask_count,
                effort=active_effort,
            )
            async with manifest_lock:
                self.store.save_task_summary(run_id, suspended)
                self.store.save_task_status(
                    run_id,
                    task.id,
                    {
                        "task_id": task.id,
                        "status": "needs_input",
                        "worker": active_worker,
                        "model": active_model,
                        "started_at": started_at,
                        "updated_at": time.time(),
                        "pending_question": parsed_question.to_dict(),
                        "ask_count": new_ask_count,
                    },
                )
                self.store.append_task_event(
                    run_id,
                    task.id,
                    {
                        "type": "needs_input",
                        "task_id": task.id,
                        **parsed_question.to_dict(),
                        "__timestamp": parsed_question.asked_at or utc_now_iso(),
                    },
                )
                manifest.results[task.id] = suspended
                self.store.save_manifest(manifest)
            with contextlib.suppress(Exception):
                notify_run_needs_input(manifest, task.id, parsed_question, config)
            return suspended

        step_report = parse_castrun_report(proc_res.response_text or "")
        report_diff_check = (
            cross_check_report_diff(step_report, changed_files)
            if step_report is not None
            else None
        )
        report_blocked = (
            step_report is not None
            and step_report.get("status") == "blocked"
            and not proc_res.is_error
        )

        verify_exit_code: int | None = None
        verify_output = ""
        if verify_cmd and not proc_res.is_error and not report_blocked:
            verify_exit_code, verify_output = self._run_verify_cmd(
                verify_cmd, Path(primary_exec_dir), extra_env
            )
        verify_error_kind = _classify_verify_error(verify_exit_code, verify_output)

        rolled_back = False
        rollback_errors: list[str] = []
        if verify_exit_code not in (None, 0) and task.rollback_on_verify_fail:
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "failed.patch").write_text("\n".join(diff_chunks), encoding="utf-8")
            if checkpoints_created:
                restored_any = False
                for repo_name, ckpt_path in checkpoints_created.items():
                    try:
                        restore_git_checkpoint(ckpt_path)
                        restored_any = True
                    except Exception as rb_exc:
                        rollback_errors.append(f"{repo_name}: {rb_exc}")
                rolled_back = restored_any and not rollback_errors

        if report_blocked:
            status = "failed"
            blocked_notes = (step_report.get("notes") or "").strip() if step_report else ""
            task_error: str | None = (
                f"Worker circuit-breaker blocked: {blocked_notes or 'no reason provided'}"
            )
        else:
            status = _final_task_status(
                proc_res.is_error,
                verify_exit_code,
                verify_strict or task.rollback_on_verify_fail,
            )
            task_error = proc_res.error_message
        if rollback_errors:
            rb_msg = "Auto-rollback failed: " + "; ".join(rollback_errors)
            task_error = f"{task_error}\n{rb_msg}" if task_error else rb_msg

        result = TaskResult(
            task_id=task.id,
            status=status,
            worker=active_worker,
            model=active_model,
            session_id=proc_res.session_id,
            exit_code=proc_res.exit_code,
            duration_seconds=proc_res.duration_seconds,
            response_summary=proc_res.response_text[:4000],
            worktrees=worktrees_created,
            base_heads=base_heads,
            changed_files=changed_files,
            out_of_bounds_files=out_of_bounds,
            read_repo_violations=read_violations,
            verify_exit_code=verify_exit_code,
            verify_output=verify_output,
            verify_error_kind=verify_error_kind,
            rate_limited=proc_res.rate_limited,
            fallback_from=fallback_from,
            error=task_error,
            usage=total_usage,
            attempts=attempts,
            touched_files=touched_files,
            read_only_violation=read_only_violation,
            checkpoints=checkpoints_created,
            rolled_back=rolled_back,
            pending_question=None,
            ask_history=prev_ask_history,
            ask_count=prev_ask_count,
            effort=active_effort,
            step_report=step_report,
            report_diff_check=report_diff_check,
        )

        async with manifest_lock:
            self.store.save_task_summary(run_id, result)
            self.store.save_task_status(
                run_id,
                task.id,
                {
                    "task_id": task.id,
                    "status": status,
                    "worker": active_worker,
                    "model": active_model,
                    "started_at": started_at,
                    "updated_at": time.time(),
                },
            )
            manifest.results[task.id] = result
            self.store.save_manifest(manifest)

        return result

    def _mark_run_interrupted(
        self,
        run_id: str,
        manifest: RunManifest,
        route_by_id: dict[str, RouteDecision],
        reason: str,
    ) -> None:
        """Mark unfinished tasks and the run manifest as failed and persist before lock release."""
        active_statuses = {"queued", "running", "pending"}
        now_ts = time.time()
        for task in manifest.plan.tasks:
            existing = manifest.results.get(task.id)
            if existing is not None and existing.status not in active_statuses:
                continue
            route = route_by_id.get(task.id)
            live = self.store.load_task_status(run_id, task.id) or {}
            worker = str(live.get("worker") or (route.worker if route else "-"))
            model = str(live.get("model") or (route.model if route else "-"))
            started_at = live.get("started_at")
            duration = 0.0
            if started_at is not None and not isinstance(started_at, bool):
                try:
                    start_ts = float(started_at)
                    if start_ts > 0:
                        duration = round(max(0.0, now_ts - start_ts), 3)
                except (TypeError, ValueError):
                    pass
            failed_res = TaskResult(
                task_id=task.id,
                status="failed",
                worker=worker,
                model=model,
                duration_seconds=duration,
                error=reason,
            )
            manifest.results[task.id] = failed_res
            self.store.save_task_summary(run_id, failed_res)
            if live or existing is not None:
                self.store.save_task_status(
                    run_id,
                    task.id,
                    {
                        **live,
                        "task_id": task.id,
                        "status": "failed",
                        "worker": worker,
                        "model": model,
                        "started_at": live.get("started_at", now_ts),
                        "updated_at": now_ts,
                        "error": reason,
                    },
                )
        manifest.status = "failed"
        self.store.save_manifest(manifest)

    async def run_plan_async(
        self,
        plan: PlanSpec,
        run_id: str | None = None,
        overrides: dict[str, dict[str, Any]] | None = None,
        refresh_quota: bool = False,
        origin: str = "",
        allow_concurrent: bool = False,
    ) -> RunManifest:
        """Execute a dispatch plan asynchronously respecting depends_on DAG and resource locks."""
        if (origin or "").strip():
            effective_origin = resolve_origin(origin)
            if effective_origin != self.origin:
                self.origin = effective_origin
                self.store = RunStore(home_override=self.home_override, origin=effective_origin)
                self.wt_manager = WorktreeManager(
                    home_override=self.home_override, origin=effective_origin
                )
        config = load_config(self.home_override, origin=self.origin)
        _, routes = self.resolve_plan(plan, refresh_quota=refresh_quota, overrides=overrides)
        route_by_id = {r.task_id: r for r in routes}
        task_by_id = {
            t.id: apply_role_defaults(t, config, (overrides or {}).get(t.id))[0]
            for t in plan.tasks
        }

        actual_run_id = run_id or make_run_id(plan.run_name)
        workspace_lock: WorkspaceRunLock | None = None
        if not allow_concurrent:
            effective_plan = PlanSpec(
                run_name=plan.run_name,
                tasks=[task_by_id[t.id] for t in plan.tasks],
            )
            direct_repos = collect_direct_write_repos(effective_plan, routes, config)
            if direct_repos:
                workspace_lock = WorkspaceRunLock(
                    direct_repos,
                    run_id=actual_run_id,
                    run_name=plan.run_name,
                    origin=self.origin,
                    home_override=self.home_override,
                )
                workspace_lock.acquire()

        manifest: RunManifest | None = None
        running: dict[str, asyncio.Task[TaskResult]] = {}
        inprocess_key = (str(self.store.runs_root), actual_run_id)
        with _ACTIVE_INPROCESS_RUNS_LOCK:
            _ACTIVE_INPROCESS_RUNS.add(inprocess_key)
        try:
            manifest = self.store.init_run(
                actual_run_id, plan, routes, status="running", origin=self.origin
            )
            self.store.save_runner_pid(actual_run_id, os.getpid())

            locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
            manifest_lock = asyncio.Lock()
            poll_interval = _reply_poll_interval(config)

            pending = set(task_by_id.keys())
            completed_ok: set[str] = set()
            failed_ids: set[str] = set()
            needs_input_ids: set[str] = set()

            while True:
                for tid in sorted(needs_input_ids):
                    consumed = await self._consume_pending_reply_for_dag(
                        actual_run_id,
                        tid,
                        task_by_id[tid],
                        manifest,
                        manifest_lock,
                    )
                    if consumed is None:
                        continue
                    needs_input_ids.remove(tid)
                    action_kind, followup_prompt, escalate_flag = consumed
                    if action_kind == "abort":
                        failed_ids.add(tid)
                    else:
                        running[tid] = asyncio.create_task(
                            self.resume_task_async(
                                actual_run_id,
                                tid,
                                followup_prompt,
                                escalate=escalate_flag,
                                manifest=manifest,
                                manifest_lock=manifest_lock,
                                locks=locks,
                            )
                        )

                # Propagate skips transitively through dependency chains before checking ready tasks
                while True:
                    blocked_now = [
                        tid
                        for tid in sorted(pending)
                        if any(d in failed_ids for d in task_by_id[tid].depends_on)
                    ]
                    if not blocked_now:
                        break
                    for tid in blocked_now:
                        pending.remove(tid)
                        failed_ids.add(tid)
                        route = route_by_id[tid]
                        skipped_res = TaskResult(
                            task_id=tid,
                            status="skipped",
                            worker=route.worker,
                            model=route.model,
                            error="Skipped because an upstream dependency failed",
                        )
                        async with manifest_lock:
                            manifest.results[tid] = skipped_res
                            self.store.save_task_summary(actual_run_id, skipped_res)
                            self.store.save_manifest(manifest)

                ready_now = [
                    tid
                    for tid in sorted(pending)
                    if all(d in completed_ok for d in task_by_id[tid].depends_on)
                ]

                for tid in ready_now:
                    pending.remove(tid)
                    running[tid] = asyncio.create_task(
                        self._execute_single_task(
                            actual_run_id,
                            task_by_id[tid],
                            route_by_id[tid],
                            manifest,
                            config,
                            locks,
                            manifest_lock,
                        )
                    )

                if not running:
                    break

                wait_timeout = poll_interval if needs_input_ids else None
                done, _ = await asyncio.wait(
                    running.values(),
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for done_task in done:
                    finished_tid = next(k for k, v in running.items() if v is done_task)
                    del running[finished_tid]
                    try:
                        res = done_task.result()
                        if res.status == "completed":
                            completed_ok.add(finished_tid)
                        elif res.status == "needs_input":
                            needs_input_ids.add(finished_tid)
                        else:
                            failed_ids.add(finished_tid)
                    except Exception as exc:
                        failed_ids.add(finished_tid)
                        route = route_by_id[finished_tid]
                        err_res = TaskResult(
                            task_id=finished_tid,
                            status="failed",
                            worker=route.worker,
                            model=route.model,
                            error=str(exc),
                        )
                        async with manifest_lock:
                            manifest.results[finished_tid] = err_res
                            self.store.save_task_summary(actual_run_id, err_res)
                            self.store.save_manifest(manifest)

            has_needs_input = bool(needs_input_ids) or any(
                r.status == "needs_input" for r in manifest.results.values()
            )
            if has_needs_input:
                manifest.status = "needs_input"
            else:
                still_open = any(
                    manifest.results.get(t.id) is None
                    or manifest.results[t.id].status != "completed"
                    for t in plan.tasks
                )
                manifest.status = "completed_with_errors" if (failed_ids or still_open) else "completed"
            self.store.save_manifest(manifest)
            if manifest.status != "needs_input":
                self._maybe_auto_archive_best_effort()
            return manifest
        except (asyncio.CancelledError, KeyboardInterrupt) as exc:
            for active_task in running.values():
                if not active_task.done():
                    active_task.cancel()
            if running:
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(
                        asyncio.gather(*running.values(), return_exceptions=True),
                        timeout=2.0,
                    )
            if manifest is not None:
                reason = (
                    "Interrupted by KeyboardInterrupt"
                    if isinstance(exc, KeyboardInterrupt)
                    else "Run cancelled before completion"
                )
                self._mark_run_interrupted(actual_run_id, manifest, route_by_id, reason)
            raise
        finally:
            with _ACTIVE_INPROCESS_RUNS_LOCK:
                _ACTIVE_INPROCESS_RUNS.discard(inprocess_key)
            if workspace_lock is not None:
                workspace_lock.release()

    def run_plan(
        self,
        plan: PlanSpec,
        run_id: str | None = None,
        overrides: dict[str, dict[str, Any]] | None = None,
        refresh_quota: bool = False,
        origin: str = "",
        allow_concurrent: bool = False,
    ) -> RunManifest:
        """Synchronous wrapper around run_plan_async."""
        return asyncio.run(
            self.run_plan_async(
                plan=plan,
                run_id=run_id,
                overrides=overrides,
                refresh_quota=refresh_quota,
                origin=origin,
                allow_concurrent=allow_concurrent,
            )
        )

    async def resume_run_async(
        self,
        run_id: str,
        *,
        include_verify_failed: bool = True,
        refresh_quota: bool = False,
        allow_concurrent: bool = False,
    ) -> RunManifest:
        """Re-run failed or interrupted tasks and downstream dependents in the same run directory."""
        manifest = self.store.load_manifest(run_id)
        plan_path = self.store.run_dir(run_id) / "plan.json"
        if plan_path.is_file():
            manifest.plan = PlanSpec.from_dict(json.loads(plan_path.read_text(encoding="utf-8")))
        plan = manifest.plan
        config = load_config(self.home_override, origin=self.origin)

        route_by_id = {r.task_id: r for r in manifest.routes}
        if refresh_quota or any(t.id not in route_by_id for t in plan.tasks):
            _, routes = self.resolve_plan(plan, refresh_quota=refresh_quota)
            fresh = {r.task_id: r for r in routes}
            if refresh_quota:
                route_by_id = fresh
            else:
                for tid, route in fresh.items():
                    route_by_id.setdefault(tid, route)
        manifest.routes = [route_by_id[t.id] for t in plan.tasks if t.id in route_by_id]
        task_by_id = {t.id: apply_role_defaults(t, config)[0] for t in plan.tasks}
        rerun = _tasks_to_rerun(plan.tasks, manifest.results, include_verify_failed)

        workspace_lock: WorkspaceRunLock | None = None
        if not allow_concurrent and rerun:
            effective_plan = PlanSpec(
                run_name=plan.run_name,
                tasks=[task_by_id[t.id] for t in plan.tasks],
            )
            direct_repos = collect_direct_write_repos(
                effective_plan,
                manifest.routes,
                config,
                task_ids=rerun,
            )
            if direct_repos:
                workspace_lock = WorkspaceRunLock(
                    direct_repos,
                    run_id=run_id,
                    run_name=manifest.run_name,
                    origin=self.origin,
                    home_override=self.home_override,
                )
                workspace_lock.acquire()

        running: dict[str, asyncio.Task[TaskResult]] = {}
        inprocess_key = (str(self.store.runs_root), run_id)
        with _ACTIVE_INPROCESS_RUNS_LOCK:
            _ACTIVE_INPROCESS_RUNS.add(inprocess_key)
        try:
            initial_needs_input_ids = {
                t.id
                for t in plan.tasks
                if (r := manifest.results.get(t.id)) is not None and r.status == "needs_input"
            }
            for tid in rerun - initial_needs_input_ids:
                manifest.results.pop(tid, None)
                self.store.clear_task_runtime_state(run_id, tid)

            manifest.status = "running"
            self.store.save_manifest(manifest)
            self.store.save_runner_pid(run_id, os.getpid())

            locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
            manifest_lock = asyncio.Lock()
            poll_interval = _reply_poll_interval(config)
            needs_input_ids: set[str] = set(initial_needs_input_ids)
            pending = set(rerun) - initial_needs_input_ids
            completed_ok: set[str] = {tid for tid in task_by_id if tid not in rerun}
            failed_ids: set[str] = set()

            while True:
                for tid in sorted(needs_input_ids):
                    consumed = await self._consume_pending_reply_for_dag(
                        run_id,
                        tid,
                        task_by_id[tid],
                        manifest,
                        manifest_lock,
                    )
                    if consumed is None:
                        continue
                    needs_input_ids.remove(tid)
                    action_kind, followup_prompt, escalate_flag = consumed
                    if action_kind == "abort":
                        failed_ids.add(tid)
                    else:
                        running[tid] = asyncio.create_task(
                            self.resume_task_async(
                                run_id,
                                tid,
                                followup_prompt,
                                escalate=escalate_flag,
                                manifest=manifest,
                                manifest_lock=manifest_lock,
                                locks=locks,
                            )
                        )

                while True:
                    blocked_now = [
                        tid
                        for tid in sorted(pending)
                        if any(d in failed_ids for d in task_by_id[tid].depends_on)
                    ]
                    if not blocked_now:
                        break
                    for tid in blocked_now:
                        pending.remove(tid)
                        failed_ids.add(tid)
                        route = route_by_id[tid]
                        skipped_res = TaskResult(
                            task_id=tid,
                            status="skipped",
                            worker=route.worker,
                            model=route.model,
                            error="Skipped because an upstream dependency failed",
                        )
                        async with manifest_lock:
                            manifest.results[tid] = skipped_res
                            self.store.save_task_summary(run_id, skipped_res)
                            self.store.save_manifest(manifest)

                ready_now = [
                    tid
                    for tid in sorted(pending)
                    if all(d in completed_ok for d in task_by_id[tid].depends_on)
                ]

                for tid in ready_now:
                    pending.remove(tid)
                    running[tid] = asyncio.create_task(
                        self._execute_single_task(
                            run_id,
                            task_by_id[tid],
                            route_by_id[tid],
                            manifest,
                            config,
                            locks,
                            manifest_lock,
                        )
                    )

                if not running:
                    break

                wait_timeout = poll_interval if needs_input_ids else None
                done, _ = await asyncio.wait(
                    running.values(),
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for done_task in done:
                    finished_tid = next(k for k, v in running.items() if v is done_task)
                    del running[finished_tid]
                    try:
                        res = done_task.result()
                        if res.status == "completed":
                            completed_ok.add(finished_tid)
                        elif res.status == "needs_input":
                            needs_input_ids.add(finished_tid)
                        else:
                            failed_ids.add(finished_tid)
                    except Exception as exc:
                        failed_ids.add(finished_tid)
                        route = route_by_id[finished_tid]
                        err_res = TaskResult(
                            task_id=finished_tid,
                            status="failed",
                            worker=route.worker,
                            model=route.model,
                            error=str(exc),
                        )
                        async with manifest_lock:
                            manifest.results[finished_tid] = err_res
                            self.store.save_task_summary(run_id, err_res)
                            self.store.save_manifest(manifest)

            has_needs_input = bool(needs_input_ids) or any(
                r.status == "needs_input" for r in manifest.results.values()
            )
            if has_needs_input:
                manifest.status = "needs_input"
                self.store.save_manifest(manifest)
            else:
                still_open = any(
                    manifest.results.get(t.id) is None
                    or manifest.results[t.id].status != "completed"
                    for t in plan.tasks
                )
                manifest.status = "completed_with_errors" if (failed_ids or still_open) else "completed"
                self.store.save_manifest(manifest)
                _stamp_manifest_finished_at(self.store, manifest)
                self._maybe_auto_archive_best_effort()
            return manifest
        except (asyncio.CancelledError, KeyboardInterrupt) as exc:
            for active_task in running.values():
                if not active_task.done():
                    active_task.cancel()
            if running:
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(
                        asyncio.gather(*running.values(), return_exceptions=True),
                        timeout=2.0,
                    )
            reason = (
                "Interrupted by KeyboardInterrupt"
                if isinstance(exc, KeyboardInterrupt)
                else "Run cancelled before completion"
            )
            self._mark_run_interrupted(run_id, manifest, route_by_id, reason)
            raise
        finally:
            with _ACTIVE_INPROCESS_RUNS_LOCK:
                _ACTIVE_INPROCESS_RUNS.discard(inprocess_key)
            if workspace_lock is not None:
                workspace_lock.release()

    def resume_run(
        self,
        run_id: str,
        *,
        include_verify_failed: bool = True,
        refresh_quota: bool = False,
        allow_concurrent: bool = False,
    ) -> RunManifest:
        """Synchronous wrapper around resume_run_async."""
        return asyncio.run(
            self.resume_run_async(
                run_id,
                include_verify_failed=include_verify_failed,
                refresh_quota=refresh_quota,
                allow_concurrent=allow_concurrent,
            )
        )

    async def _consume_pending_reply_for_dag(
        self,
        run_id: str,
        task_id: str,
        task: TaskSpec,
        manifest: RunManifest,
        manifest_lock: asyncio.Lock,
    ) -> tuple[str, str, bool] | None:
        """Consume reply.json for a needs_input task under manifest_lock."""
        async with manifest_lock:
            reply_payload = self.store.load_pending_reply(run_id, task_id)
            if reply_payload is None:
                return None

            cur_res = manifest.results.get(task_id)
            if cur_res is None:
                self.store.clear_pending_reply(run_id, task_id)
                return None

            if bool(reply_payload.get("abort", False)):
                cur_res.status = "cancelled"
                cur_res.pending_question = None
                self.store.clear_pending_reply(run_id, task_id)
                self.store.save_task_summary(run_id, cur_res)
                prev_live = self.store.load_task_status(run_id, task_id) or {}
                self.store.save_task_status(
                    run_id,
                    task_id,
                    {
                        **prev_live,
                        "task_id": task_id,
                        "status": "cancelled",
                        "worker": cur_res.worker,
                        "model": cur_res.model,
                        "pending_question": None,
                        "ask_count": cur_res.ask_count,
                        "updated_at": time.time(),
                    },
                )
                manifest.results[task_id] = cur_res
                self.store.save_manifest(manifest)
                return ("abort", "", False)

            answered_q: TaskQuestion | None = None
            raw_q = reply_payload.get("question")
            if isinstance(raw_q, dict) and raw_q.get("ask_id") and raw_q.get("question"):
                answered_q = TaskQuestion.from_dict(raw_q)
                history = list(cur_res.ask_history or [])
                replaced = False
                for idx_h, item in enumerate(history):
                    if item.ask_id == answered_q.ask_id:
                        history[idx_h] = answered_q
                        replaced = True
                        break
                if not replaced:
                    history.append(answered_q)
                cur_res.ask_history = history
                cur_res.pending_question = None
            elif cur_res.pending_question is not None:
                resolved_text, selected_opt_id = resolve_reply_payload(
                    cur_res.pending_question,
                    answer=reply_payload.get("answer"),
                    option_id=reply_payload.get("option_id") or reply_payload.get("selected_option"),
                )
                replied_at = str(reply_payload.get("replied_at") or utc_now_iso())
                replied_by = str(reply_payload.get("replied_by") or "cli")
                answered_q = TaskQuestion.from_dict(cur_res.pending_question.to_dict())
                answered_q.answer = resolved_text
                answered_q.selected_option = selected_opt_id
                answered_q.replied_at = replied_at
                answered_q.replied_by = replied_by
                cur_res.ask_history = [*list(cur_res.ask_history or []), answered_q]
                cur_res.pending_question = None
                self.store.append_task_event(
                    run_id,
                    task_id,
                    {
                        "type": "user_reply",
                        "task_id": task_id,
                        "ask_id": answered_q.ask_id,
                        "round": answered_q.round,
                        "question": answered_q.question,
                        "answer": resolved_text,
                        "selected_option": selected_opt_id,
                        "escalate": bool(reply_payload.get("escalate", False)),
                        "replied_at": replied_at,
                        "replied_by": replied_by,
                        "__timestamp": replied_at,
                    },
                )
            elif cur_res.ask_history:
                answered_q = cur_res.ask_history[-1]

            self.store.clear_pending_reply(run_id, task_id)
            self.store.save_task_summary(run_id, cur_res)
            manifest.results[task_id] = cur_res
            self.store.save_manifest(manifest)

            if answered_q is not None:
                remaining_asks = max(0, int(task.max_asks) - int(cur_res.ask_count))
                followup_prompt = build_reply_followup_prompt(
                    answered_q,
                    remaining_asks=remaining_asks,
                )
            else:
                followup_prompt = str(reply_payload.get("answer") or "请继续执行任务。")
            escalate = bool(reply_payload.get("escalate", False))
            return ("resume", followup_prompt, escalate)

    def _is_live_runner(self, run_id: str, manifest: RunManifest) -> tuple[bool, int | None]:
        """Return (is_live, pid) when an active runner process (excluding inactive self) is running."""
        if manifest.status != "running":
            return False, None
        run_key = (str(self.store.runs_root), run_id)
        with _ACTIVE_INPROCESS_RUNS_LOCK:
            in_process_active = run_key in _ACTIVE_INPROCESS_RUNS
        runner_pid = self.store.load_runner_pid(run_id)
        if in_process_active:
            return True, runner_pid or os.getpid()
        if (
            runner_pid is not None
            and runner_pid != os.getpid()
            and platform_utils.pid_alive(runner_pid)
        ):
            return True, runner_pid
        return False, None

    def reply_task(
        self,
        run_id: str,
        task_id: str | None = None,
        *,
        answer: str | None = None,
        option_id: str | None = None,
        abort: bool = False,
        escalate: bool = False,
        replied_by: str = "cli",
        detach: bool = False,
    ) -> dict[str, Any]:
        """Deliver a user reply (or abort) to a task waiting in needs_input state."""
        config = load_config(self.home_override, origin=self.origin)
        manifest = self.store.load_manifest(run_id)
        plan_path = self.store.run_dir(run_id) / "plan.json"
        if plan_path.is_file():
            manifest.plan = PlanSpec.from_dict(json.loads(plan_path.read_text(encoding="utf-8")))

        ordered_plan_ids = [t.id for t in manifest.plan.tasks]
        if task_id is None or not str(task_id).strip():
            waiting_ids: list[str] = [
                tid
                for tid in ordered_plan_ids
                if (r := manifest.results.get(tid)) is not None and r.status == "needs_input"
            ]
            for tid, r in manifest.results.items():
                if r.status == "needs_input" and tid not in waiting_ids:
                    waiting_ids.append(tid)
            if not waiting_ids:
                raise ValueError(f"Run '{run_id}' has no tasks waiting in 'needs_input' status.")
            if len(waiting_ids) > 1:
                raise ValueError(
                    f"Run '{run_id}' has multiple tasks in 'needs_input' status "
                    f"({', '.join(waiting_ids)}); specify task_id explicitly."
                )
            target_task_id = waiting_ids[0]
        else:
            target_task_id = str(task_id).strip()
            known_ids = set(ordered_plan_ids) | set(manifest.results.keys())
            if target_task_id not in known_ids:
                raise ValueError(f"Task '{target_task_id}' not found in run '{run_id}'.")
            cur = manifest.results.get(target_task_id)
            if cur is None or cur.status != "needs_input":
                cur_status = cur.status if cur is not None else "pending"
                raise ValueError(
                    f"Task '{target_task_id}' in run '{run_id}' is in status '{cur_status}', "
                    "expected 'needs_input'."
                )

        res = manifest.results[target_task_id]
        orig_task = next((t for t in manifest.plan.tasks if t.id == target_task_id), None)
        task = apply_role_defaults(orig_task, config)[0] if orig_task is not None else None
        clean_replied_by = str(replied_by or "cli").strip() or "cli"
        replied_at = utc_now_iso()
        is_live, live_pid = self._is_live_runner(run_id, manifest)

        if abort:
            prev_q = res.pending_question
            res.status = "cancelled"
            res.pending_question = None
            manifest.results[target_task_id] = res
            self.store.save_task_summary(run_id, res)
            prev_live = self.store.load_task_status(run_id, target_task_id) or {}
            self.store.save_task_status(
                run_id,
                target_task_id,
                {
                    **prev_live,
                    "task_id": target_task_id,
                    "status": "cancelled",
                    "worker": res.worker,
                    "model": res.model,
                    "pending_question": None,
                    "ask_count": res.ask_count,
                    "updated_at": time.time(),
                },
            )
            self.store.append_task_event(
                run_id,
                target_task_id,
                {
                    "type": "user_reply",
                    "task_id": target_task_id,
                    "ask_id": prev_q.ask_id if prev_q else None,
                    "round": prev_q.round if prev_q else res.ask_count,
                    "abort": True,
                    "replied_at": replied_at,
                    "replied_by": clean_replied_by,
                    "__timestamp": replied_at,
                },
            )
            if is_live:
                self.store.save_pending_reply(
                    run_id,
                    target_task_id,
                    {
                        "run_id": run_id,
                        "task_id": target_task_id,
                        "abort": True,
                        "replied_at": replied_at,
                        "replied_by": clean_replied_by,
                    },
                )
            else:
                self.store.clear_pending_reply(run_id, target_task_id)
                route_by_id = {r.task_id: r for r in manifest.routes}
                failed_like = {
                    tid
                    for tid, r in manifest.results.items()
                    if r.status in ("failed", "verify_failed", "skipped", "cancelled")
                }
                while True:
                    progressed = False
                    for t_item in manifest.plan.tasks:
                        if t_item.id in manifest.results:
                            continue
                        if any(dep in failed_like for dep in t_item.depends_on):
                            r_dec = route_by_id.get(t_item.id)
                            skipped_res = TaskResult(
                                task_id=t_item.id,
                                status="skipped",
                                worker=r_dec.worker if r_dec else "-",
                                model=r_dec.model if r_dec else "-",
                                error="Skipped because an upstream dependency was aborted",
                            )
                            manifest.results[t_item.id] = skipped_res
                            self.store.save_task_summary(run_id, skipped_res)
                            failed_like.add(t_item.id)
                            progressed = True
                    if not progressed:
                        break
                if any(r.status == "needs_input" for r in manifest.results.values()):
                    manifest.status = "needs_input"
                else:
                    all_ok = bool(manifest.plan.tasks) and all(
                        (r := manifest.results.get(t_item.id)) is not None
                        and r.status == "completed"
                        for t_item in manifest.plan.tasks
                    )
                    manifest.status = "completed" if all_ok else "completed_with_errors"
            self.store.save_manifest(manifest)
            return {
                "ok": True,
                "run_id": run_id,
                "task_id": target_task_id,
                "action": "aborted",
                "status": manifest.status,
            }

        is_read_only = bool(task.read_only) if task is not None else (manifest.mode == "cast")
        if not is_read_only and security.is_writes_paused(self.home_override):
            pause_state = security.get_writes_paused_state(self.home_override)
            reason = pause_state.get("reason") or "pause_writes enabled"
            raise PermissionError(
                f"Writes are paused ({reason}); blocked replying to writable task '{target_task_id}'."
            )

        if res.pending_question is None:
            raise ValueError(
                f"Task '{target_task_id}' in run '{run_id}' has no pending question."
            )

        resolved_text, selected_opt_id = resolve_reply_payload(
            res.pending_question,
            answer=answer,
            option_id=option_id,
        )

        answered_q = TaskQuestion.from_dict(res.pending_question.to_dict())
        answered_q.answer = resolved_text
        answered_q.selected_option = selected_opt_id
        answered_q.replied_at = replied_at
        answered_q.replied_by = clean_replied_by

        res.ask_history = [*list(res.ask_history or []), answered_q]
        res.pending_question = None
        manifest.results[target_task_id] = res

        reply_payload = {
            "run_id": run_id,
            "task_id": target_task_id,
            "ask_id": answered_q.ask_id,
            "round": answered_q.round,
            "question": answered_q.to_dict(),
            "answer": resolved_text,
            "selected_option": selected_opt_id,
            "escalate": bool(escalate),
            "replied_at": replied_at,
            "replied_by": clean_replied_by,
        }
        self.store.save_pending_reply(run_id, target_task_id, reply_payload)
        self.store.append_task_event(
            run_id,
            target_task_id,
            {
                "type": "user_reply",
                "task_id": target_task_id,
                "ask_id": answered_q.ask_id,
                "round": answered_q.round,
                "question": answered_q.question,
                "answer": resolved_text,
                "selected_option": selected_opt_id,
                "escalate": bool(escalate),
                "replied_at": replied_at,
                "replied_by": clean_replied_by,
                "__timestamp": replied_at,
            },
        )
        self.store.save_task_summary(run_id, res)
        prev_live = self.store.load_task_status(run_id, target_task_id) or {}
        self.store.save_task_status(
            run_id,
            target_task_id,
            {
                **prev_live,
                "task_id": target_task_id,
                "status": res.status,
                "worker": res.worker,
                "model": res.model,
                "pending_question": None,
                "ask_count": res.ask_count,
                "updated_at": time.time(),
            },
        )
        self.store.save_manifest(manifest)

        if is_live:
            return {
                "ok": True,
                "run_id": run_id,
                "task_id": target_task_id,
                "action": "signaled_live_runner",
                "status": manifest.status,
                "pid": live_pid,
                "answer": resolved_text,
                "selected_option": selected_opt_id,
            }

        if detach:
            log_path = self.store.run_dir(run_id) / "runner.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            repo_root = str(Path(__file__).resolve().parent.parent)
            child_env = os.environ.copy()
            existing_pp = child_env.get("PYTHONPATH", "")
            child_env["PYTHONPATH"] = (
                f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else repo_root
            )
            if self.home_override is not None:
                child_env["CASTRUN_HOME"] = str(Path(self.home_override).expanduser().resolve())
            cmd = [
                sys.executable,
                "-m",
                "castrun.cli",
                "resume-run",
                run_id,
                "--origin",
                self.origin,
            ]
            if self.trust_repo_hooks:
                cmd.append("--trust-repo-hooks")
            with log_path.open("a", encoding="utf-8") as log_f:
                proc = subprocess.Popen(
                    cmd,
                    env=child_env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_f,
                    stderr=log_f,
                    **platform_utils.subprocess_group_kwargs(detached=True),
                )
            self.store.save_runner_pid(run_id, proc.pid)
            return {
                "ok": True,
                "run_id": run_id,
                "task_id": target_task_id,
                "action": "spawned_resume_run",
                "status": manifest.status,
                "pid": proc.pid,
                "answer": resolved_text,
                "selected_option": selected_opt_id,
            }

        resumed_manifest = self.resume_run(run_id)
        return {
            "ok": True,
            "run_id": run_id,
            "task_id": target_task_id,
            "action": "resumed_run",
            "status": resumed_manifest.status,
            "answer": resolved_text,
            "selected_option": selected_opt_id,
        }

    async def resume_task_async(
        self,
        run_id: str,
        task_id: str,
        prompt: str,
        escalate: bool = False,
        worker: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        fresh: bool = False,
        *,
        manifest: RunManifest | None = None,
        manifest_lock: asyncio.Lock | None = None,
        locks: dict[str, asyncio.Lock] | None = None,
    ) -> TaskResult:
        """Resume an existing task session or escalate to the configured escalation track."""
        config = load_config(self.home_override, origin=self.origin)
        own_manifest = manifest is None
        effective_lock = manifest_lock if manifest_lock is not None else asyncio.Lock()
        if manifest is None:
            manifest = self.store.load_manifest(run_id)

        async with effective_lock:
            task = next((t for t in manifest.plan.tasks if t.id == task_id), None)
            route = next((r for r in manifest.routes if r.task_id == task_id), None)
            prev_res = manifest.results.get(task_id)
        if task is None or route is None or prev_res is None:
            raise KeyError(f"Task '{task_id}' not found in run '{run_id}'")

        task, _ = apply_role_defaults(task, config)
        prev_ask_count = int(prev_res.ask_count or 0)
        prev_ask_history = list(prev_res.ask_history or [])
        effective_allow_ask = resolve_effective_allow_ask(task, config, mode=manifest.mode)

        if not task.read_only and security.is_writes_paused(self.home_override):
            pause_state = security.get_writes_paused_state(self.home_override)
            reason = pause_state.get("reason") or "pause_writes enabled"
            err_msg = f"Writes are paused ({reason}); blocked resuming writable task '{task_id}'"
            blocked = TaskResult(
                task_id=task_id,
                status="failed",
                worker=worker or prev_res.worker,
                model=model or prev_res.model,
                session_id=prev_res.session_id,
                worktrees=prev_res.worktrees,
                base_heads=prev_res.base_heads,
                checkpoints=dict(prev_res.checkpoints),
                rolled_back=prev_res.rolled_back,
                error=err_msg,
                usage=dict(prev_res.usage or {}),
                attempts=list(prev_res.attempts or []),
                pending_question=prev_res.pending_question,
                ask_history=prev_ask_history,
                ask_count=prev_ask_count,
                effort=prev_res.effort,
            )
            now_ts = time.time()
            async with effective_lock:
                manifest.results[task_id] = blocked
                if own_manifest:
                    manifest.status = "completed_with_errors"
                self.store.save_task_summary(run_id, blocked)
                self.store.save_task_status(
                    run_id,
                    task_id,
                    {
                        "task_id": task_id,
                        "status": blocked.status,
                        "worker": blocked.worker,
                        "model": blocked.model,
                        "started_at": now_ts,
                        "updated_at": now_ts,
                        "error": err_msg,
                    },
                )
                self.store.save_manifest(manifest)
            return blocked

        ws_info = resolve_target(task.workspace, config)
        write_repo_objs, read_repo_objs = _resolve_task_repos(ws_info, task)

        exec_write_dirs: dict[str, str] = {}
        non_git_snapshots: dict[str, dict[str, tuple[int, int]]] = {}
        for repo in write_repo_objs:
            if repo.name in prev_res.worktrees:
                exec_write_dirs[repo.name] = prev_res.worktrees[repo.name]
            else:
                exec_write_dirs[repo.name] = repo.path
            if not repo.is_git:
                non_git_snapshots[repo.name] = _snapshot_non_git_dir(exec_write_dirs[repo.name])

        exec_read_dirs = {r.name: r.path for r in read_repo_objs}
        primary_exec_dir = (
            exec_write_dirs[write_repo_objs[0].name]
            if write_repo_objs
            else ws_info.repos[0].path
        )
        fs_guard_snapshots = (
            _capture_read_only_snapshots(
                primary_exec_dir,
                [exec_write_dirs[r.name] for r in write_repo_objs if r.name in exec_write_dirs],
            )
            if task.read_only
            else []
        )
        add_dirs = [p for p in [*exec_write_dirs.values(), *exec_read_dirs.values()] if p != primary_exec_dir]
        for ext_dir in _collect_external_context_dirs(
            task.context_files, [primary_exec_dir, *add_dirs]
        ):
            if ext_dir not in add_dirs:
                add_dirs.append(ext_dir)

        extra_env: dict[str, str] = {}
        if not task.read_only:
            for repo in write_repo_objs:
                venv_dir = Path(repo.path) / ".venv"
                if venv_dir.is_dir():
                    extra_env["VIRTUAL_ENV"] = str(venv_dir)
                    if self.trust_repo_hooks:
                        venv_bin = platform_utils.venv_bin_dir(venv_dir)
                        if venv_bin.is_dir():
                            extra_env["PATH"] = f"{venv_bin}{os.pathsep}{os.environ.get('PATH', '')}"
        if "npm_config_registry" not in extra_env:
            extra_env.update(
                _resolve_npm_registry_env(route.track, [r.path for r in write_repo_objs], config)
            )

        # Snapshot verify_cmd BEFORE invoking the worker so a compromised worker cannot tamper with .castrun.json
        verify_cmd, verify_strict = _resolve_verify(
            task,
            write_repo_objs,
            primary_exec_dir,
            home_override=self.home_override,
            trust_repo_hooks=self.trust_repo_hooks,
        )

        target_worker = worker or prev_res.worker
        target_model = model or prev_res.model
        resume_sid: str | None = prev_res.session_id
        effective_prompt = prompt
        resume_profile = (
            "strong"
            if escalate
            else (
                task.profile
                or str(config.get("tracks", {}).get(route.track, {}).get("default_profile", "fast"))
            )
        )

        if escalate:
            tracks_cfg = config.get("tracks") or {}
            cur_track_cfg = tracks_cfg.get(route.track) or {}
            esc_track = str(cur_track_cfg.get("escalate_track") or "hard")
            if esc_track not in tracks_cfg:
                esc_track = route.track if route.track in tracks_cfg else str(config.get("default_track", "default"))
            esc_task = TaskSpec.from_dict(
                {**task.to_dict(), "track": esc_track, "profile": "strong", "worker": worker, "model": model}
            )
            needs_agy = task_may_use_antigravity(esc_task, esc_track, config)
            quota = get_quota_snapshot(
                config,
                force_refresh=False,
                home_override=self.home_override,
                fetch=needs_agy,
            )
            esc_route = choose_route(
                task=esc_task,
                track_name=esc_track,
                track_reason=f"返工升级至 {esc_track} 赛道",
                quota=quota,
                config=config,
                workspace_path=route.workspace_path,
                primary_repo=primary_exec_dir,
                write_repos=route.write_repos,
                read_repos=route.read_repos,
                isolation=route.isolation,
            )
            target_worker = esc_route.worker
            target_model = esc_route.model
            raw_target_effort = (
                effort
                if effort is not None
                else _resolve_worker_option(task.effort, target_worker, "strong", "effort", config)
            )
        elif worker and worker != prev_res.worker:
            target_model = model or resolve_model_for_worker(worker, task.profile or "fast", None, config)
            raw_target_effort = (
                effort
                if effort is not None
                else _resolve_worker_option(
                    task.effort, target_worker, resume_profile, "effort", config
                )
            )
        else:
            if effort is not None:
                raw_target_effort = effort
            elif model and model != prev_res.model:
                raw_target_effort = (
                    prev_res.effort
                    if prev_res.effort is not None
                    else _resolve_worker_option(
                        task.effort, target_worker, resume_profile, "effort", config
                    )
                )
            else:
                # Plain same-config resume: lock effort to previous attempt
                raw_target_effort = prev_res.effort

        target_effort, _clamp_reason = clamp_effort_for_model(
            raw_target_effort, target_model, config
        )
        prev_eff_norm = (prev_res.effort or "").strip().lower() or None
        target_eff_norm = (target_effort or "").strip().lower() or None
        must_reset_session = (
            bool(fresh)
            or bool(escalate)
            or (target_worker != prev_res.worker)
            or (target_model != prev_res.model)
            or (target_eff_norm != prev_eff_norm)
        )
        if must_reset_session:
            resume_sid = None
            header = (
                f"[Escalated Follow-up for Task {task_id}]"
                if escalate
                else f"[Fresh Session Follow-up for Task {task_id}]"
            )
            prev_effort_str = f", effort={prev_res.effort}" if prev_res.effort else ""
            prior_notes_parts: list[str] = []
            if isinstance(prev_res.step_report, dict) and prev_res.step_report.get("notes"):
                prior_notes_parts.append(str(prev_res.step_report["notes"]))
            if prev_res.error or prev_res.verify_output:
                prior_notes_parts.append(str(prev_res.error or prev_res.verify_output))
            prior_notes = "\n".join(prior_notes_parts) or "无"
            raw_diff_path = getattr(prev_res, "diff_path", None)
            if raw_diff_path:
                prev_diff_path: str | None = str(raw_diff_path).strip() or None
            else:
                candidate_diff = self.store.task_dir(run_id, task_id) / "diff.patch"
                prev_diff_path = str(candidate_diff) if candidate_diff.is_file() else None
            diff_line = f"上一轮 Diff 文件：{prev_diff_path}\n" if prev_diff_path else ""
            effective_prompt = (
                f"{header}\n"
                f"上一轮由 {prev_res.worker} ({prev_res.model}{prev_effort_str}) 执行，状态：{prev_res.status}。\n"
                f"已有改动文件：{prev_res.changed_files}\n"
                f"{diff_line}"
                f"上一轮摘要/报错/验证输出：{prior_notes}\n\n"
                f"原始任务要求：\n{task.prompt}\n\n"
                f"本轮修复要求：\n{prompt}"
            )

        if (
            resume_sid is None
            and effective_allow_ask
            and task.max_asks > 0
            and prev_ask_count < task.max_asks
        ):
            ask_section = build_ask_prompt_section(
                max_asks=task.max_asks,
                ask_count=prev_ask_count,
            )
            if ask_section:
                effective_prompt = f"{effective_prompt}\n\n{ask_section}"

        tdir = self.store.task_dir(run_id, task_id)
        fs_guard_snapshots = (
            _capture_read_only_snapshots(
                primary_exec_dir,
                [exec_write_dirs[r.name] for r in write_repo_objs if r.name in exec_write_dirs],
            )
            if task.read_only
            else []
        )
        runner = get_runner(target_worker, home_override=self.home_override)
        _first_to, _idle_to = _watchdog_for(target_worker, config)
        ctx = RunContext(
            first_activity_timeout=_first_to,
            idle_timeout=_idle_to,
            task_id=task_id,
            prompt=effective_prompt,
            primary_dir=primary_exec_dir,
            add_dirs=add_dirs,
            model=target_model,
            timeout_seconds=_effective_timeout(task, config, at_least_default=True),
            max_turns=task.max_turns,
            read_only=task.read_only,
            enable_mcp=task.enable_mcp,
            extra_env=extra_env,
            context_window=_resolve_worker_option(
                task.context_window, target_worker, resume_profile, "context_window", config
            ),
            effort=target_effort,
            title=prompt or task.prompt,
        )
        ev_path = tdir / "events.resume.jsonl"
        er_path = tdir / "stderr.resume.log"
        if ev_path.exists():
            r_idx = 2
            while (tdir / f"events.resume{r_idx}.jsonl").exists():
                r_idx += 1
            ev_path = tdir / f"events.resume{r_idx}.jsonl"
            er_path = tdir / f"stderr.resume{r_idx}.log"

        sorted_locks = (
            [locks[name] for name in sorted(set(task.resource_locks))]
            if locks is not None
            else []
        )
        started_at = time.time()
        async with _AsyncMultiLock(sorted_locks):
            async with effective_lock:
                self.store.save_task_status(
                    run_id,
                    task_id,
                    {
                        "task_id": task_id,
                        "status": "running",
                        "worker": target_worker,
                        "model": target_model,
                        "started_at": started_at,
                        "updated_at": started_at,
                    },
                )
            proc_res = await execute_process(
                runner,
                ctx,
                ev_path,
                er_path,
                resume_session_id=resume_sid,
            )

        changed_files: dict[str, list[str]] = {}
        out_of_bounds: dict[str, list[str]] = {}
        diff_chunks: list[str] = []
        for repo in write_repo_objs:
            exec_dir = exec_write_dirs[repo.name]
            try:
                if repo.name in non_git_snapshots:
                    c_new, oob_new = _diff_non_git_dir(
                        exec_dir,
                        non_git_snapshots[repo.name],
                        task.owned_paths,
                    )
                    c_files = sorted(set(prev_res.changed_files.get(repo.name, [])) | set(c_new))
                    oob_files = sorted(
                        set(prev_res.out_of_bounds_files.get(repo.name, [])) | set(oob_new)
                    )
                    patch = ""
                else:
                    c_files, oob_files, patch = collect_diff_and_audit(
                        work_path=exec_dir,
                        base_head=prev_res.base_heads.get(repo.name),
                        owned_paths=task.owned_paths,
                    )
                if c_files:
                    changed_files[repo.name] = c_files
                if oob_files:
                    out_of_bounds[repo.name] = oob_files
                if patch.strip():
                    diff_chunks.append(f"### Repo: {repo.name} ({exec_dir}) ###\n{patch}")
            except Exception as audit_exc:
                diff_chunks.append(
                    f"### Repo: {repo.name} ({exec_dir}) ###\n"
                    f"# Warning: failed to collect diff for repo {repo.name}: {audit_exc}\n"
                )

        touched_files: list[str] = []
        read_only_violation = False
        if task.read_only and fs_guard_snapshots:
            touched_files, read_only_violation = _diff_read_only_snapshots(
                fs_guard_snapshots, diff_chunks
            )

        self.store.save_task_diff(run_id, task_id, "\n".join(diff_chunks))

        resume_usage = dict(getattr(proc_res, "usage", {}) or {})
        combined_attempts = list(prev_res.attempts or [])
        combined_attempts.append(
            {
                "worker": target_worker,
                "model": target_model,
                "duration_seconds": proc_res.duration_seconds,
                "ok": not proc_res.is_error,
                "stalled": proc_res.stalled,
                "error": proc_res.error_message,
                "resumed": True,
                "usage": resume_usage,
            }
        )
        combined_usage = merge_usage(prev_res.usage, resume_usage, accumulate=True)

        parsed_question: TaskQuestion | None = None
        if (
            effective_allow_ask
            and prev_ask_count < task.max_asks
            and not proc_res.is_error
            and proc_res.exit_code == 0
        ):
            parsed_question = parse_castrun_ask(
                proc_res.response_text or "",
                ask_round=prev_ask_count + 1,
            )

        if parsed_question is not None:
            new_ask_count = prev_ask_count + 1
            suspended = TaskResult(
                task_id=task_id,
                status="needs_input",
                worker=target_worker,
                model=target_model,
                session_id=proc_res.session_id or resume_sid,
                exit_code=proc_res.exit_code,
                duration_seconds=proc_res.duration_seconds,
                response_summary=proc_res.response_text[:4000],
                worktrees=prev_res.worktrees,
                base_heads=prev_res.base_heads,
                changed_files=changed_files,
                out_of_bounds_files=out_of_bounds,
                read_repo_violations=prev_res.read_repo_violations,
                verify_exit_code=None,
                verify_output="",
                verify_error_kind=None,
                rate_limited=proc_res.rate_limited,
                fallback_from=prev_res.fallback_from,
                error=None,
                usage=combined_usage,
                attempts=combined_attempts,
                touched_files=touched_files,
                read_only_violation=read_only_violation,
                checkpoints=dict(prev_res.checkpoints),
                rolled_back=False,
                pending_question=parsed_question,
                ask_history=prev_ask_history,
                ask_count=new_ask_count,
                effort=target_effort,
            )
            async with effective_lock:
                manifest.results[task_id] = suspended
                if own_manifest:
                    manifest.status = "needs_input"
                self.store.save_task_summary(run_id, suspended)
                self.store.save_task_status(
                    run_id,
                    task_id,
                    {
                        "task_id": task_id,
                        "status": "needs_input",
                        "worker": target_worker,
                        "model": target_model,
                        "started_at": started_at,
                        "updated_at": time.time(),
                        "pending_question": parsed_question.to_dict(),
                        "ask_count": new_ask_count,
                    },
                )
                self.store.append_task_event(
                    run_id,
                    task_id,
                    {
                        "type": "needs_input",
                        "task_id": task_id,
                        **parsed_question.to_dict(),
                        "__timestamp": parsed_question.asked_at or utc_now_iso(),
                    },
                )
                self.store.save_manifest(manifest)
            with contextlib.suppress(Exception):
                notify_run_needs_input(manifest, task_id, parsed_question, config)
            return suspended

        step_report = parse_castrun_report(proc_res.response_text or "")
        report_diff_check = (
            cross_check_report_diff(step_report, changed_files)
            if step_report is not None
            else None
        )
        report_blocked = (
            step_report is not None
            and step_report.get("status") == "blocked"
            and not proc_res.is_error
        )

        verify_exit_code: int | None = None
        verify_output = ""
        if verify_cmd and not proc_res.is_error and not report_blocked:
            verify_exit_code, verify_output = self._run_verify_cmd(
                verify_cmd, Path(primary_exec_dir), extra_env
            )
        verify_error_kind = _classify_verify_error(verify_exit_code, verify_output)

        rolled_back = False
        rollback_errors: list[str] = []
        if verify_exit_code not in (None, 0) and task.rollback_on_verify_fail:
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "failed.patch").write_text("\n".join(diff_chunks), encoding="utf-8")
            if prev_res.checkpoints:
                restored_any = False
                for repo_name, ckpt_path in prev_res.checkpoints.items():
                    try:
                        restore_git_checkpoint(ckpt_path)
                        restored_any = True
                    except Exception as rb_exc:
                        rollback_errors.append(f"{repo_name}: {rb_exc}")
                rolled_back = restored_any and not rollback_errors

        if report_blocked:
            status = "failed"
            blocked_notes = (step_report.get("notes") or "").strip() if step_report else ""
            task_error = (
                f"Worker circuit-breaker blocked: {blocked_notes or 'no reason provided'}"
            )
        else:
            status = _final_task_status(
                proc_res.is_error,
                verify_exit_code,
                verify_strict or task.rollback_on_verify_fail,
            )
            task_error = proc_res.error_message
        if rollback_errors:
            rb_msg = "Auto-rollback failed: " + "; ".join(rollback_errors)
            task_error = f"{task_error}\n{rb_msg}" if task_error else rb_msg

        updated = TaskResult(
            task_id=task_id,
            status=status,
            worker=target_worker,
            model=target_model,
            session_id=proc_res.session_id or resume_sid,
            exit_code=proc_res.exit_code,
            duration_seconds=proc_res.duration_seconds,
            response_summary=proc_res.response_text[:4000],
            worktrees=prev_res.worktrees,
            base_heads=prev_res.base_heads,
            changed_files=changed_files,
            out_of_bounds_files=out_of_bounds,
            read_repo_violations=prev_res.read_repo_violations,
            verify_exit_code=verify_exit_code,
            verify_output=verify_output,
            verify_error_kind=verify_error_kind,
            rate_limited=proc_res.rate_limited,
            fallback_from=prev_res.fallback_from,
            error=task_error,
            usage=combined_usage,
            attempts=combined_attempts,
            touched_files=touched_files,
            read_only_violation=read_only_violation,
            checkpoints=dict(prev_res.checkpoints),
            rolled_back=rolled_back,
            pending_question=None,
            ask_history=prev_ask_history,
            ask_count=prev_ask_count,
            effort=target_effort,
            step_report=step_report,
            report_diff_check=report_diff_check,
        )
        async with effective_lock:
            manifest.results[task_id] = updated
            if own_manifest:
                if any(r.status == "needs_input" for r in manifest.results.values()):
                    manifest.status = "needs_input"
                else:
                    all_plan_ok = all(
                        (res := manifest.results.get(t.id)) is not None
                        and res.status == "completed"
                        for t in manifest.plan.tasks
                    )
                    all_results_ok = all(
                        r.status == "completed" for r in manifest.results.values()
                    )
                    manifest.status = (
                        "completed"
                        if (all_plan_ok and all_results_ok)
                        else "completed_with_errors"
                    )
            self.store.save_task_summary(run_id, updated)
            self.store.save_task_status(
                run_id,
                task_id,
                {
                    "task_id": task_id,
                    "status": status,
                    "worker": target_worker,
                    "model": target_model,
                    "started_at": started_at,
                    "updated_at": time.time(),
                },
            )
            self.store.save_manifest(manifest)
        return updated

    def resume_task(
        self,
        run_id: str,
        task_id: str,
        prompt: str,
        escalate: bool = False,
        worker: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        fresh: bool = False,
    ) -> TaskResult:
        """Synchronous wrapper around resume_task_async."""
        return asyncio.run(
            self.resume_task_async(
                run_id=run_id,
                task_id=task_id,
                prompt=prompt,
                escalate=escalate,
                worker=worker,
                model=model,
                effort=effort,
                fresh=fresh,
            )
        )

    def reverify_task(
        self,
        run_id: str,
        task_id: str,
        *,
        cmd: str | None = None,
        update_plan: bool = False,
    ) -> TaskResult:
        """Re-run only the local verify command for an existing task without invoking any worker."""
        config = load_config(self.home_override, origin=self.origin)
        manifest = self.store.load_manifest(run_id)
        plan_path = self.store.run_dir(run_id) / "plan.json"
        if plan_path.is_file():
            manifest.plan = PlanSpec.from_dict(json.loads(plan_path.read_text(encoding="utf-8")))

        orig_task = next((t for t in manifest.plan.tasks if t.id == task_id), None)
        prev_res = manifest.results.get(task_id)
        if orig_task is None or prev_res is None:
            raise KeyError(f"Task '{task_id}' not found in run '{run_id}'")

        task, _ = apply_role_defaults(orig_task, config)
        ws_info = resolve_target(task.workspace, config)
        write_repo_objs, _read_repo_objs = _resolve_task_repos(ws_info, task)

        if write_repo_objs:
            primary_repo = write_repo_objs[0]
            wt_dir = prev_res.worktrees.get(primary_repo.name)
            if wt_dir and Path(wt_dir).is_dir():
                primary_exec_dir = wt_dir
            else:
                primary_exec_dir = primary_repo.path
        elif ws_info.repos:
            primary_repo = ws_info.repos[0]
            wt_dir = prev_res.worktrees.get(primary_repo.name)
            if wt_dir and Path(wt_dir).is_dir():
                primary_exec_dir = wt_dir
            else:
                primary_exec_dir = primary_repo.path
        elif ws_info.workspace_file:
            primary_exec_dir = str(Path(ws_info.workspace_file).parent)
        else:
            primary_exec_dir = task.workspace

        resolved_cmd, verify_strict = _resolve_verify(
            task,
            write_repo_objs,
            primary_exec_dir,
            home_override=self.home_override,
            trust_repo_hooks=self.trust_repo_hooks,
        )
        explicit_cmd = cmd.strip() if isinstance(cmd, str) and cmd.strip() else None
        if explicit_cmd:
            effective_cmd = adapt_npx_command(explicit_cmd, primary_exec_dir)
        else:
            effective_cmd = resolved_cmd
        if not effective_cmd:
            raise ValueError(f"No verify command configured for task '{task_id}' in run '{run_id}'")

        if explicit_cmd and update_plan:
            orig_task.verify_cmd = explicit_cmd
            atomic_write_json(plan_path, manifest.plan.to_dict())

        started_at = time.time()
        verify_exit_code, verify_output = self._run_verify_cmd(
            effective_cmd, Path(primary_exec_dir), {}
        )
        verify_error_kind = _classify_verify_error(verify_exit_code, verify_output)

        strict_effective = bool(verify_strict or task.rollback_on_verify_fail)
        worker_succeeded = (
            prev_res.exit_code in (0, None)
            and prev_res.status in ("verify_failed", "completed")
        )
        if worker_succeeded:
            if verify_exit_code == 0:
                new_status = "completed"
            elif strict_effective:
                new_status = "verify_failed"
            else:
                new_status = prev_res.status
        else:
            new_status = prev_res.status

        updated = TaskResult(
            task_id=prev_res.task_id,
            status=new_status,
            worker=prev_res.worker,
            model=prev_res.model,
            session_id=prev_res.session_id,
            exit_code=prev_res.exit_code,
            duration_seconds=prev_res.duration_seconds,
            response_summary=prev_res.response_summary,
            worktrees=dict(prev_res.worktrees),
            base_heads=dict(prev_res.base_heads),
            changed_files={k: list(v) for k, v in prev_res.changed_files.items()},
            out_of_bounds_files={k: list(v) for k, v in prev_res.out_of_bounds_files.items()},
            read_repo_violations={k: list(v) for k, v in prev_res.read_repo_violations.items()},
            verify_exit_code=verify_exit_code,
            verify_output=verify_output,
            verify_error_kind=verify_error_kind,
            rate_limited=prev_res.rate_limited,
            fallback_from=prev_res.fallback_from,
            error=prev_res.error,
            usage=dict(prev_res.usage),
            attempts=list(prev_res.attempts),
            touched_files=list(prev_res.touched_files),
            read_only_violation=prev_res.read_only_violation,
            checkpoints=dict(prev_res.checkpoints),
            rolled_back=prev_res.rolled_back,
            pending_question=prev_res.pending_question,
            ask_history=list(prev_res.ask_history),
            ask_count=prev_res.ask_count,
        )

        manifest.results[task_id] = updated
        if any(r.status == "needs_input" for r in manifest.results.values()):
            manifest.status = "needs_input"
        else:
            all_plan_ok = all(
                (res := manifest.results.get(t.id)) is not None and res.status == "completed"
                for t in manifest.plan.tasks
            )
            all_results_ok = all(r.status == "completed" for r in manifest.results.values())
            manifest.status = (
                "completed" if (all_plan_ok and all_results_ok) else "completed_with_errors"
            )

        self.store.save_task_summary(run_id, updated)
        prev_status_payload = self.store.load_task_status(run_id, task_id) or {}
        now_ts = time.time()
        self.store.save_task_status(
            run_id,
            task_id,
            {
                **prev_status_payload,
                "task_id": task_id,
                "status": new_status,
                "worker": updated.worker,
                "model": updated.model,
                "started_at": prev_status_payload.get("started_at", started_at),
                "updated_at": now_ts,
            },
        )
        self.store.save_manifest(manifest)
        return updated

    @staticmethod
    def _collect_diagnostics(tdir: Path, tail_lines: int = 15) -> dict[str, Any]:
        """Bundle stderr tail + last meaningful events so failures need a single inspect call."""
        diag: dict[str, Any] = {}
        files = sorted(tdir.glob("stderr*.log"))
        stderr_tails: dict[str, str] = {}
        for f in files:
            txt = f.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                stderr_tails[f.name] = "\n".join(txt.splitlines()[-tail_lines:])[-2000:]
        diag["stderr_tail"] = stderr_tails
        events: dict[str, list[str]] = {}
        for f in sorted(tdir.glob("events*.jsonl")):
            brief: list[str] = []
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    obj = json.loads(line)
                except Exception:
                    brief.append(line[:200])
                    continue
                typ = obj.get("type")
                if typ == "system":
                    brief.append(f"system/{obj.get('subtype')} model={obj.get('model')}")
                elif typ == "result":
                    brief.append(
                        f"result/{obj.get('subtype')} is_error={obj.get('is_error')} "
                        f"{str(obj.get('result') or obj.get('error') or '')[:200]}"
                    )
                else:
                    brief.append(f"{typ}: {line[:160]}")
            events[f.name] = brief[-8:] if brief else ["<empty: worker produced no events>"]
        diag["event_tail"] = events
        return diag

    def _maybe_auto_archive_best_effort(self) -> None:
        """Low-frequency terminal-state auto-archive hook; never breaks run completion."""
        try:
            from .archive import maybe_run_auto_archive

            maybe_run_auto_archive(
                home_override=self.home_override,
                origin=self.origin,
                operator_surface="engine",
            )
        except Exception:
            pass

    def inspect_run(self, run_id: str, task_id: str | None = None) -> dict[str, Any]:
        """Return structured inspection payload for a run or single task."""
        manifest = self.store.load_manifest(run_id)
        routes_map = {r.task_id: r.to_dict() for r in manifest.routes}
        items: list[dict[str, Any]] = []
        for tid, res in manifest.results.items():
            if task_id and tid != task_id:
                continue
            tdir = self.store.task_dir(run_id, tid)
            diagnostics = (
                self._collect_diagnostics(tdir) if res.status in ("failed", "verify_failed") else None
            )
            items.append(
                {
                    "diagnostics": diagnostics,
                    "task_id": tid,
                    "route": routes_map.get(tid),
                    "result": res.to_dict(),
                    "diff_path": str(tdir / "diff.patch"),
                    "events_path": str(tdir / "events.jsonl"),
                    "stderr_path": str(tdir / "stderr.log"),
                }
            )
        return {
            "run_id": manifest.run_id,
            "run_name": manifest.run_name,
            "status": manifest.status,
            "tasks": items,
        }

    def merge_run(self, run_id: str, task_ids: list[str] | None = None) -> list[dict[str, Any]]:
        """Merge completed worktree task branches back into their origin repositories."""
        config = load_config(self.home_override, origin=self.origin)
        manifest = self.store.load_manifest(run_id)
        target_ids = set(task_ids) if task_ids else None
        reports: list[dict[str, Any]] = []

        for task in manifest.plan.tasks:
            if target_ids and task.id not in target_ids:
                continue
            res = manifest.results.get(task.id)
            if not res or not res.worktrees or res.status == "needs_input":
                continue
            ws_info = resolve_target(task.workspace, config)
            repo_by_name = {r.name: r for r in ws_info.repos}
            for repo_name, wt_path in res.worktrees.items():
                repo = repo_by_name.get(repo_name)
                if not repo:
                    continue
                branch = self.wt_manager.branch_name(run_id, task.id, repo_name)
                changed = res.changed_files.get(repo_name, [])
                if changed:
                    c_ok, c_msg = self.wt_manager.commit_worktree_changes(
                        wt_path,
                        changed,
                        f"castrun: {run_id}/{task.id}",
                    )
                    if not c_ok:
                        reports.append(
                            {
                                "task_id": task.id,
                                "repo": repo_name,
                                "branch": branch,
                                "merged": False,
                                "message": f"Auto-commit in worktree failed: {c_msg}",
                            }
                        )
                        continue
                ok, msg = self.wt_manager.merge_worktree_branch(repo.path, branch)
                reports.append(
                    {
                        "task_id": task.id,
                        "repo": repo_name,
                        "branch": branch,
                        "merged": ok,
                        "message": msg,
                    }
                )
        return reports

    def rollback_run(
        self,
        run_id: str,
        task_id: str | None = None,
        repo: str | None = None,
    ) -> dict[str, Any]:
        """Restore direct-mode checkpoints for a run (or specific task/repo) and return a report."""
        manifest = self.store.load_manifest(run_id)
        known_tids = {t.id for t in manifest.plan.tasks} | set(manifest.results.keys())
        if task_id is not None and task_id not in known_tids:
            raise KeyError(f"Task '{task_id}' not found in run '{run_id}'")

        # Roll back tasks in reverse plan order so earlier snapshots win on shared repos
        ordered_tids: list[str] = [t.id for t in reversed(manifest.plan.tasks)]
        for tid in manifest.results:
            if tid not in ordered_tids:
                ordered_tids.append(tid)
        if task_id is not None:
            ordered_tids = [tid for tid in ordered_tids if tid == task_id]

        items: list[dict[str, Any]] = []
        errors: list[str] = []
        manifest_dirty = False

        checkpoints_root = self.store.run_dir(run_id) / "checkpoints"
        for tid in ordered_tids:
            res = manifest.results.get(tid)
            ckpt_map: dict[str, str] = dict(res.checkpoints) if res and res.checkpoints else {}
            if not ckpt_map:
                ckpt_dir = security.ensure_within_dir(
                    checkpoints_root,
                    checkpoints_root / security.validate_safe_id(tid, label="task_id"),
                    label="checkpoint_dir",
                )
                if ckpt_dir.is_dir():
                    for candidate in sorted(ckpt_dir.glob("*.json")):
                        if candidate.name.startswith("pre-rollback-"):
                            continue
                        try:
                            meta = json.loads(candidate.read_text(encoding="utf-8"))
                            rname = str(meta.get("repo_name") or candidate.stem)
                        except Exception:
                            rname = candidate.stem
                        ckpt_map[rname] = str(candidate)

            if repo is not None:
                ckpt_map = {k: v for k, v in ckpt_map.items() if k == repo}
            if not ckpt_map:
                continue

            task_restored_any = False
            task_failed_any = False
            for repo_name, ckpt_path in ckpt_map.items():
                try:
                    safe_ckpt_path = security.ensure_within_dir(
                        checkpoints_root,
                        ckpt_path,
                        label="checkpoint_path",
                    )
                    rep = restore_git_checkpoint(safe_ckpt_path)
                    items.append(
                        {
                            "task_id": tid,
                            "repo": repo_name,
                            "checkpoint_path": ckpt_path,
                            "restored": True,
                            "pre_rollback_checkpoint": rep.get("pre_rollback_checkpoint"),
                            "head_sha": rep.get("head_sha"),
                            "branch": rep.get("branch"),
                            "restored_stash": bool(rep.get("restored_stash", False)),
                            "restored_untracked_count": int(rep.get("restored_untracked_count", 0)),
                            "error": None,
                        }
                    )
                    task_restored_any = True
                except Exception as exc:
                    msg = f"{tid}/{repo_name}: {exc}"
                    errors.append(msg)
                    items.append(
                        {
                            "task_id": tid,
                            "repo": repo_name,
                            "checkpoint_path": ckpt_path,
                            "restored": False,
                            "pre_rollback_checkpoint": None,
                            "head_sha": None,
                            "branch": None,
                            "restored_stash": False,
                            "restored_untracked_count": 0,
                            "error": str(exc),
                        }
                    )
                    task_failed_any = True

            if res is not None and task_restored_any and not task_failed_any:
                res.rolled_back = True
                self.store.save_task_summary(run_id, res)
                manifest_dirty = True

        if manifest_dirty:
            self.store.save_manifest(manifest)

        if not items and not errors:
            scope = f"run '{run_id}'"
            if task_id:
                scope += f" task '{task_id}'"
            if repo:
                scope += f" repo '{repo}'"
            errors.append(f"No checkpoints found for {scope}")

        return {
            "run_id": run_id,
            "task_id": task_id,
            "repo": repo,
            "ok": bool(items) and not errors,
            "rolled_back_count": sum(1 for it in items if it["restored"]),
            "results": items,
            "errors": errors,
        }

    def cleanup_run(self, run_id: str, keep_branches: bool = False) -> list[str]:
        """Remove temporary git worktrees (and optionally branches) created for a run."""
        config = load_config(self.home_override, origin=self.origin)
        manifest = self.store.load_manifest(run_id)
        errors: list[str] = []

        for task in manifest.plan.tasks:
            res = manifest.results.get(task.id)
            if not res or not res.worktrees or res.status == "needs_input":
                continue
            ws_info = resolve_target(task.workspace, config)
            repo_by_name = {r.name: r for r in ws_info.repos}
            for repo_name, wt_path in res.worktrees.items():
                repo = repo_by_name.get(repo_name)
                if not repo:
                    continue
                branch = self.wt_manager.branch_name(run_id, task.id, repo_name)
                errors.extend(
                    self.wt_manager.remove_worktree(
                        repo.path,
                        wt_path,
                        branch_name=branch,
                        delete_branch=not keep_branches,
                    )
                )
        return errors


class _DevServerStartError(RuntimeError):
    """Raised when a managed dev_server fails to start or become ready."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent urllib from following 3xx redirects when probing readiness."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _is_loopback_hostname(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_dev_server_url(url: str, *, require_loopback: bool = True) -> None:
    """Validate that a dev_server ready_url uses http/https and targets loopback."""
    raw = str(url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(
            f"Invalid dev_server ready_url {url!r}: only http/https URLs with a hostname are allowed"
        )
    if require_loopback and not _is_loopback_hostname(parsed.hostname):
        raise ValueError(
            f"Invalid dev_server ready_url {url!r}: only loopback hostnames (localhost, 127.0.0.1, ::1) are allowed"
        )


def probe_http_ready(url: str, timeout: float = 2.0) -> bool:
    """Probe an HTTP(S) endpoint without proxies or redirect following.

    Returns True for any HTTP status in [200, 500) (including 302/401/403/404),
    and False for 5xx responses, connection failures, or timeouts.
    """
    validate_dev_server_url(url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    req = urllib.request.Request(url, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None:
                status = resp.getcode()
            return status is not None and 200 <= int(status) < 500
    except urllib.error.HTTPError as exc:
        try:
            code = int(exc.code)
        finally:
            try:
                exc.close()
            except Exception:
                pass
        return 200 <= code < 500
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


async def _terminate_process_group(
    proc: asyncio.subprocess.Process,
    grace_seconds: float = 3.0,
) -> None:
    """Terminate an entire process group/tree via platform_utils."""
    await platform_utils.terminate_async_process_group(proc, grace_seconds=grace_seconds)


async def _pump_redacted_log(
    stream: asyncio.StreamReader | None,
    log_path: Path,
    tail_lines: deque[str],
) -> None:
    """Drain subprocess output continuously, redact secrets, write to log_path, and retain tail."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as fh:
        if stream is None:
            return
        while True:
            try:
                raw = await stream.readline()
            except ValueError:
                raw = await stream.read(65536)
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace")
            redacted = security.redact_secrets(line)
            fh.write(redacted)
            fh.flush()
            tail_lines.append(redacted.rstrip("\r\n"))


@contextlib.asynccontextmanager
async def _managed_dev_server(
    spec: DevServerSpec,
    primary_exec_dir: str | Path,
    task_dir: Path,
    base_env: dict[str, str] | None = None,
):
    """Manage a dev_server lifecycle: probe reuse, process-group start, redacted logs, and cleanup."""
    validate_dev_server_url(spec.ready_url)

    base_dir = security.assert_safe_path(Path(primary_exec_dir).expanduser().resolve())
    if spec.cwd:
        cwd_candidate = Path(spec.cwd).expanduser()
        work_dir = (
            cwd_candidate.resolve()
            if cwd_candidate.is_absolute()
            else (base_dir / cwd_candidate).resolve()
        )
        work_dir = security.assert_safe_path(work_dir)
    else:
        work_dir = base_dir

    if await asyncio.to_thread(probe_http_ready, spec.ready_url, 2.0):
        yield {"reused": True, "url": spec.ready_url, "log_path": None}
        return

    from .runtime_env import augment_toolchain_path

    child_env = sanitize_child_python_env(os.environ)
    if base_env:
        child_env.update(base_env)
    if spec.env:
        child_env.update({str(k): str(v) for k, v in spec.env.items()})
    child_env = security.protect_runtime_env(child_env, os.environ)
    child_env["PATH"] = augment_toolchain_path(
        child_env.get("PATH"),
        home=child_env.get("HOME") or None,
    )

    log_path = Path(task_dir) / "dev_server.log"
    try:
        proc = await asyncio.create_subprocess_shell(
            spec.start_cmd,
            cwd=str(work_dir),
            env=child_env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            limit=1024 * 1024,
            **platform_utils.subprocess_group_kwargs(),
        )
    except OSError as exc:
        raise _DevServerStartError(
            f"Failed to start dev_server command {spec.start_cmd!r} in {work_dir}: {exc}"
        ) from exc

    tail_lines: deque[str] = deque(maxlen=40)
    pump_task = asyncio.create_task(_pump_redacted_log(proc.stdout, log_path, tail_lines))

    try:
        deadline = time.monotonic() + max(0.1, float(spec.ready_timeout_seconds))
        while True:
            probe_timeout = min(2.0, max(0.2, deadline - time.monotonic()))
            if await asyncio.to_thread(probe_http_ready, spec.ready_url, probe_timeout):
                break
            if proc.returncode is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(pump_task), timeout=2.0)
                except (asyncio.TimeoutError, Exception):
                    pass
                tail_text = "\n".join(tail_lines)[-2000:]
                msg = (
                    f"dev_server exited prematurely with code {proc.returncode} "
                    f"before {spec.ready_url} became ready (log: {log_path})"
                )
                if tail_text:
                    msg += f"\n--- dev_server.log tail ---\n{tail_text}"
                raise _DevServerStartError(msg)
            now = time.monotonic()
            if now >= deadline:
                await asyncio.sleep(0)
                tail_text = "\n".join(tail_lines)[-2000:]
                msg = (
                    f"dev_server timed out after {spec.ready_timeout_seconds}s "
                    f"waiting for {spec.ready_url} (log: {log_path})"
                )
                if tail_text:
                    msg += f"\n--- dev_server.log tail ---\n{tail_text}"
                raise _DevServerStartError(msg)
            await asyncio.sleep(min(0.5, max(0.05, deadline - now)))

        yield {"reused": False, "url": spec.ready_url, "log_path": str(log_path), "pid": proc.pid}
    finally:
        try:
            await _terminate_process_group(proc, grace_seconds=3.0)
        finally:
            if not pump_task.done():
                try:
                    await asyncio.wait_for(pump_task, timeout=2.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pump_task.cancel()
                    try:
                        await pump_task
                    except (asyncio.CancelledError, Exception):
                        pass
                except Exception:
                    pass


class _AsyncMultiLock:
    """Async context manager acquiring a pre-sorted list of asyncio.Locks."""

    def __init__(self, locks: list[asyncio.Lock]) -> None:
        self.locks = locks

    async def __aenter__(self) -> None:
        for lock in self.locks:
            await lock.acquire()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        for lock in reversed(self.locks):
            lock.release()
