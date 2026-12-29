"""Git worktree lifecycle, multi-stack environment bootstrap, and boundary auditing."""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import platform_utils
from .config import get_runs_dir, load_repo_override
from .origin import resolve_origin
from .security import (
    UnsafePathError,
    assert_safe_path,
    copy_sanitized_env_file,
    ensure_within_dir,
    is_repo_hooks_trusted,
    is_writes_paused,
    protect_runtime_env,
    redact_secrets,
    validate_safe_id,
    validate_safe_repo_name,
)


_FALLBACK_WORKSPACE_GLOBS: tuple[str, ...] = (
    "packages/*",
    "apps/*",
    "services/*",
    "libs/*",
)
_PRUNE_SCAN_DIRS: frozenset[str] = frozenset({"node_modules", ".git", ".venv"})


def _is_secret_env_filename(name: str) -> bool:
    low = name.lower()
    return low.startswith(".env") and not low.endswith((".example", ".sample", ".template"))


def _resolve_safe_rel_pair(
    src: Path,
    dst: Path,
    raw_rel: Any,
    *,
    field_name: str,
) -> tuple[Path, Path]:
    """Validate a relative repo entry (copy_files / cow_dirs) against traversal and symlinks."""
    rel_str = str(raw_rel or "").strip()
    if (
        not rel_str
        or "\x00" in rel_str
        or rel_str.startswith(("/", "\\"))
        or Path(rel_str).is_absolute()
        or ".." in Path(rel_str).parts
    ):
        raise UnsafePathError(f"Unsafe {field_name} entry in .castrun.json: {raw_rel!r}")
    rel_parts = Path(rel_str).parts
    cur_src = src
    cur_dst = dst
    for part in rel_parts:
        cur_src = cur_src / part
        cur_dst = cur_dst / part
        if cur_src.is_symlink() or platform_utils.is_dir_link(cur_src):
            raise UnsafePathError(f"Symlink not allowed in {field_name} source: {raw_rel!r}")
        if cur_dst.is_symlink() or platform_utils.is_dir_link(cur_dst):
            raise UnsafePathError(f"Symlink not allowed in {field_name} destination: {raw_rel!r}")
    src_p = assert_safe_path(ensure_within_dir(src, cur_src, label=f"{field_name}_src"))
    dst_p = assert_safe_path(ensure_within_dir(dst, cur_dst, label=f"{field_name}_dst"))
    return src_p, dst_p


def _strip_yaml_scalar(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if text[0] in ("'", '"'):
        quote = text[0]
        end = text.find(quote, 1)
        if end != -1:
            return text[1:end].strip()
        return text[1:].strip()
    if "#" in text:
        text = text.split("#", 1)[0].strip()
    return text


def _split_workspace_patterns(raw_items: list[str]) -> tuple[list[str], list[str]]:
    includes: list[str] = []
    excludes: list[str] = []
    for item in raw_items:
        cleaned = str(item or "").strip()
        if not cleaned:
            continue
        if cleaned.startswith("!"):
            pat = cleaned[1:].strip().lstrip("./").rstrip("/")
            if pat:
                excludes.append(pat)
        else:
            pat = cleaned.lstrip("./").rstrip("/")
            if pat:
                includes.append(pat)
    return includes, excludes


def _parse_pnpm_workspace_yaml(yaml_path: Path) -> tuple[list[str], list[str]]:
    """Minimal stdlib parser for the `packages:` list in pnpm-workspace.yaml."""
    try:
        if yaml_path.is_symlink() or not yaml_path.is_file():
            return [], []
        content = yaml_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], []

    raw_items: list[str] = []
    in_packages = False
    packages_indent = 0
    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if not in_packages:
            if stripped.startswith("packages:"):
                rest = stripped[len("packages:") :].strip()
                if rest.startswith("#"):
                    rest = ""
                if rest.startswith("[") and "]" in rest:
                    inner = rest[1 : rest.index("]")]
                    for token in inner.split(","):
                        val = _strip_yaml_scalar(token)
                        if val:
                            raw_items.append(val)
                    return _split_workspace_patterns(raw_items)
                in_packages = True
                packages_indent = indent
            continue

        if indent <= packages_indent and not stripped.startswith("-"):
            break
        if stripped.startswith("-"):
            val = _strip_yaml_scalar(stripped[1:])
            if val:
                raw_items.append(val)
    return _split_workspace_patterns(raw_items)


def _parse_package_json_workspaces(pkg_json_path: Path) -> tuple[list[str], list[str]]:
    try:
        if pkg_json_path.is_symlink() or not pkg_json_path.is_file():
            return [], []
        data = json.loads(pkg_json_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError, ValueError):
        return [], []

    if not isinstance(data, dict):
        return [], []
    workspaces = data.get("workspaces")
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages")
    if not isinstance(workspaces, list):
        return [], []
    raw_items = [str(item) for item in workspaces if isinstance(item, str)]
    return _split_workspace_patterns(raw_items)


def _is_safe_chain_within(base: Path, rel_path: Path, *, label: str) -> Path | None:
    """Return resolved path if every segment under *base* is non-symlink and stays within *base*."""
    cur = base
    for part in rel_path.parts:
        if part in ("", ".", "..") or "\x00" in part:
            return None
        cur = cur / part
        try:
            if cur.is_symlink() or platform_utils.is_dir_link(cur):
                return None
        except OSError:
            return None
    try:
        return ensure_within_dir(base, cur, label=label)
    except (UnsafePathError, OSError):
        return None


def _matches_workspace_exclude(rel_posix: str, excludes: list[str]) -> bool:
    for pat in excludes:
        norm = pat.lstrip("./").rstrip("/")
        if not norm:
            continue
        if norm.endswith("/**"):
            prefix = norm[:-3].rstrip("/")
            if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
                return True
        if fnmatch.fnmatch(rel_posix, norm):
            return True
    return False


def _expand_workspace_dirs(
    src: Path,
    includes: list[str],
    excludes: list[str],
) -> list[Path]:
    """Safely expand workspace directory globs inside *src*, skipping symlinks and escapes."""
    found: list[Path] = []
    seen: set[Path] = set()
    for raw_pat in includes:
        pat = raw_pat.strip().lstrip("./").rstrip("/")
        if (
            not pat
            or "\x00" in pat
            or pat.startswith(("/", "\\"))
            or Path(pat).is_absolute()
            or ".." in Path(pat).parts
        ):
            continue

        candidates: list[Path] = []
        if "**" in pat:
            for dirpath, dirnames, _filenames in os.walk(src, followlinks=False):
                dir_p = Path(dirpath)
                dirnames[:] = [
                    d
                    for d in sorted(dirnames)
                    if d not in _PRUNE_SCAN_DIRS
                    and not (dir_p / d).is_symlink()
                    and not platform_utils.is_dir_link(dir_p / d)
                ]
                for d in dirnames:
                    cand = dir_p / d
                    try:
                        rel_posix = cand.relative_to(src).as_posix()
                    except ValueError:
                        continue
                    if fnmatch.fnmatch(rel_posix, pat):
                        candidates.append(cand)
        else:
            try:
                candidates = sorted(src.glob(pat))
            except OSError:
                candidates = []

        for cand in candidates:
            try:
                rel_pkg = cand.relative_to(src)
            except ValueError:
                continue
            if not rel_pkg.parts or any(part in _PRUNE_SCAN_DIRS for part in rel_pkg.parts):
                continue
            if _matches_workspace_exclude(rel_pkg.as_posix(), excludes):
                continue
            safe_pkg = _is_safe_chain_within(src, rel_pkg, label="workspace_pkg")
            if safe_pkg is None or not safe_pkg.is_dir():
                continue
            if rel_pkg not in seen:
                seen.add(rel_pkg)
                found.append(rel_pkg)
    return found


def _discover_node_modules_rel_paths(src: Path, dst: Path) -> list[Path]:
    """Discover root and monorepo sub-package node_modules relative paths safely."""
    discovered: list[Path] = []
    seen: set[Path] = set()

    # 1) Root node_modules
    root_nm_rel = Path("node_modules")
    safe_root_src = _is_safe_chain_within(src, root_nm_rel, label="node_modules_src")
    if safe_root_src is not None and safe_root_src.is_dir():
        if not platform_utils.is_dir_link(dst / root_nm_rel):
            discovered.append(root_nm_rel)
            seen.add(root_nm_rel)

    # 2) Monorepo sub-package node_modules
    includes: list[str] = []
    excludes: list[str] = []

    ws_yaml = dst / "pnpm-workspace.yaml"
    if not ws_yaml.is_file():
        ws_yaml = src / "pnpm-workspace.yaml"
    y_inc, y_exc = _parse_pnpm_workspace_yaml(ws_yaml)
    includes.extend(y_inc)
    excludes.extend(y_exc)

    pkg_json = dst / "package.json"
    if not pkg_json.is_file():
        pkg_json = src / "package.json"
    p_inc, p_exc = _parse_package_json_workspaces(pkg_json)
    includes.extend(p_inc)
    excludes.extend(p_exc)

    includes.extend(_FALLBACK_WORKSPACE_GLOBS)

    for rel_pkg in _expand_workspace_dirs(src, includes, excludes):
        rel_nm = rel_pkg / "node_modules"
        if rel_nm in seen:
            continue
        safe_src_nm = _is_safe_chain_within(src, rel_nm, label="workspace_node_modules_src")
        if safe_src_nm is None or not safe_src_nm.is_dir():
            continue
        safe_dst_pkg = _is_safe_chain_within(dst, rel_pkg, label="workspace_pkg_dst")
        if safe_dst_pkg is None or not safe_dst_pkg.is_dir():
            continue
        if platform_utils.is_dir_link(dst / rel_nm):
            continue
        discovered.append(rel_nm)
        seen.add(rel_nm)

    return discovered


def _run_pnpm_offline_install(dst: Path) -> None:
    subprocess.run(
        ["pnpm", "install", "--offline", "--prefer-offline", "--ignore-scripts"],
        cwd=str(dst),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _git(repo_path: Path | str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _parse_porcelain_paths(porcelain_output: str) -> set[str]:
    paths: set[str] = set()
    for line in porcelain_output.splitlines():
        if not line or len(line) < 4:
            continue
        entry = line[3:]
        if " -> " in entry:
            old_p, new_p = entry.split(" -> ", 1)
            paths.add(old_p.strip().strip('"'))
            paths.add(new_p.strip().strip('"'))
        else:
            paths.add(entry.strip().strip('"'))
    return paths


def _parse_porcelain_z_paths(porcelain_z_output: str) -> set[str]:
    paths: set[str] = set()
    tokens = porcelain_z_output.split("\x00")
    if tokens and tokens[-1] == "":
        tokens = tokens[:-1]
    i = 0
    n = len(tokens)
    while i < n:
        rec = tokens[i]
        i += 1
        if len(rec) < 4 or rec[2] != " ":
            continue
        xy = rec[:2]
        path1 = rec[3:]
        if path1:
            paths.add(path1)
        if ("R" in xy or "C" in xy) and i < n:
            orig_path = tokens[i]
            i += 1
            if orig_path:
                paths.add(orig_path)
    return paths


def path_matches_owned(file_path: str, owned_paths: list[str]) -> bool:
    """Return True if file_path is allowed by owned_paths (prefix or glob)."""
    if not owned_paths:
        return True
    norm = file_path.lstrip("./")
    for raw_pat in owned_paths:
        pat = raw_pat.strip().lstrip("./")
        if not pat:
            continue
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        elif pat.endswith("/"):
            prefix = pat.rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        elif any(ch in pat for ch in "*?["):
            if fnmatch.fnmatch(norm, pat):
                return True
        else:
            if norm == pat or norm.startswith(pat + "/"):
                return True
    return False


def capture_git_baseline(repo_path: Path | str) -> dict[str, Any]:
    """Capture current HEAD and dirty working-tree files for a git repository."""
    p = Path(repo_path)
    inside = _git(p, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return {"is_git": False, "head": None, "dirty_files": set()}

    head_res = _git(p, ["rev-parse", "HEAD"])
    head = head_res.stdout.strip() if head_res.returncode == 0 else None
    status_res = _git(p, ["status", "--porcelain=v1", "-z", "-uall"])
    dirty = _parse_porcelain_z_paths(status_res.stdout) if status_res.returncode == 0 else set()
    return {"is_git": True, "head": head, "dirty_files": dirty}


def collect_diff_and_audit(
    work_path: Path | str,
    base_head: str | None,
    owned_paths: list[str],
    initial_dirty: set[str] | None = None,
) -> tuple[list[str], list[str], str]:
    """Collect changed files, out-of-bounds files, and unified diff text."""
    p = Path(work_path)
    inside = _git(p, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return [], [], ""

    pre_dirty = initial_dirty or set()
    changed: set[str] = set()

    cur_head_res = _git(p, ["rev-parse", "HEAD"])
    cur_head = cur_head_res.stdout.strip() if cur_head_res.returncode == 0 else None
    if base_head and cur_head and base_head != cur_head:
        diff_names = _git(p, ["diff", "--name-only", "-z", base_head, cur_head])
        if diff_names.returncode == 0:
            for entry in diff_names.stdout.split("\x00"):
                if entry:
                    changed.add(entry)

    status_res = _git(p, ["status", "--porcelain=v1", "-z", "-uall"])
    if status_res.returncode == 0:
        cur_dirty = _parse_porcelain_z_paths(status_res.stdout)
        changed.update(cur_dirty - pre_dirty)

    sorted_changed = sorted(changed)
    out_of_bounds = [
        f for f in sorted_changed if not path_matches_owned(f, owned_paths)
    ]

    patch_parts: list[str] = []
    if base_head:
        diff_res = _git(p, ["diff", base_head])
        if diff_res.returncode == 0 and diff_res.stdout:
            patch_parts.append(diff_res.stdout)
    else:
        diff_res = _git(p, ["diff"])
        if diff_res.returncode == 0 and diff_res.stdout:
            patch_parts.append(diff_res.stdout)

    untracked_res = _git(p, ["ls-files", "--others", "--exclude-standard", "-z"])
    if untracked_res.returncode == 0:
        repo_resolved = p.resolve()
        untracked_new = [
            f
            for f in untracked_res.stdout.split("\x00")
            if f and f not in pre_dirty
        ]
        for uf in untracked_new:
            uf_path = p / uf
            if uf_path.is_symlink():
                patch_parts.append(f"\n=== Untracked symlink skipped: {uf} ===\n")
                continue
            try:
                resolved_uf = uf_path.resolve()
                if not resolved_uf.is_relative_to(repo_resolved):
                    patch_parts.append(f"\n=== Untracked file skipped (outside repo): {uf} ===\n")
                    continue
                assert_safe_path(resolved_uf)
            except (OSError, UnsafePathError):
                patch_parts.append(f"\n=== Untracked file skipped (unsafe path): {uf} ===\n")
                continue
            if resolved_uf.is_file():
                try:
                    preview = redact_secrets(
                        resolved_uf.read_text(encoding="utf-8", errors="replace")[:4000]
                    )
                except Exception:
                    preview = "<unreadable>"
                patch_parts.append(f"\n=== Untracked file: {uf} ===\n{preview}\n")

    return sorted_changed, out_of_bounds, "\n".join(patch_parts)


def audit_read_repos(
    read_baselines: dict[str, dict[str, Any]],
) -> dict[str, list[str]]:
    """Verify read-only repositories were not modified during task execution."""
    violations: dict[str, list[str]] = {}
    for repo_name, before in read_baselines.items():
        if not before.get("is_git"):
            continue
        repo_path = Path(before["path"])
        after = capture_git_baseline(repo_path)
        bad_files: set[str] = set()
        if before.get("head") and after.get("head") and before["head"] != after["head"]:
            diff_res = _git(repo_path, ["diff", "--name-only", "-z", before["head"], after["head"]])
            if diff_res.returncode == 0:
                bad_files.update(entry for entry in diff_res.stdout.split("\x00") if entry)
        new_dirty = set(after.get("dirty_files", set())) - set(before.get("dirty_files", set()))
        bad_files.update(new_dirty)
        if bad_files:
            violations[repo_name] = sorted(bad_files)
    return violations


class WorktreeManager:
    """Manages isolated git worktrees, environment bootstrapping, and merges."""

    def __init__(
        self,
        home_override: Path | str | None = None,
        origin: str | None = None,
    ) -> None:
        self.home_override = home_override
        self.origin = resolve_origin(origin)

    def worktree_path(self, run_id: str, task_id: str, repo_name: str) -> Path:
        safe_run_id = validate_safe_id(run_id, label="run_id")
        safe_task_id = validate_safe_id(task_id, label="task_id")
        safe_repo = validate_safe_repo_name(repo_name, label="repo_name")
        runs_root = get_runs_dir(self.home_override, origin=self.origin)
        wt_base = ensure_within_dir(runs_root, runs_root / safe_run_id, label="run_dir") / "worktrees" / safe_task_id
        return ensure_within_dir(wt_base, wt_base / safe_repo, label="worktree_path")

    @staticmethod
    def branch_name(run_id: str, task_id: str, repo_name: str) -> str:
        safe_task = task_id.replace(" ", "-")
        safe_repo = repo_name.replace(" ", "-")
        return f"agent/{run_id}/{safe_task}/{safe_repo}"

    def create_worktree(
        self,
        repo_path: Path | str,
        run_id: str,
        task_id: str,
        repo_name: str,
        base_ref: str = "HEAD",
    ) -> tuple[Path, str, str]:
        """Create an isolated git worktree + branch and return (worktree_path, branch, base_head)."""
        src = Path(repo_path).resolve()
        head_res = _git(src, ["rev-parse", base_ref])
        if head_res.returncode != 0:
            raise RuntimeError(
                f"Cannot create worktree for '{src}': repo has no valid {base_ref} ({head_res.stderr.strip()})"
            )
        base_head = head_res.stdout.strip()

        wt_path = self.worktree_path(run_id, task_id, repo_name)
        wt_path.parent.mkdir(parents=True, exist_ok=True)
        branch = self.branch_name(run_id, task_id, repo_name)

        res = _git(src, ["worktree", "add", "-B", branch, str(wt_path), base_head])
        if res.returncode != 0:
            raise RuntimeError(f"git worktree add failed for {src}: {res.stderr.strip()}")
        return wt_path, branch, base_head

    def bootstrap_worktree(
        self,
        src_repo: Path | str,
        dst_worktree: Path | str,
        strategy: str = "auto",
        owned_paths: list[str] | None = None,
        copy_env_files: bool = True,
        trust_repo_hooks: bool = False,
        sandbox_strict: bool = False,
    ) -> dict[str, str]:
        """Prepare ignored env files, dependencies, and optional setup hooks inside worktree.

        Returns extra environment variables to inject into the worker subprocess.
        """
        src = assert_safe_path(Path(src_repo).resolve())
        dst = assert_safe_path(Path(dst_worktree).resolve())
        override = load_repo_override(src)
        effective_strategy = str(override.get("bootstrap_strategy") or strategy or "auto")
        extra_env: dict[str, str] = {}

        if copy_env_files and not sandbox_strict:
            for item in src.iterdir():
                if not _is_secret_env_filename(item.name):
                    continue
                if item.is_symlink():
                    # Always check sensitive anchors first, then block any symlink escaping src
                    assert_safe_path(item)
                    ensure_within_dir(src, item, label="env_file")
                    raise UnsafePathError(f"Symlinked env file is not allowed in copy_env_files: '{item}'")
                if not item.is_file():
                    continue
                ensure_within_dir(src, item, label="env_file")
                target = ensure_within_dir(dst, dst / item.name, label="env_file_dst")
                if not target.exists():
                    copy_sanitized_env_file(item, target)

        for raw_rel in override.get("copy_files", []):
            rel_str = str(raw_rel or "").strip()
            if (
                not rel_str
                or "\x00" in rel_str
                or rel_str.startswith(("/", "\\"))
                or Path(rel_str).is_absolute()
                or ".." in Path(rel_str).parts
            ):
                raise UnsafePathError(f"Unsafe copy_files entry in .castrun.json: {raw_rel!r}")
            rel_parts = Path(rel_str).parts
            if not rel_parts:
                raise UnsafePathError(f"Unsafe copy_files entry in .castrun.json: {raw_rel!r}")
            if (not copy_env_files or sandbox_strict) and _is_secret_env_filename(rel_parts[-1]):
                continue
            if sandbox_strict:
                cur_src_chk = src
                has_src_symlink = False
                for part in rel_parts:
                    cur_src_chk = cur_src_chk / part
                    if cur_src_chk.is_symlink() or platform_utils.is_dir_link(cur_src_chk):
                        has_src_symlink = True
                        break
                if has_src_symlink:
                    continue
            src_f, dst_f = _resolve_safe_rel_pair(src, dst, raw_rel, field_name="copy_files")
            if not src_f.is_symlink() and src_f.is_file() and not os.path.lexists(dst_f):
                dst_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst_f, follow_symlinks=False)

        safe_cow_dirs: list[tuple[tuple[str, ...], Path, Path]] = []
        raw_cow_dirs = override.get("cow_dirs") or []
        for raw_rel in raw_cow_dirs:
            src_d, dst_d = _resolve_safe_rel_pair(src, dst, raw_rel, field_name="cow_dirs")
            rel_parts = Path(str(raw_rel).strip()).parts
            if rel_parts and rel_parts[0] == ".venv":
                continue
            safe_cow_dirs.append((rel_parts, src_d, dst_d))

        touches_pkg_json = any(
            Path(p).name == "package.json" or p.rstrip("/") == "package.json"
            for p in (owned_paths or [])
        )

        is_pnpm = (dst / "pnpm-lock.yaml").is_file()
        is_node = (
            is_pnpm
            or (dst / "package-lock.json").is_file()
            or (dst / "yarn.lock").is_file()
            or (dst / "package.json").is_file()
        )

        cow_probe: platform_utils.CowProbeResult | None = None
        if effective_strategy in ("auto", "cow") and (is_node or safe_cow_dirs):
            cow_probe = platform_utils.probe_cow_support(src, dst)

        # Node / Vue3 / TS projects
        if is_node and effective_strategy != "none":
            if effective_strategy == "pnpm-offline":
                if is_pnpm:
                    _run_pnpm_offline_install(dst)
            elif effective_strategy == "symlink":
                if not sandbox_strict:
                    for rel_nm in _discover_node_modules_rel_paths(src, dst):
                        dst_nm = dst / rel_nm
                        if not os.path.lexists(dst_nm):
                            platform_utils.create_dir_link(src / rel_nm, dst_nm)
            elif effective_strategy in ("auto", "cow"):
                nm_rel_paths = _discover_node_modules_rel_paths(src, dst)
                if cow_probe is not None and cow_probe.supported:
                    for rel_nm in nm_rel_paths:
                        src_nm = src / rel_nm
                        dst_nm = dst / rel_nm
                        if os.path.lexists(dst_nm):
                            continue
                        ok, _err = platform_utils.cow_clone_dir(src_nm, dst_nm)
                        if not ok and not touches_pkg_json and not sandbox_strict:
                            platform_utils.create_dir_link(src_nm, dst_nm)
                    if touches_pkg_json and is_pnpm:
                        _run_pnpm_offline_install(dst)
                else:
                    if is_pnpm and touches_pkg_json:
                        _run_pnpm_offline_install(dst)
                    elif not sandbox_strict:
                        for rel_nm in nm_rel_paths:
                            dst_nm = dst / rel_nm
                            if not os.path.lexists(dst_nm):
                                platform_utils.create_dir_link(src / rel_nm, dst_nm)

        # Optional .castrun.json cow_dirs (strict CoW only; silently skipped when unsupported)
        if effective_strategy in ("auto", "cow") and cow_probe is not None and cow_probe.supported:
            for _rel_parts, src_d, dst_d in safe_cow_dirs:
                if src_d.is_dir() and not os.path.lexists(dst_d):
                    dst_d.parent.mkdir(parents=True, exist_ok=True)
                    platform_utils.cow_clone_dir(src_d, dst_d)

        # Python projects: only prepend repo .venv/bin to PATH when repo hooks are trusted
        # so untrusted repos cannot hijack worker/git binaries via .venv/bin.
        if ((dst / "pyproject.toml").is_file() or (dst / "requirements.txt").is_file()) and (src / ".venv").is_dir():
            venv_dir = src / ".venv"
            extra_env["VIRTUAL_ENV"] = str(venv_dir)
            if trust_repo_hooks:
                venv_bin = platform_utils.venv_bin_dir(venv_dir)
                if venv_bin.is_dir():
                    existing_path = os.environ.get("PATH", "")
                    extra_env["PATH"] = (
                        f"{venv_bin}{os.pathsep}{existing_path}" if existing_path else str(venv_bin)
                    )

        setup_cmd = override.get("setup_cmd")
        if setup_cmd and (not sandbox_strict or trust_repo_hooks):
            hooks_trusted = is_repo_hooks_trusted(
                src,
                home_override=self.home_override,
                explicit_trust=trust_repo_hooks,
            )
            if hooks_trusted and not is_writes_paused(self.home_override):
                subprocess.run(
                    str(setup_cmd),
                    shell=True,
                    cwd=str(dst),
                    env=protect_runtime_env({**os.environ, **extra_env}, os.environ),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )

        return extra_env

    @staticmethod
    def commit_worktree_changes(
        worktree_path: Path | str,
        files: list[str],
        message: str,
    ) -> tuple[bool, str]:
        """Stage and commit specific worker-changed files inside a worktree before merge."""
        wt = Path(worktree_path)
        if not wt.exists() or not files:
            return True, "No uncommitted files to stage"
        add_res = _git(wt, ["add", "--", *files])
        if add_res.returncode != 0:
            return False, (add_res.stderr or add_res.stdout).strip()
        diff_cached = _git(wt, ["diff", "--cached", "--quiet"])
        if diff_cached.returncode == 0:
            return True, "Nothing new staged"
        commit_res = _git(wt, ["commit", "--no-verify", "-m", message])
        if commit_res.returncode != 0:
            return False, (commit_res.stderr or commit_res.stdout).strip()
        return True, commit_res.stdout.strip()

    @staticmethod
    def merge_worktree_branch(repo_path: Path | str, branch_name: str) -> tuple[bool, str]:
        """Merge a task worktree branch back into the repository's current branch."""
        src = Path(repo_path).resolve()
        res = _git(src, ["merge", "--no-ff", branch_name, "-m", f"Merge {branch_name}"])
        if res.returncode != 0:
            return False, (res.stderr or res.stdout).strip()
        return True, res.stdout.strip()

    @staticmethod
    def remove_worktree(
        repo_path: Path | str,
        worktree_path: Path | str,
        branch_name: str | None = None,
        delete_branch: bool = True,
    ) -> list[str]:
        """Remove a git worktree and optionally delete its temporary branch."""
        errors: list[str] = []
        src = Path(repo_path).resolve()
        wt = Path(worktree_path)
        if wt.exists():
            res = _git(src, ["worktree", "remove", "--force", str(wt)])
            if res.returncode != 0:
                try:
                    shutil.rmtree(wt)
                except Exception as exc:
                    errors.append(f"Failed to remove {wt}: {exc}")
        _git(src, ["worktree", "prune"])
        if delete_branch and branch_name:
            br_res = _git(src, ["branch", "-D", branch_name])
            if br_res.returncode != 0 and "not found" not in br_res.stderr:
                errors.append(f"Failed to delete branch {branch_name}: {br_res.stderr.strip()}")
        return errors
