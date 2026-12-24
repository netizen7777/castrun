"""Read-only task filesystem snapshot and post-execution change verification guard."""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS: frozenset[str] = frozenset(
    {".git", "node_modules", ".venv", "__pycache__", ".pytest_cache"}
)


@dataclass
class DirSnapshot:
    """Point-in-time git or filesystem snapshot for read-only verification."""

    root: str
    is_git: bool
    head: str | None = None
    git_status: dict[str, str] = field(default_factory=dict)
    file_stats: dict[str, tuple[int, int]] = field(default_factory=dict)
    max_depth: int = 6
    max_files: int = 20000
    truncated: bool = False
    truncated_reason: str | None = None


def _git(repo_path: Path | str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), "-c", "core.quotePath=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _strip_git_quotes(path_str: str) -> str:
    s = path_str.rstrip("\r\n")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    return s


def _parse_porcelain_status(output: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in output.splitlines():
        if len(line) < 4:
            continue
        status_code = line[:2]
        raw_path = line[3:]
        if " -> " in raw_path and status_code[0] in ("R", "C"):
            _, new_path = raw_path.split(" -> ", 1)
            rel = _strip_git_quotes(new_path)
        else:
            rel = _strip_git_quotes(raw_path)
        if rel:
            entries[rel] = status_code
    return entries


def _is_sensitive_env_filename(name: str) -> bool:
    return name == ".env" or name.startswith(".env.")


def _collect_top_level_env_stats(
    scan_dir: Path,
    base_dir: Path,
    file_stats: dict[str, tuple[int, int]],
) -> None:
    """Record stat signatures for top-level .env and .env.* regular files."""
    try:
        entries = sorted(os.scandir(scan_dir), key=lambda e: e.name)
    except OSError:
        return
    for entry in entries:
        if not _is_sensitive_env_filename(entry.name):
            continue
        try:
            st = os.stat(entry.path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        try:
            rel = (scan_dir / entry.name).relative_to(base_dir).as_posix()
        except ValueError:
            rel = entry.name
        file_stats[rel] = (st.st_mtime_ns, st.st_size)


def capture_snapshot(
    root_dir: Path | str,
    *,
    max_depth: int = 6,
    max_files: int = 20000,
) -> DirSnapshot:
    """Capture a lightweight git or non-git directory snapshot before task execution."""
    root = Path(root_dir).resolve()
    if not root.is_dir():
        return DirSnapshot(
            root=str(root),
            is_git=False,
            max_depth=max_depth,
            max_files=max_files,
        )

    inside = _git(root, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode == 0 and inside.stdout.strip() == "true":
        head_res = _git(root, ["rev-parse", "HEAD"])
        head = head_res.stdout.strip() if head_res.returncode == 0 else None

        status_res = _git(root, ["status", "--porcelain=v1", "-uall"])
        git_status = _parse_porcelain_status(status_res.stdout) if status_res.returncode == 0 else {}

        top_res = _git(root, ["rev-parse", "--show-toplevel"])
        git_base = (
            Path(top_res.stdout.strip()).resolve()
            if top_res.returncode == 0 and top_res.stdout.strip()
            else root
        )

        file_stats: dict[str, tuple[int, int]] = {}
        for rel in git_status:
            target = git_base / rel
            try:
                st = target.stat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                file_stats[rel] = (st.st_mtime_ns, st.st_size)

        _collect_top_level_env_stats(git_base, git_base, file_stats)
        if root != git_base:
            _collect_top_level_env_stats(root, git_base, file_stats)

        return DirSnapshot(
            root=str(root),
            is_git=True,
            head=head,
            git_status=git_status,
            file_stats=file_stats,
            max_depth=max_depth,
            max_files=max_files,
        )

    file_stats = {}
    truncated_files = False
    truncated_depth = False
    for dirpath, dirnames, filenames in os.walk(root):
        if truncated_files:
            dirnames[:] = []
            break

        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir == ".":
            depth = 0
            prefix = ""
        else:
            parts = rel_dir.split(os.sep)
            depth = len(parts)
            prefix = "/".join(parts) + "/"

        kept_dirs = sorted(d for d in dirnames if d not in SKIP_DIRS)
        if depth >= max_depth:
            if kept_dirs:
                truncated_depth = True
            dirnames[:] = []
        else:
            dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            full_path = os.path.join(dirpath, fname)
            try:
                st = os.stat(full_path)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if len(file_stats) >= max_files:
                truncated_files = True
                dirnames[:] = []
                break
            file_stats[f"{prefix}{fname}"] = (st.st_mtime_ns, st.st_size)

        if truncated_files:
            dirnames[:] = []
            break

    reasons: list[str] = []
    if truncated_files:
        reasons.append(f"max_files ({max_files})")
    if truncated_depth:
        reasons.append(f"max_depth ({max_depth})")

    return DirSnapshot(
        root=str(root),
        is_git=False,
        file_stats=file_stats,
        max_depth=max_depth,
        max_files=max_files,
        truncated=bool(reasons),
        truncated_reason="; ".join(reasons) if reasons else None,
    )


def diff_snapshot(
    before: DirSnapshot,
    root_dir: Path | str | None = None,
) -> list[str]:
    """Compare current state against ``before`` and return sorted deduplicated touched files."""
    target_root = Path(root_dir).resolve() if root_dir is not None else Path(before.root).resolve()
    after = capture_snapshot(
        target_root,
        max_depth=before.max_depth,
        max_files=before.max_files,
    )
    touched: set[str] = set()

    if before.is_git and after.is_git:
        if before.head != after.head:
            if before.head and after.head:
                diff_res = _git(target_root, ["diff", "--name-only", before.head, after.head])
                if diff_res.returncode == 0:
                    for line in diff_res.stdout.splitlines():
                        p = _strip_git_quotes(line)
                        if p:
                            touched.add(p)
            elif after.head:
                ls_res = _git(target_root, ["ls-tree", "-r", "--name-only", after.head])
                if ls_res.returncode == 0:
                    for line in ls_res.stdout.splitlines():
                        p = _strip_git_quotes(line)
                        if p:
                            touched.add(p)
            elif before.head:
                ls_res = _git(target_root, ["ls-tree", "-r", "--name-only", before.head])
                if ls_res.returncode == 0:
                    for line in ls_res.stdout.splitlines():
                        p = _strip_git_quotes(line)
                        if p:
                            touched.add(p)

        for path in set(before.git_status) | set(after.git_status):
            if before.git_status.get(path) != after.git_status.get(path):
                touched.add(path)

        for path in set(before.file_stats) | set(after.file_stats):
            if before.file_stats.get(path) != after.file_stats.get(path):
                touched.add(path)
        return sorted(touched)

    for path in set(before.file_stats) | set(after.file_stats):
        if before.file_stats.get(path) != after.file_stats.get(path):
            touched.add(path)
    if before.git_status or after.git_status:
        for path in set(before.git_status) | set(after.git_status):
            if before.git_status.get(path) != after.git_status.get(path):
                touched.add(path)
    return sorted(touched)
