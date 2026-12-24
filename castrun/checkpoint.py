"""Lossless Git checkpoints and reversible rollback for direct-mode execution."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import atomic_write_json


class CheckpointIntegrityError(ValueError):
    """Raised when a checkpoint archive or git object fails integrity verification."""


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
_SAFE_BRANCH_RE = re.compile(r"^(?!-)[A-Za-z0-9._/@+-]+$")


def _validate_git_sha(value: str, label: str) -> str:
    cleaned = str(value or "").strip()
    if not _GIT_SHA_RE.match(cleaned):
        raise CheckpointIntegrityError(f"Invalid git {label} SHA: {value!r}")
    return cleaned


def _validate_branch_name(repo_root: Path, branch_name: str) -> str:
    cleaned = str(branch_name or "").strip()
    if (
        not cleaned
        or cleaned.startswith("-")
        or "\x00" in cleaned
        or ".." in cleaned
        or not _SAFE_BRANCH_RE.match(cleaned)
    ):
        raise CheckpointIntegrityError(f"Invalid git branch name: {branch_name!r}")
    chk = _git(repo_root, ["check-ref-format", "--branch", cleaned])
    if chk.returncode != 0:
        raise CheckpointIntegrityError(f"Invalid git branch ref format: {branch_name!r}")
    return cleaned


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_name(name: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", str(name or "").strip()).strip("._")
    return cleaned or "repo"


def _git(repo_path: Path | str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _ensure_git_repo(repo_path: Path | str) -> Path:
    root = Path(repo_path).resolve()
    if not root.is_dir():
        raise ValueError(f"Repository path does not exist or is not a directory: {root}")
    inside = _git(root, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        raise ValueError(f"Not a git worktree: {root}")
    top = _git(root, ["rev-parse", "--show-toplevel"])
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip()).resolve()
    return root


def _current_branch(repo_root: Path) -> str | None:
    res = _git(repo_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    if res.returncode == 0:
        name = res.stdout.strip()
        return name or None
    return None


def _has_tracked_changes(repo_root: Path) -> bool:
    """Return True if staged or unstaged changes exist on tracked/indexed paths."""
    status = _git(repo_root, ["status", "--porcelain=v1", "-z", "-uall"])
    if status.returncode != 0:
        raise RuntimeError(f"git status failed for {repo_root}: {status.stderr.strip()}")
    entries = status.stdout.split("\x00")
    idx = 0
    while idx < len(entries):
        rec = entries[idx]
        idx += 1
        if not rec or len(rec) < 3:
            continue
        xy = rec[:2]
        if xy in ("??", "!!"):
            continue
        # Rename/copy entries consume an extra NUL-terminated original path field.
        if "R" in xy or "C" in xy:
            idx += 1
        return True
    return False


def _list_untracked_files(repo_root: Path) -> list[str]:
    """Return sorted relative POSIX paths of untracked non-ignored files."""
    res = _git(repo_root, ["ls-files", "--others", "--exclude-standard", "-z"])
    if res.returncode != 0:
        raise RuntimeError(f"git ls-files failed for {repo_root}: {res.stderr.strip()}")
    files = [entry for entry in res.stdout.split("\x00") if entry]
    files.sort()
    return files


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _pack_untracked_files(repo_root: Path, rel_paths: list[str], archive_path: Path) -> tuple[list[str], str]:
    """Pack untracked files into a gzipped tar archive and return (packed_paths, sha256)."""
    packed: list[str] = []
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = archive_path.with_suffix(f"{archive_path.suffix}.tmp.{os.getpid()}")
    try:
        with tarfile.open(tmp_path, "w:gz") as tf:
            for rel in rel_paths:
                rel_posix = Path(rel).as_posix().lstrip("/")
                if not rel_posix or ".." in Path(rel_posix).parts:
                    continue
                full = repo_root / rel_posix
                if not full.exists() and not full.is_symlink():
                    continue
                # Ensure target stays inside repo_root (allow symlinks stored as symlinks)
                if not full.is_symlink():
                    resolved = full.resolve()
                    if resolved != repo_root and repo_root not in resolved.parents:
                        continue
                tf.add(full, arcname=rel_posix, recursive=False)
                packed.append(rel_posix)
        os.replace(tmp_path, archive_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return packed, _sha256_file(archive_path)


def _assert_no_symlink_ancestors(repo_root: Path, rel_parts: tuple[str, ...]) -> None:
    """Reject any path whose parent chain under *repo_root* traverses an existing symlink."""
    cur = repo_root
    for part in rel_parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            raise CheckpointIntegrityError(
                f"Archive member traverses symlink ancestor '{cur.relative_to(repo_root)}'"
            )


def _safe_extract_tar(archive_path: Path, repo_root: Path) -> int:
    """Safely extract untracked files into *repo_root*, defeating two-step symlink slip."""
    repo_root = repo_root.resolve()
    extracted = 0
    with tarfile.open(archive_path, "r:gz") as tf:
        members = tf.getmembers()
        for member in members:
            raw_name = member.name
            if not raw_name or "\x00" in raw_name or raw_name.startswith("/") or raw_name.startswith("\\"):
                raise CheckpointIntegrityError(f"Unsafe absolute archive member: {raw_name!r}")
            # Normalize Windows separators and check lexical parts
            norm_name = raw_name.replace("\\", "/")
            parts = tuple(p for p in Path(norm_name).parts if p not in ("", "."))
            if not parts or any(part == ".." for part in parts):
                raise CheckpointIntegrityError(f"Unsafe traversal archive member: {raw_name!r}")
            if member.isdev() or member.ischr() or member.isblk() or member.isfifo() or member.islnk():
                raise CheckpointIntegrityError(f"Unsupported special/hardlink archive member: {raw_name!r}")
            target = (repo_root.joinpath(*parts)).resolve()
            if target != repo_root and not target.is_relative_to(repo_root):
                raise CheckpointIntegrityError(f"Archive member escapes repository root: {raw_name!r}")
            if member.issym():
                link_raw = member.linkname
                if not link_raw or "\x00" in link_raw:
                    raise CheckpointIntegrityError(f"Unsafe archive symlink target: {raw_name!r}")
                link_target = Path(link_raw)
                if link_target.is_absolute():
                    resolved_link = link_target.resolve()
                else:
                    resolved_link = (target.parent / link_target).resolve()
                if resolved_link != repo_root and not resolved_link.is_relative_to(repo_root):
                    raise CheckpointIntegrityError(
                        f"Archive symlink escapes repository root: {raw_name!r} -> {link_raw!r}"
                    )

        for member in members:
            norm_name = member.name.replace("\\", "/")
            parts = tuple(p for p in Path(norm_name).parts if p not in ("", "."))
            _assert_no_symlink_ancestors(repo_root, parts)

            target_path = repo_root.joinpath(*parts)
            parent_dir = target_path.parent
            parent_dir.mkdir(parents=True, exist_ok=True)
            # Re-verify parent chain after mkdir in case of any pre-existing symlink
            _assert_no_symlink_ancestors(repo_root, parts)
            if not parent_dir.resolve().is_relative_to(repo_root):
                raise CheckpointIntegrityError(f"Archive member parent escapes repository root: {member.name!r}")

            if member.isdir():
                if target_path.is_symlink():
                    raise CheckpointIntegrityError(f"Refusing to extract directory over symlink: {member.name!r}")
                target_path.mkdir(parents=True, exist_ok=True)
                extracted += 1
                continue

            if target_path.exists() or target_path.is_symlink():
                if target_path.is_dir() and not target_path.is_symlink():
                    shutil.rmtree(target_path)
                else:
                    target_path.unlink()

            if member.issym():
                link_target = Path(member.linkname)
                resolved_link = (
                    link_target.resolve()
                    if link_target.is_absolute()
                    else (parent_dir.resolve() / link_target).resolve()
                )
                if resolved_link != repo_root and not resolved_link.is_relative_to(repo_root):
                    raise CheckpointIntegrityError(
                        f"Archive symlink escapes repository root on extract: {member.name!r} -> {member.linkname!r}"
                    )
                os.symlink(member.linkname, target_path)
                extracted += 1
                continue

            if member.isreg():
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    raise CheckpointIntegrityError(f"Failed to read regular archive member: {member.name!r}")
                with src_fh, target_path.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh)
                try:
                    os.chmod(target_path, member.mode & 0o777)
                except OSError:
                    pass
                extracted += 1
                continue

            raise CheckpointIntegrityError(f"Unsupported archive member type: {member.name!r}")
    return extracted


def create_git_checkpoint(
    repo_path: Path | str,
    out_dir: Path | str,
    repo_name: str | None = None,
    *,
    kind: str = "checkpoint",
) -> dict[str, Any]:
    """Create a lossless git checkpoint without mutating the working tree or git stash list.

    - Records HEAD SHA, branch, and dirty flag.
    - If tracked staged/unstaged changes exist, runs `git stash create` to produce a dangling
      stash commit (does not modify working tree, index, or `refs/stash`).
    - If untracked (non-ignored) files exist, packs them into `<repo_name>.untracked.tar.gz`
      with a SHA-256 digest.
    - Writes metadata atomically to `<out_dir>/<repo_name>.json`.
    """
    repo_root = _ensure_git_repo(repo_path)
    head_res = _git(repo_root, ["rev-parse", "HEAD"])
    if head_res.returncode != 0 or not head_res.stdout.strip():
        raise ValueError(
            f"Cannot create checkpoint for '{repo_root}': repository has no valid HEAD commit "
            f"({head_res.stderr.strip()})"
        )
    head_sha = head_res.stdout.strip()
    branch = _current_branch(repo_root)

    effective_name = str(repo_name).strip() if repo_name is not None and str(repo_name).strip() else repo_root.name
    safe_name = _sanitize_name(effective_name)
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)

    has_tracked = _has_tracked_changes(repo_root)
    stash_sha: str | None = None
    if has_tracked:
        stash_res = _git(repo_root, ["stash", "create"])
        if stash_res.returncode != 0:
            raise RuntimeError(
                f"git stash create failed for '{repo_root}': {stash_res.stderr.strip()}"
            )
        stash_sha = stash_res.stdout.strip() or None

    untracked_files = _list_untracked_files(repo_root)
    untracked_archive: str | None = None
    untracked_sha256: str | None = None
    if untracked_files:
        archive_path = out_path / f"{safe_name}.untracked.tar.gz"
        packed, digest = _pack_untracked_files(repo_root, untracked_files, archive_path)
        if packed:
            untracked_files = packed
            untracked_archive = str(archive_path)
            untracked_sha256 = digest
        else:
            untracked_files = []
            if archive_path.exists():
                try:
                    archive_path.unlink()
                except OSError:
                    pass

    was_dirty = bool(has_tracked or stash_sha or untracked_files)
    meta_path = out_path / f"{safe_name}.json"
    metadata: dict[str, Any] = {
        "version": 1,
        "kind": kind,
        "repo_name": effective_name,
        "repo_path": str(repo_root),
        "head_sha": head_sha,
        "branch": branch,
        "was_dirty": was_dirty,
        "stash_sha": stash_sha,
        "untracked_files": untracked_files,
        "untracked_archive": untracked_archive,
        "untracked_sha256": untracked_sha256,
        "created_at": _utc_now_iso(),
        "checkpoint_path": str(meta_path),
    }
    atomic_write_json(meta_path, metadata)
    return metadata


def restore_git_checkpoint(
    checkpoint_path: Path | str,
    *,
    create_pre_rollback: bool = True,
) -> dict[str, Any]:
    """Restore a repository to a previously saved checkpoint.

    Before mutating the repository:
    1. Creates a `pre-rollback` safety checkpoint in the same directory (so rollback itself is reversible).
    2. Verifies SHA-256 of the untracked archive (if present) and existence of HEAD / stash git objects.
    3. Restores branch & HEAD, removes extra untracked files, reapplies staged/unstaged changes with
       `git stash apply --index`, and unpacks saved untracked files.
    """
    ckpt_file = Path(checkpoint_path).resolve()
    if not ckpt_file.is_file():
        raise FileNotFoundError(f"Checkpoint file not found: {ckpt_file}")

    try:
        meta = json.loads(ckpt_file.read_text(encoding="utf-8"))
    except Exception as exc:
        raise CheckpointIntegrityError(f"Failed to parse checkpoint JSON '{ckpt_file}': {exc}") from exc
    if not isinstance(meta, dict):
        raise CheckpointIntegrityError(f"Invalid checkpoint payload in '{ckpt_file}': expected object")

    raw_repo_path = meta.get("repo_path")
    head_sha_raw = str(meta.get("head_sha") or "").strip()
    if not raw_repo_path or not head_sha_raw:
        raise CheckpointIntegrityError(
            f"Checkpoint '{ckpt_file}' is missing required fields 'repo_path' or 'head_sha'"
        )
    head_sha = _validate_git_sha(head_sha_raw, "head_sha")

    repo_root = _ensure_git_repo(raw_repo_path)
    repo_name = str(meta.get("repo_name") or repo_root.name)
    branch = meta.get("branch")
    branch_name = (
        _validate_branch_name(repo_root, str(branch))
        if branch is not None and str(branch).strip()
        else None
    )
    stash_sha_raw = str(meta.get("stash_sha") or "").strip() or None
    stash_sha = _validate_git_sha(stash_sha_raw, "stash_sha") if stash_sha_raw else None
    untracked_archive_raw = meta.get("untracked_archive")
    untracked_sha256 = str(meta.get("untracked_sha256") or "").strip() or None

    # 1. Capture pre-rollback safety checkpoint in the same directory
    pre_rollback_path: str | None = None
    if create_pre_rollback:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S-%f")
        pre_meta = create_git_checkpoint(
            repo_root,
            ckpt_file.parent,
            repo_name=f"pre-rollback-{_sanitize_name(repo_name)}-{ts}",
            kind="pre-rollback",
        )
        pre_rollback_path = str(pre_meta["checkpoint_path"])

    # 2. Integrity verification before mutating working tree
    archive_file: Path | None = None
    if untracked_archive_raw or untracked_sha256:
        if not untracked_archive_raw or not untracked_sha256:
            raise CheckpointIntegrityError(
                f"Checkpoint '{ckpt_file}' has incomplete untracked archive metadata"
            )
        archive_file = Path(str(untracked_archive_raw))
        if not archive_file.is_absolute():
            archive_file = (ckpt_file.parent / archive_file).resolve()
        if not archive_file.is_file():
            raise CheckpointIntegrityError(f"Untracked archive missing: {archive_file}")
        actual_sha = _sha256_file(archive_file)
        if actual_sha != untracked_sha256:
            raise CheckpointIntegrityError(
                f"SHA-256 mismatch for '{archive_file}': expected {untracked_sha256}, got {actual_sha}"
            )

    head_check = _git(repo_root, ["cat-file", "-e", f"{head_sha}^{{commit}}"])
    if head_check.returncode != 0:
        raise CheckpointIntegrityError(
            f"Target HEAD commit '{head_sha}' no longer exists in '{repo_root}'"
        )

    if stash_sha:
        stash_check = _git(repo_root, ["cat-file", "-e", f"{stash_sha}^{{commit}}"])
        if stash_check.returncode != 0:
            raise CheckpointIntegrityError(
                f"Checkpoint stash object '{stash_sha}' no longer exists in '{repo_root}'"
            )

    # 3. Restore branch and HEAD
    cur_branch = _current_branch(repo_root)
    if branch_name:
        if cur_branch != branch_name:
            ref_exists = _git(repo_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"])
            if ref_exists.returncode == 0:
                co = _git(repo_root, ["checkout", "-f", branch_name, "--"])
            else:
                co = _git(repo_root, ["checkout", "-f", "-B", branch_name, head_sha, "--"])
            if co.returncode != 0:
                raise RuntimeError(
                    f"Failed to checkout branch '{branch_name}' in '{repo_root}': {co.stderr.strip()}"
                )
        rst = _git(repo_root, ["reset", "--hard", head_sha, "--"])
        if rst.returncode != 0:
            raise RuntimeError(
                f"git reset --hard {head_sha} failed in '{repo_root}': {rst.stderr.strip()}"
            )
    else:
        co = _git(repo_root, ["checkout", "--detach", "--force", head_sha, "--"])
        if co.returncode != 0:
            raise RuntimeError(
                f"git checkout --detach --force {head_sha} failed in '{repo_root}': {co.stderr.strip()}"
            )
        rst = _git(repo_root, ["reset", "--hard", head_sha, "--"])
        if rst.returncode != 0:
            raise RuntimeError(
                f"git reset --hard {head_sha} failed in '{repo_root}': {rst.stderr.strip()}"
            )

    # 4. Remove extra untracked (non-ignored) files and directories
    clean = _git(repo_root, ["clean", "-fd"])
    if clean.returncode != 0:
        raise RuntimeError(f"git clean -fd failed in '{repo_root}': {clean.stderr.strip()}")

    # 5. Reapply tracked staged/unstaged changes from dangling stash commit
    if stash_sha:
        apply_res = _git(repo_root, ["stash", "apply", "--index", stash_sha])
        if apply_res.returncode != 0:
            raise RuntimeError(
                f"git stash apply --index {stash_sha} failed in '{repo_root}': "
                f"{(apply_res.stderr or apply_res.stdout).strip()}"
            )

    # 6. Restore saved untracked files
    restored_untracked = 0
    if archive_file is not None:
        restored_untracked = _safe_extract_tar(archive_file, repo_root)

    return {
        "restored": True,
        "repo_name": repo_name,
        "repo_path": str(repo_root),
        "checkpoint_path": str(ckpt_file),
        "pre_rollback_checkpoint": pre_rollback_path,
        "head_sha": head_sha,
        "branch": branch_name,
        "restored_stash": bool(stash_sha),
        "restored_untracked_count": restored_untracked,
    }
