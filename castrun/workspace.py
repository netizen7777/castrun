"""Workspace (.code-workspace), git repository inspection, and track resolution."""

from __future__ import annotations

import fnmatch
import os
import subprocess
from pathlib import Path
from typing import Any

from .config import load_repo_override, parse_jsonc
from .i18n import t
from .models import RepoInfo, TaskSpec, WorkspaceInfo


def _run_git(repo_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def inspect_repo(path: Path | str, name: str | None = None) -> RepoInfo:
    """Inspect a directory for git metadata (is_git, branch, HEAD, dirty)."""
    resolved = Path(path).expanduser().resolve()
    repo_name = name or resolved.name
    if not resolved.exists():
        return RepoInfo(name=repo_name, path=str(resolved), is_git=False)

    inside = _run_git(resolved, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return RepoInfo(name=repo_name, path=str(resolved), is_git=False)

    branch_res = _run_git(resolved, ["branch", "--show-current"])
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else None
    if not branch:
        head_short = _run_git(resolved, ["rev-parse", "--short", "HEAD"])
        branch = head_short.stdout.strip() if head_short.returncode == 0 else None

    head_res = _run_git(resolved, ["rev-parse", "HEAD"])
    head = head_res.stdout.strip() if head_res.returncode == 0 else None

    status_res = _run_git(resolved, ["status", "--porcelain"])
    dirty = bool(status_res.stdout.strip()) if status_res.returncode == 0 else False

    return RepoInfo(
        name=repo_name,
        path=str(resolved),
        is_git=True,
        branch=branch,
        head=head,
        dirty=dirty,
    )


def parse_code_workspace(
    file_path: Path | str,
    alias: str | None = None,
    track: str | None = None,
) -> WorkspaceInfo:
    """Parse a .code-workspace file and inspect every listed folder."""
    ws_path = Path(file_path).expanduser().resolve()
    if not ws_path.is_file():
        raise FileNotFoundError(f"Workspace file not found: {ws_path}")

    data = parse_jsonc(ws_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid .code-workspace JSON in {ws_path}")

    folders = data.get("folders", [])
    base_dir = ws_path.parent
    repos: list[RepoInfo] = []
    for folder in folders:
        if not isinstance(folder, dict) or "path" not in folder:
            continue
        raw_rel = os.path.expanduser(str(folder["path"]))
        folder_path = (base_dir / raw_rel).resolve()
        folder_name = str(folder.get("name") or folder_path.name)
        repos.append(inspect_repo(folder_path, name=folder_name))

    ws_alias = alias or ws_path.stem
    return WorkspaceInfo(
        alias=ws_alias,
        workspace_file=str(ws_path),
        track=track,
        repos=repos,
    )


def resolve_target(workspace_or_path: str, config: dict[str, Any]) -> WorkspaceInfo:
    """Resolve an alias, .code-workspace file path, or directory path to WorkspaceInfo."""
    workspaces = config.get("workspaces", {})
    if workspace_or_path in workspaces:
        entry = workspaces[workspace_or_path]
        if isinstance(entry, str):
            ws_path = entry
            ws_track = None
        else:
            ws_path = str(entry["path"])
            ws_track = entry.get("track")
        target = Path(ws_path).expanduser().resolve()
        if target.is_file() and target.name.endswith(".code-workspace"):
            return parse_code_workspace(target, alias=workspace_or_path, track=ws_track)
        return WorkspaceInfo(
            alias=workspace_or_path,
            workspace_file=None,
            track=ws_track,
            repos=[inspect_repo(target)],
        )

    candidate = Path(workspace_or_path).expanduser().resolve()
    if candidate.is_file() and candidate.name.endswith(".code-workspace"):
        # Check if registered under workspaces by resolved path
        matched_alias = candidate.stem
        matched_track = None
        for alias, entry in workspaces.items():
            entry_path = entry if isinstance(entry, str) else entry.get("path", "")
            if entry_path and Path(entry_path).expanduser().resolve() == candidate:
                matched_alias = alias
                if isinstance(entry, dict):
                    matched_track = entry.get("track")
                break
        return parse_code_workspace(candidate, alias=matched_alias, track=matched_track)

    if candidate.exists():
        return WorkspaceInfo(
            alias=candidate.name,
            workspace_file=None,
            track=None,
            repos=[inspect_repo(candidate)],
        )

    raise FileNotFoundError(
        f"Cannot resolve workspace '{workspace_or_path}': not a registered alias, "
        f".code-workspace file, or existing directory."
    )


def _match_path_rule(target_path: str, pattern: str) -> bool:
    norm_target = str(Path(target_path).expanduser().resolve())
    expanded = os.path.expanduser(pattern)
    if expanded.endswith("/**"):
        prefix = str(Path(expanded[:-3]).resolve())
        return norm_target == prefix or norm_target.startswith(prefix + os.sep)
    if expanded.endswith("/*"):
        prefix = str(Path(expanded[:-2]).resolve())
        return norm_target.startswith(prefix + os.sep)
    resolved_pattern = str(Path(expanded).resolve()) if not any(c in expanded for c in "*?[") else expanded
    return fnmatch.fnmatch(norm_target, resolved_pattern)


def select_task_repos(
    workspace_info: WorkspaceInfo,
    write_repo_names: list[str],
    read_repo_names: list[str],
) -> tuple[list[RepoInfo], list[RepoInfo]]:
    """Select writable and read-only RepoInfo lists from a resolved workspace."""
    by_name = {r.name: r for r in workspace_info.repos}
    by_path = {str(Path(r.path).resolve()): r for r in workspace_info.repos}

    def _find_repo(identifier: str) -> RepoInfo:
        if identifier in by_name:
            return by_name[identifier]
        resolved_id = str(Path(identifier).expanduser().resolve())
        if resolved_id in by_path:
            return by_path[resolved_id]
        # Allow matching basename if path passed
        for repo in workspace_info.repos:
            if Path(repo.path).name == identifier:
                return repo
        raise KeyError(
            f"Repo '{identifier}' not found in workspace '{workspace_info.alias}'. "
            f"Available: {[r.name for r in workspace_info.repos]}"
        )

    if write_repo_names:
        write_repos = [_find_repo(name) for name in write_repo_names]
    else:
        write_repos = list(workspace_info.repos)

    write_paths = {r.path for r in write_repos}
    if read_repo_names:
        read_repos = [_find_repo(name) for name in read_repo_names if _find_repo(name).path not in write_paths]
    else:
        # Automatically attach remaining workspace repos as read-only context
        read_repos = [r for r in workspace_info.repos if r.path not in write_paths]

    return write_repos, read_repos


def resolve_track(
    task: TaskSpec,
    workspace_info: WorkspaceInfo,
    write_repos: list[RepoInfo],
    config: dict[str, Any],
) -> tuple[str, str]:
    """Resolve effective track according to strict 5-level priority.

    Returns (track_name, source_reason).
    """
    # 1. Explicit task.track
    if task.track:
        return task.track, t("workspace.track.explicit")

    # 1.5. Origin isolation mode ignores repo/workspace/path track rules
    if config.get("ignore_track_rules", False):
        default_track = str(config.get("default_track", "default"))
        return default_track, t("workspace.track.origin_default")

    # 2. Per-repo .castrun.json override
    for repo in write_repos:
        override = load_repo_override(repo.path)
        if override.get("track"):
            return str(override["track"]), t("workspace.track.repo_override", repo=repo.name)

    # 3. Registered workspace track in config.json
    if workspace_info.track:
        return workspace_info.track, t("workspace.track.workspace_registered", alias=workspace_info.alias)

    # 4. Path rules matching write_repos or workspace_file
    candidates: list[str] = [r.path for r in write_repos]
    if workspace_info.workspace_file:
        candidates.append(workspace_info.workspace_file)
    for rule in config.get("path_rules", []):
        pattern = str(rule.get("match", ""))
        rule_track = rule.get("track")
        if not pattern or not rule_track:
            continue
        for cand in candidates:
            if _match_path_rule(cand, pattern):
                return str(rule_track), t("workspace.track.path_rule", pattern=pattern)

    # 5. Default track fallback
    default_track = str(config.get("default_track", "default"))
    return default_track, t("workspace.track.default_fallback")
