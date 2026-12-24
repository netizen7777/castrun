"""Uncommitted Git diff & untracked text collector (stdlib only)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

DEFAULT_MAX_FILE_BYTES = 32_768
DEFAULT_MAX_TOTAL_BYTES = 120_000
_BINARY_PROBE_CHUNK = 65_536


@dataclass
class CollectedDiff:
    """Collected Git diff summary and body for review/context injection."""

    stat: str
    content: str
    changed_files: list[str]
    untracked_files: list[str]
    skipped_binary: list[str]
    truncated: bool
    total_bytes: int


def _run_git(repo_path: Path, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(repo_path), *args],
        capture_output=True,
        check=False,
    )


def _decode_utf8(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _truncate_with_notice(text: str, max_bytes: int, notice: str) -> str:
    if max_bytes <= 0:
        return ""
    raw_text = text.encode("utf-8")
    if len(raw_text) <= max_bytes:
        return text
    notice_bytes = notice.encode("utf-8")
    if len(notice_bytes) >= max_bytes:
        return _truncate_utf8_bytes(notice, max_bytes)
    keep = max_bytes - len(notice_bytes)
    prefix = raw_text[:keep].decode("utf-8", errors="ignore")
    return prefix + notice


def _dedupe_preserve_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _has_head_commit(repo_path: Path) -> bool:
    res = _run_git(repo_path, ["rev-parse", "--verify", "HEAD"])
    return res.returncode == 0


def _parse_numstat_z(raw: bytes) -> list[tuple[str, bool]]:
    """Parse `git diff -z --numstat` output into `(path, is_binary)` tuples."""
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens = tokens[:-1]

    entries: list[tuple[str, bool]] = []
    i = 0
    n = len(tokens)
    while i < n:
        rec = _decode_utf8(tokens[i])
        parts = rec.split("\t", 2)
        if len(parts) < 3:
            i += 1
            continue
        added, deleted, path_part = parts
        is_binary = added == "-" and deleted == "-"
        if path_part == "" and i + 2 < n:
            # Rename record in -z --numstat: "<ins>\t<del>\t\0<old>\0<new>\0"
            new_path = _decode_utf8(tokens[i + 2])
            entries.append((new_path, is_binary))
            i += 3
        else:
            entries.append((path_part, is_binary))
            i += 1
    return entries


def _is_git_binary_diff(raw_diff: bytes) -> bool:
    if b"\x00" in raw_diff:
        return True
    text = _decode_utf8(raw_diff)
    has_hunk = any(line.startswith("@@ ") for line in text.splitlines())
    if not has_hunk:
        for line in text.splitlines():
            if line.startswith("Binary files ") and line.endswith(" differ"):
                return True
            if line.strip() == "GIT binary patch":
                return True
    return False


def _file_contains_nul(path: Path) -> bool:
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_BINARY_PROBE_CHUNK)
            if not chunk:
                return False
            if b"\x00" in chunk:
                return True


def _format_untracked_file(rel_path: str, file_path: Path, max_bytes_hint: int) -> tuple[str, int]:
    file_size = file_path.stat().st_size
    if file_size == 0:
        formatted = f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\n(empty file)"
        return formatted, len(formatted.encode("utf-8"))

    read_limit = max_bytes_hint + 1024 if file_size > max_bytes_hint + 1024 else file_size
    with file_path.open("rb") as fh:
        raw = fh.read(read_limit)

    text = _decode_utf8(raw)
    lines = text.splitlines()
    prefixed = "\n".join(f"+{line}" for line in lines)
    if text.endswith("\n"):
        prefixed += "\n"
    header = (
        f"diff --git a/{rel_path} b/{rel_path}\n"
        f"new file mode 100644\n"
        f"--- /dev/null\n"
        f"+++ b/{rel_path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
    )
    formatted = header + prefixed
    approx_raw_len = len(formatted.encode("utf-8"))
    if file_size > read_limit:
        approx_raw_len = max(approx_raw_len, len(header.encode("utf-8")) + file_size)
    return formatted, approx_raw_len


def collect_uncommitted_diff(
    repo_dir: Path | str,
    *,
    base_ref: str | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> CollectedDiff:
    """Collect uncommitted tracked diffs and untracked text files from a Git repo."""
    if max_file_bytes <= 0:
        raise ValueError("max_file_bytes must be positive")
    if max_total_bytes <= 0:
        raise ValueError("max_total_bytes must be positive")

    cleaned_ref = base_ref.strip() if base_ref is not None else None
    if cleaned_ref == "":
        cleaned_ref = None
    if cleaned_ref is not None and cleaned_ref.startswith("-"):
        raise ValueError(f"Invalid base_ref: {cleaned_ref!r}")

    repo_path = Path(repo_dir).expanduser().resolve()
    if not repo_path.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {repo_path}")

    inside_res = _run_git(repo_path, ["rev-parse", "--is-inside-work-tree"])
    if inside_res.returncode != 0 or _decode_utf8(inside_res.stdout).strip().lower() != "true":
        raise RuntimeError(f"Not a Git work tree: {repo_path}")

    diff_modes: list[list[str]]
    if cleaned_ref is not None:
        ref_check = _run_git(repo_path, ["rev-parse", "--verify", f"{cleaned_ref}^{{commit}}"])
        if ref_check.returncode != 0:
            err = _decode_utf8(ref_check.stderr).strip() or f"unknown ref {cleaned_ref!r}"
            raise RuntimeError(f"Invalid base_ref {cleaned_ref!r}: {err}")
        diff_modes = [[cleaned_ref]]
    elif _has_head_commit(repo_path):
        diff_modes = [["HEAD"]]
    else:
        diff_modes = [["--cached"], []]

    stat_parts: list[str] = []
    changed_files: list[str] = []
    skipped_binary: list[str] = []
    diff_chunks: list[str] = []
    total_bytes = 0
    truncated = False

    for mode_args in diff_modes:
        stat_res = _run_git(repo_path, ["diff", "--relative", "--stat", *mode_args])
        if stat_res.returncode != 0:
            err = _decode_utf8(stat_res.stderr).strip()
            raise RuntimeError(f"git diff --stat failed: {err}")
        stat_text = _decode_utf8(stat_res.stdout).strip()
        if stat_text:
            stat_parts.append(stat_text)

        numstat_res = _run_git(repo_path, ["diff", "--relative", "-z", "--numstat", *mode_args])
        if numstat_res.returncode != 0:
            err = _decode_utf8(numstat_res.stderr).strip()
            raise RuntimeError(f"git diff --numstat failed: {err}")

        for rel_path, numstat_binary in _parse_numstat_z(numstat_res.stdout):
            changed_files.append(rel_path)
            if numstat_binary:
                skipped_binary.append(rel_path)
                continue

            file_diff_res = _run_git(
                repo_path,
                ["diff", "--relative", *mode_args, "--", rel_path],
            )
            if file_diff_res.returncode != 0:
                err = _decode_utf8(file_diff_res.stderr).strip()
                raise RuntimeError(f"git diff failed for {rel_path}: {err}")

            raw_diff = file_diff_res.stdout
            if not raw_diff:
                continue
            if _is_git_binary_diff(raw_diff):
                skipped_binary.append(rel_path)
                continue

            diff_text = _decode_utf8(raw_diff)
            raw_len = len(diff_text.encode("utf-8"))
            total_bytes += raw_len
            if raw_len > max_file_bytes:
                truncated = True
                notice = f"\n... [truncated file diff for {rel_path}: {raw_len} bytes > {max_file_bytes}]"
                diff_text = _truncate_with_notice(diff_text, max_file_bytes, notice)
            diff_chunks.append(diff_text.rstrip("\n"))

    ls_res = _run_git(repo_path, ["ls-files", "--others", "--exclude-standard", "-z"])
    if ls_res.returncode != 0:
        err = _decode_utf8(ls_res.stderr).strip()
        raise RuntimeError(f"git ls-files failed: {err}")

    raw_untracked = [_decode_utf8(item) for item in ls_res.stdout.split(b"\x00") if item]
    repo_resolved = repo_path.resolve()
    from . import security

    untracked_files: list[str] = []
    for rel_path in sorted(_dedupe_preserve_order(raw_untracked)):
        full_path = repo_path / rel_path
        if full_path.is_symlink():
            continue
        try:
            resolved_full = full_path.resolve()
            if not resolved_full.is_relative_to(repo_resolved):
                continue
            security.assert_safe_path(resolved_full)
        except (OSError, security.UnsafePathError):
            continue
        if not resolved_full.is_file():
            continue
        untracked_files.append(rel_path)
        if _file_contains_nul(resolved_full):
            skipped_binary.append(rel_path)
            continue

        formatted, raw_len = _format_untracked_file(rel_path, resolved_full, max_file_bytes)
        formatted = security.redact_secrets(formatted)
        total_bytes += raw_len
        if raw_len > max_file_bytes:
            truncated = True
            notice = f"\n... [truncated untracked file {rel_path}: {raw_len} bytes > {max_file_bytes}]"
            formatted = _truncate_with_notice(formatted, max_file_bytes, notice)
        diff_chunks.append(formatted.rstrip("\n"))

    changed_files = _dedupe_preserve_order(changed_files)
    untracked_files = _dedupe_preserve_order(untracked_files)
    skipped_binary = _dedupe_preserve_order(skipped_binary)

    if not changed_files and not untracked_files and not skipped_binary:
        return CollectedDiff(
            stat="",
            content="",
            changed_files=[],
            untracked_files=[],
            skipped_binary=[],
            truncated=False,
            total_bytes=0,
        )

    if untracked_files:
        untracked_summary = "Untracked files:\n" + "\n".join(f"  {p}" for p in untracked_files)
        stat_parts.append(untracked_summary)
    if skipped_binary:
        binary_summary = "Skipped binary files:\n" + "\n".join(f"  {p}" for p in skipped_binary)
        stat_parts.append(binary_summary)

    stat = "\n\n".join(part for part in stat_parts if part)
    content = "\n\n".join(chunk for chunk in diff_chunks if chunk)

    content_bytes = len(content.encode("utf-8"))
    if content_bytes > max_total_bytes:
        truncated = True
        total_notice = (
            f"\n\n... [truncated: diff exceeded max_total_bytes={max_total_bytes} "
            f"(collected {total_bytes} bytes total); full stat preserved]"
        )
        content = _truncate_with_notice(content, max_total_bytes, total_notice)

    return CollectedDiff(
        stat=stat,
        content=content,
        changed_files=changed_files,
        untracked_files=untracked_files,
        skipped_binary=skipped_binary,
        truncated=truncated,
        total_bytes=total_bytes,
    )
