"""Context adapters and plan risk analyzers for spec, plan, and QA report artifacts."""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from . import security
from .i18n import t
from .models import PlanSpec, RouteDecision, TaskResult, TaskSpec
from .runtime_env import augment_toolchain_path

MAX_RECOMMENDED_OWNED_PATHS = 6
MAX_RECOMMENDED_CONTEXT_BYTES = 25 * 1024

_PYTHON_FILES = {"pyproject.toml", "requirements.txt", "setup.py"}
_PYTHON_EXTS = {".py"}
_JS_TS_FILES = {"package.json", "tsconfig.json", "pnpm-lock.yaml"}
_JS_TS_EXTS = {
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".vue",
    ".css",
    ".scss",
    ".less",
    ".html",
}
_JAVA_FILES = {"pom.xml", "build.gradle"}
_JAVA_EXTS = {".java", ".kt"}
_GO_FILES = {"go.mod"}
_GO_EXTS = {".go"}
_RUST_FILES = {"cargo.toml"}
_RUST_EXTS = {".rs"}


def _detect_path_stacks(paths: list[str]) -> list[str]:
    """Detect distinct technology stacks referenced by owned_paths."""
    stacks: set[str] = set()
    for raw in paths:
        norm = raw.replace("\\", "/").strip()
        if not norm:
            continue
        p = Path(norm)
        name = p.name.lower()
        ext = p.suffix.lower()
        if ext in _PYTHON_EXTS or name in _PYTHON_FILES:
            stacks.add("python")
        elif ext in _JS_TS_EXTS or name in _JS_TS_FILES:
            stacks.add("js/ts")
        elif ext in _JAVA_EXTS or name in _JAVA_FILES:
            stacks.add("java")
        elif ext in _GO_EXTS or name in _GO_FILES:
            stacks.add("go")
        elif ext in _RUST_EXTS or name in _RUST_FILES:
            stacks.add("rust")
    return sorted(stacks)


_L2_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])L2(?![A-Za-z0-9_])", re.IGNORECASE)
_L2_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！？!?\n]+")
_L2_NEG_PREFIX_RE = re.compile(
    r"(?:禁止|严禁|不得|不可|不能|不要|不做|不含|不包含|不执行|不进行|不涉及|不测|不测试|不启用|不开启|不写|"
    r"无需|无|非|跳过|排除|避免|禁用|关闭|取消|切勿|勿|"
    r"\b(?:no|not|never|without|forbid|forbidden|prohibit|prohibited|disallow|disallowed|"
    r"disable|disabled|avoid|skip|exclude|excluding|don't|do\s+not|must\s+not|cannot|can't)\b)",
    re.IGNORECASE,
)
_L2_NEG_SUFFIX_RE = re.compile(
    r"^\s*(?:写库|写入|测试|操作|级别|验收|用例|数据变更|变更|writes?|tests?|level|checks?)?\s*"
    r"(?:被禁止|禁止|严禁|禁用|不可用|不允许|已禁用|不执行|跳过|"
    r"(?:is\s+|are\s+)?(?:forbidden|prohibited|disabled|not\s+allowed|disallowed|excluded|skipped)\b)",
    re.IGNORECASE,
)
_L2_NON_QA_SUFFIX_RE = re.compile(r"^\s*(?:缓存|cache\b)", re.IGNORECASE)


def _prompt_declares_l2_write(prompt: str) -> bool:
    """Return True if a QA prompt affirmatively requests L2 write-level testing."""
    text = str(prompt or "")
    if not text or not _L2_TOKEN_RE.search(text):
        return False

    for clause in _L2_CLAUSE_SPLIT_RE.split(text):
        for match in _L2_TOKEN_RE.finditer(clause):
            prefix = clause[max(0, match.start() - 32) : match.start()]
            suffix = clause[match.end() : match.end() + 32]
            if _L2_NON_QA_SUFFIX_RE.search(suffix):
                continue
            if _L2_NEG_PREFIX_RE.search(prefix):
                continue
            if _L2_NEG_SUFFIX_RE.search(suffix):
                continue
            return True
    return False


def split_plan_risks(
    risks: list[dict[str, str]],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Split plan risk items into ``(errors, warnings)`` by severity."""
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    for item in risks:
        if item.get("severity") == "error":
            errors.append(item)
        else:
            warnings.append(item)
    return errors, warnings


def _infer_task_worker_for_risk(
    task: TaskSpec,
    config: dict[str, Any],
    route: RouteDecision | None = None,
) -> str | None:
    if route is not None and route.worker:
        return route.worker
    if task.worker:
        return task.worker
    roles = config.get("roles", {})
    role_cfg = roles.get(task.role, {}) if task.role and isinstance(roles, dict) else {}
    if isinstance(role_cfg, dict) and role_cfg.get("worker"):
        return str(role_cfg["worker"]).strip() or None
    track_name = (
        task.track
        or (str(role_cfg.get("track")).strip() if isinstance(role_cfg, dict) and role_cfg.get("track") else "")
        or str(config.get("default_track", "default"))
    )
    tracks = config.get("tracks", {})
    track_cfg = (
        tracks.get(track_name, tracks.get(config.get("default_track", "default"), {}))
        if isinstance(tracks, dict)
        else {}
    )
    preferred = track_cfg.get("preferred_workers", []) if isinstance(track_cfg, dict) else []
    for candidate in preferred:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _resolve_profile_primary_model(
    worker: str,
    profile: str,
    config: dict[str, Any],
) -> str | None:
    models = config.get("models", {})
    if not isinstance(models, dict):
        return None
    worker_models = models.get(worker, {})
    if not isinstance(worker_models, dict) or profile not in worker_models:
        return None
    raw = worker_models.get(profile)
    if isinstance(raw, (list, tuple)):
        candidates = [str(m).strip() for m in raw if str(m).strip()]
        primary = candidates[0] if candidates else ""
    else:
        primary = str(raw).strip() if raw is not None else ""
    if not primary or primary in ("default", "auto"):
        return None
    return primary


def analyze_plan_risks(
    plan: PlanSpec,
    *,
    config: dict[str, Any] | None = None,
    probe: bool = False,
    routes: list[RouteDecision] | None = None,
) -> list[dict[str, str]]:
    """Analyze a PlanSpec for task-granularity, context-bloat, and verify_cmd anti-patterns."""
    risks: list[dict[str, str]] = []
    has_worktree = any(task_item.isolation == "worktree" for task_item in plan.tasks)
    route_by_id = {r.task_id: r for r in (routes or [])}
    for task in plan.tasks:
        if not task.read_only and not task.owned_paths:
            risks.append(
                {
                    "task_id": task.id,
                    "code": "missing_owned_paths",
                    "severity": "warning",
                    "message": t("risk.missing_owned_paths"),
                }
            )
        if not task.read_only and len(task.owned_paths) > MAX_RECOMMENDED_OWNED_PATHS:
            risks.append(
                {
                    "task_id": task.id,
                    "code": "too_many_owned_paths",
                    "severity": "warning",
                    "message": t(
                        "risk.too_many_owned_paths",
                        count=len(task.owned_paths),
                        max=MAX_RECOMMENDED_OWNED_PATHS,
                    ),
                }
            )
        if not task.read_only:
            stacks = _detect_path_stacks(task.owned_paths)
            if len(stacks) >= 2:
                risks.append(
                    {
                        "task_id": task.id,
                        "code": "cross_stack_owned_paths",
                        "severity": "warning",
                        "message": t("risk.cross_stack_owned_paths", stacks=", ".join(stacks)),
                    }
                )

        repo_root = _resolve_task_verify_root(task, config=config)

        total_ctx_bytes = 0
        for cf in task.context_files:
            raw_cf = str(cf or "").strip()
            if not raw_cf:
                continue
            try:
                p = Path(raw_cf).expanduser()
                if p.is_absolute():
                    safe_p = security.assert_safe_path(p)
                elif repo_root is not None:
                    safe_p = security.assert_safe_path(repo_root / p)
                else:
                    safe_p = security.assert_safe_path(p) if p.exists() or p.is_symlink() else p
            except security.UnsafePathError as exc:
                risks.append(
                    {
                        "task_id": task.id,
                        "code": "unsafe_context_path",
                        "severity": "error",
                        "message": t(
                            "risk.unsafe_context_path",
                            path=raw_cf,
                            reason=str(exc),
                        ),
                    }
                )
                continue
            try:
                if safe_p.is_file():
                    total_ctx_bytes += safe_p.stat().st_size
            except OSError:
                continue
        if total_ctx_bytes > MAX_RECOMMENDED_CONTEXT_BYTES:
            kb = total_ctx_bytes / 1024.0
            risks.append(
                {
                    "task_id": task.id,
                    "code": "large_context_files",
                    "severity": "warning",
                    "message": t(
                        "risk.large_context_files",
                        kb=f"{kb:.1f}",
                        task_id=task.id,
                    ),
                }
            )

        if not task.read_only and re.search(
            r"\bTask\s*1\b.*\bTask\s*2\b", task.prompt, re.IGNORECASE | re.DOTALL
        ):
            risks.append(
                {
                    "task_id": task.id,
                    "code": "bundled_multiple_tasks",
                    "severity": "warning",
                    "message": t("risk.bundled_multiple_tasks"),
                }
            )

        if task.verify_cmd:
            missing_bins = _find_missing_verify_binaries(task.verify_cmd)
            if missing_bins:
                joined = ", ".join(f"`{b}`" for b in missing_bins)
                risks.append(
                    {
                        "task_id": task.id,
                        "code": "missing_verify_binary",
                        "severity": "error",
                        "message": t("risk.missing_verify_binary", bins=joined),
                    }
                )
            risks.extend(_analyze_verify_cmd_risks(task, repo_root=repo_root, probe=probe))

        if config is not None and task.model:
            roles = config.get("roles", {})
            role_cfg = roles.get(task.role, {}) if task.role and isinstance(roles, dict) else {}
            effective_profile = task.profile or (
                str(role_cfg.get("profile")).strip()
                if isinstance(role_cfg, dict) and role_cfg.get("profile")
                else None
            )
            if effective_profile:
                target_worker = _infer_task_worker_for_risk(
                    task,
                    config,
                    route=route_by_id.get(task.id),
                )
                if target_worker:
                    configured_primary = _resolve_profile_primary_model(
                        target_worker,
                        effective_profile,
                        config,
                    )
                    if configured_primary and task.model != configured_primary:
                        risks.append(
                            {
                                "task_id": task.id,
                                "code": "explicit_model_overrides_profile",
                                "severity": "warning",
                                "message": t(
                                    "risk.explicit_model_overrides_profile",
                                    profile=effective_profile,
                                    model=task.model,
                                    worker=target_worker,
                                    configured=configured_primary,
                                ),
                            }
                        )

        if task.role == "qa":
            if has_worktree:
                risks.append(
                    {
                        "task_id": task.id,
                        "code": "qa_with_worktree",
                        "severity": "warning",
                        "message": t("risk.qa_with_worktree"),
                    }
                )
            if _prompt_declares_l2_write(task.prompt):
                risks.append(
                    {
                        "task_id": task.id,
                        "code": "qa_inline_l2_forbidden",
                        "severity": "warning",
                        "message": t("risk.qa_inline_l2_forbidden"),
                    }
                )
    return risks


_ENV_ASSIGN_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_SHELL_BUILTINS_AND_KEYWORDS = frozenset(
    {
        "!",
        ".",
        ":",
        "[",
        "[[",
        "alias",
        "bg",
        "break",
        "builtin",
        "case",
        "cd",
        "command",
        "continue",
        "declare",
        "dirs",
        "do",
        "done",
        "echo",
        "elif",
        "else",
        "enable",
        "esac",
        "eval",
        "exec",
        "exit",
        "export",
        "false",
        "fg",
        "fi",
        "for",
        "function",
        "getopts",
        "hash",
        "if",
        "in",
        "jobs",
        "kill",
        "let",
        "local",
        "popd",
        "printf",
        "pushd",
        "pwd",
        "read",
        "readonly",
        "return",
        "select",
        "set",
        "shift",
        "source",
        "test",
        "then",
        "time",
        "times",
        "trap",
        "true",
        "type",
        "typeset",
        "ulimit",
        "umask",
        "unalias",
        "unset",
        "until",
        "wait",
        "while",
    }
)


def _split_top_level_shell_segments(cmd_str: str) -> list[str]:
    """Split *cmd_str* on unquoted `;`, `|`, `||`, `&&`, and newlines."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    i = 0
    n = len(cmd_str)
    while i < n:
        ch = cmd_str[i]
        if escaped:
            buf.append(ch)
            escaped = False
            i += 1
            continue
        if ch == "\\" and quote != "'":
            buf.append(ch)
            escaped = True
            i += 1
            continue
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in (";", "\n"):
            segments.append("".join(buf))
            buf.clear()
            i += 1
            continue
        if ch in ("&", "|"):
            if i + 1 < n and cmd_str[i + 1] == ch:
                segments.append("".join(buf))
                buf.clear()
                i += 2
                continue
            if ch == "|":
                segments.append("".join(buf))
                buf.clear()
                i += 1
                continue
        buf.append(ch)
        i += 1
    if buf:
        segments.append("".join(buf))
    return segments


def _preserve_windows_path_backslashes(seg: str) -> str:
    """Double unquoted backslashes preceding path characters so POSIX shlex keeps Windows paths."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if quote is not None:
            out.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                out.append(seg[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            nxt = seg[i + 1]
            if nxt.isalnum() or nxt in (".", "_", "-"):
                out.append("\\\\")
                i += 1
                continue
            out.append(ch)
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_verify_binaries(verify_cmd: str) -> list[str]:
    """Extract leading external command names from shell segments in *verify_cmd*."""
    binaries: list[str] = []
    seen: set[str] = set()
    for raw_seg in _split_top_level_shell_segments(verify_cmd.strip()):
        seg = raw_seg.strip().lstrip("(").strip()
        if not seg or seg.startswith("#"):
            continue
        try:
            tokens = shlex.split(_preserve_windows_path_backslashes(seg), posix=True)
        except ValueError:
            tokens = seg.split()
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if tok in ("export", "env"):
                idx += 1
                while idx < len(tokens) and (
                    _ENV_ASSIGN_TOKEN_RE.match(tokens[idx]) or tokens[idx].startswith("-")
                ):
                    idx += 1
                continue
            if _ENV_ASSIGN_TOKEN_RE.match(tok) or tok == "!":
                idx += 1
                continue
            break
        if idx >= len(tokens):
            continue
        cmd = tokens[idx].lstrip("(")
        if (
            not cmd
            or cmd in _SHELL_BUILTINS_AND_KEYWORDS
            or "/" in cmd
            or "\\" in cmd
            or "$" in cmd
            or "`" in cmd
            or "(" in cmd
            or ")" in cmd
            or cmd.startswith("-")
        ):
            continue
        if cmd not in seen:
            seen.add(cmd)
            binaries.append(cmd)
    return binaries


def _find_missing_verify_binaries(
    verify_cmd: str,
    *,
    search_path: str | None = None,
) -> list[str]:
    effective_path = (
        augment_toolchain_path(os.environ.get("PATH"), home=os.environ.get("HOME") or None)
        if search_path is None
        else search_path
    )
    return [b for b in _extract_verify_binaries(verify_cmd) if shutil.which(b, path=effective_path) is None]


_PYTEST_OPTS_WITH_VALUE = frozenset(
    {
        "-c",
        "-k",
        "-m",
        "-n",
        "-o",
        "-p",
        "-W",
        "--basetemp",
        "--confcutdir",
        "--cov",
        "--cov-config",
        "--cov-report",
        "--durations",
        "--durations-min",
        "--ignore",
        "--ignore-glob",
        "--import-mode",
        "--junitxml",
        "--log-cli-level",
        "--log-level",
        "--maxfail",
        "--override-ini",
        "--rootdir",
        "--tb",
    }
)
_PNPM_OPTS_WITH_VALUE = frozenset({"-C", "--dir", "--filter", "-F", "--workspace-root"})
_DOTTED_TESTS_MOD_RE = re.compile(r"^tests\.[A-Za-z_][A-Za-z0-9_.]*$")
_WINDOWS_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")
_VENV_PYTHON_PATH_RE = re.compile(
    r"(?:^|/)(?:\.venv|venv)/(?:bin|Scripts)/python[^/]*$",
    re.IGNORECASE,
)
_WORKTREE_VENV_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:\.venv(?:[\\/]|$|[\s'\":;&|)])|venv[\\/]|node_modules[\\/]\.bin(?:[\\/]|$|[\s'\":;&|)]))",
    re.IGNORECASE,
)
_PKG_MANAGER_BUILTIN_SUBCOMMANDS = frozenset(
    {
        "add",
        "audit",
        "bin",
        "cache",
        "ci",
        "config",
        "create",
        "dedupe",
        "dlx",
        "doctor",
        "env",
        "exec",
        "fetch",
        "get",
        "help",
        "i",
        "import",
        "info",
        "init",
        "install",
        "link",
        "list",
        "login",
        "logout",
        "ls",
        "node",
        "outdated",
        "pack",
        "patch",
        "patch-commit",
        "prune",
        "publish",
        "rebuild",
        "remove",
        "rm",
        "root",
        "run",
        "run-script",
        "self-update",
        "set",
        "setup",
        "store",
        "un",
        "uninstall",
        "unlink",
        "up",
        "update",
        "upgrade",
        "version",
        "view",
        "whoami",
        "why",
        "workspace",
        "workspaces",
    }
)
_PYTHON_OPTS_WITH_VALUE = frozenset({"-W", "-X", "--check-hash-based-pycs"})
_MAX_LISTED_PACKAGE_SCRIPTS = 6
_PYTHON_MODULE_PROBE_TIMEOUT_SECONDS = 3


def _resolve_task_verify_root(
    task: TaskSpec,
    *,
    config: dict[str, Any] | None = None,
) -> Path | None:
    """Best-effort resolution of the primary directory where verify_cmd executes."""
    ws = (task.workspace or "").strip()
    if not ws:
        return None
    if config is not None:
        try:
            from .workspace import resolve_target

            ws_info = resolve_target(ws, config)
            if ws_info.repos:
                if task.write_repos:
                    wanted = set(task.write_repos)
                    for repo in ws_info.repos:
                        if repo.name in wanted:
                            rp = Path(repo.path)
                            if rp.is_dir():
                                return rp
                first_repo = Path(ws_info.repos[0].path)
                if first_repo.is_dir():
                    return first_repo
            ws_path = Path(ws_info.path)
            if ws_path.is_dir():
                return ws_path
        except Exception:
            pass
    direct = Path(ws).expanduser()
    return direct if direct.is_dir() else None


def _tokenize_verify_segment(seg: str) -> tuple[list[str], int, bool]:
    """Return ``(tokens, cmd_index, sets_pythonpath)`` for a single shell segment."""
    try:
        tokens = shlex.split(_preserve_windows_path_backslashes(seg), posix=True)
    except ValueError:
        tokens = seg.split()
    idx = 0
    sets_pythonpath = False
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in ("export", "env"):
            idx += 1
            while idx < len(tokens) and (
                _ENV_ASSIGN_TOKEN_RE.match(tokens[idx]) or tokens[idx].startswith("-")
            ):
                if tokens[idx].startswith("PYTHONPATH="):
                    sets_pythonpath = True
                idx += 1
            continue
        if _ENV_ASSIGN_TOKEN_RE.match(tok):
            if tok.startswith("PYTHONPATH="):
                sets_pythonpath = True
            idx += 1
            continue
        if tok == "!":
            idx += 1
            continue
        break
    return tokens, idx, sets_pythonpath


def _find_local_venv_python(
    cwd: Path | None,
    repo_root: Path | None,
) -> tuple[str, Path] | None:
    """Return ``(display_python_path, venv_dir)`` if a local venv exists in *cwd* or *repo_root*."""
    candidates: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for base, prefix in ((cwd, ""), (repo_root, "")):
        if base is None:
            continue
        try:
            resolved = base.resolve()
        except OSError:
            resolved = base
        if resolved in seen:
            continue
        seen.add(resolved)
        candidates.append((base, prefix))

    for base, _ in candidates:
        for venv_name in (".venv", "venv"):
            venv_dir = base / venv_name
            for rel_py in (
                Path("bin") / "python",
                Path("bin") / "python3",
                Path("Scripts") / "python.exe",
            ):
                py_path = venv_dir / rel_py
                if py_path.is_file():
                    rel_display = (Path(venv_name) / rel_py).as_posix()
                    if cwd is not None and base != cwd:
                        try:
                            rel_display = Path(os.path.relpath(py_path, cwd)).as_posix()
                        except ValueError:
                            rel_display = py_path.as_posix()
                    return rel_display, venv_dir
    return None


def _is_python_executable(cmd: str) -> bool:
    name = Path(cmd.replace("\\", "/")).name.lower()
    return name in {"python", "python3", "python.exe", "python3.exe"} or re.fullmatch(
        r"python3\.\d+(?:\.exe)?", name
    ) is not None


def _is_pytest_executable(cmd: str) -> bool:
    name = Path(cmd.replace("\\", "/")).name.lower()
    return name in {"pytest", "pytest.exe"}


def _is_unscoped_pytest_args(args: list[str]) -> bool:
    """Return True when pytest arguments target the entire suite (no paths or -k filter)."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return i + 1 >= len(args)
        if tok == "-k" or tok.startswith("-k=") or tok.startswith("-k"):
            return False
        if tok in _PYTEST_OPTS_WITH_VALUE:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        # Any positional test file/dir/nodeid scopes the run
        return False
    return True


def _detect_repo_wide_verify_segment(cmd: str, args: list[str]) -> str | None:
    """Return a short command label if the segment runs an unscoped repo-wide lint or test."""
    base = Path(cmd.replace("\\", "/")).name.lower()

    # 1. Whole-repo JS/TS lint via package manager or `eslint .`
    if base in {"pnpm", "npm", "yarn"}:
        # Strip leading options like `--dir ui` or `-C ui`
        rest: list[str] = []
        i = 0
        while i < len(args):
            tok = args[i]
            if tok in _PNPM_OPTS_WITH_VALUE:
                i += 2
                continue
            if tok.startswith(("--dir=", "--filter=")):
                i += 1
                continue
            rest = args[i:]
            break
        if rest:
            if rest[0] == "run" and len(rest) >= 2:
                script_name = rest[1]
                script_args = rest[2:]
            else:
                script_name = rest[0]
                script_args = rest[1:]
            if script_name == "lint":
                # Only flag when no explicit file targets are passed after `--` or directly
                positional = [a for a in script_args if a != "--" and not a.startswith("-")]
                if not positional:
                    return f"{base} lint"
            if script_name == "exec" and len(script_args) >= 2:
                exec_tokens = [a for a in script_args if a != "--"]
                if exec_tokens and exec_tokens[0] == "eslint" and "." in exec_tokens[1:]:
                    return f"{base} exec eslint ."

    if base in {"eslint", "npx"}:
        eslint_args = args
        if base == "npx":
            j = 0
            while j < len(args) and args[j].startswith("-"):
                j += 1
            if j < len(args) and args[j] == "eslint":
                eslint_args = args[j + 1 :]
            else:
                eslint_args = []
        if "." in eslint_args:
            return f"{base} eslint ." if base == "npx" else "eslint ."

    # 2. Unscoped pytest (`pytest -q`, `.venv/bin/python -m pytest -q`, `uv run pytest`)
    if _is_pytest_executable(cmd):
        if _is_unscoped_pytest_args(args):
            return f"{base} {' '.join(args)}".strip()
    elif _is_python_executable(cmd) and len(args) >= 2 and args[0] == "-m":
        mod = args[1]
        mod_args = args[2:]
        if mod == "pytest" and _is_unscoped_pytest_args(mod_args):
            return f"{base} -m pytest {' '.join(mod_args)}".strip()
        if mod == "unittest" and mod_args and mod_args[0] == "discover":
            # Flag `unittest discover` unless narrowed to a specific test file pattern without `*`
            p_val: str | None = None
            for idx_a, tok in enumerate(mod_args[1:], start=1):
                if tok in ("-p", "--pattern") and idx_a + 1 < len(mod_args):
                    p_val = mod_args[idx_a + 1]
                elif tok.startswith("--pattern="):
                    p_val = tok.split("=", 1)[1]
            if p_val is None or "*" in p_val or "?" in p_val:
                return f"{base} -m unittest discover"

    return None


def _has_scoped_owned_paths(owned_paths: list[str]) -> bool:
    if not owned_paths:
        return False
    for raw in owned_paths:
        norm = raw.replace("\\", "/").strip().strip("/")
        if norm in ("", ".", "*", "**"):
            return False
    return True


def _extract_bare_python_third_party_imports(
    args: list[str],
    *,
    cwd: Path | None = None,
    repo_root: Path | None = None,
) -> list[str]:
    """Return non-stdlib, non-local top-level imports used inside ``python -c <code>``."""
    code: str | None = None
    for i, tok in enumerate(args):
        if tok == "-c" and i + 1 < len(args):
            code = args[i + 1]
            break
    if not code:
        return []
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []

    found: list[str] = []
    seen: set[str] = set()
    search_dirs = [d for d in (cwd, repo_root) if d is not None]
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name.split(".", 1)[0] for alias in node.names if alias.name]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names = [node.module.split(".", 1)[0]]
        for mod in names:
            if not mod or mod in seen or mod in sys.stdlib_module_names:
                continue
            is_local = any(
                (base / f"{mod}.py").is_file() or (base / mod).is_dir()
                for base in search_dirs
            )
            if is_local:
                continue
            seen.add(mod)
            found.append(mod)
    return found


def _is_path_absolute(raw_path: str) -> bool:
    return (
        raw_path.startswith("/")
        or bool(_WINDOWS_DRIVE_ABS_RE.match(raw_path))
        or Path(raw_path).is_absolute()
    )


def _is_executable_file(target: Path) -> bool:
    if target.is_file():
        return True
    if os.name == "nt" and not target.suffix and target.with_suffix(".exe").is_file():
        return True
    return False


def _suggest_venv_python_replacement(
    abs_cwd: Path | None,
    repo_root: Path | None,
    *,
    search_path: str | None = None,
) -> str | None:
    """Suggest an existing repo venv Python or PATH python3/python when a venv path is missing."""
    venv_hit = _find_local_venv_python(abs_cwd, repo_root)
    if venv_hit is not None:
        return venv_hit[0]
    effective_path = (
        augment_toolchain_path(os.environ.get("PATH"), home=os.environ.get("HOME") or None)
        if search_path is None
        else search_path
    )
    for candidate in ("python3", "python"):
        if shutil.which(candidate, path=effective_path) is not None:
            return candidate
    return None


def _is_dir_covered_by_owned_paths(rel_dir: str, owned_paths: list[str]) -> bool:
    """Return True if *rel_dir* (repo-relative POSIX path) is covered by *owned_paths*."""
    norm_dir = rel_dir.replace("\\", "/").strip().strip("/")
    while norm_dir.startswith("./"):
        norm_dir = norm_dir[2:]
    if not norm_dir or norm_dir == ".":
        return False

    for raw in owned_paths:
        pat = raw.replace("\\", "/").strip().strip("/")
        while pat.startswith("./"):
            pat = pat[2:]
        if not pat or pat in (".", "*", "**"):
            continue
        if pat == norm_dir:
            return True
        if pat.startswith(norm_dir + "/"):
            return True
        if norm_dir.startswith(pat + "/"):
            return True
        if any(ch in pat for ch in ("*", "?", "[")):
            stripped = pat
            while stripped.endswith(("/**", "/*")):
                stripped = stripped.rsplit("/", 1)[0]
            if stripped and (
                stripped == norm_dir
                or stripped.startswith(norm_dir + "/")
                or norm_dir.startswith(stripped + "/")
            ):
                return True
            if fnmatch.fnmatchcase(norm_dir, pat) or fnmatch.fnmatchcase(norm_dir + "/_", pat):
                return True
    return False


def _extract_package_script_target(
    cmd: str,
    args: list[str],
    abs_cwd: Path | None,
) -> tuple[str, str, Path] | None:
    """Return ``(pm, script_name, pkg_dir)`` if *cmd* invokes a package.json script."""
    base = Path(cmd.replace("\\", "/")).name.lower()
    pm = base[:-4] if base.endswith((".cmd", ".exe")) else base
    if pm not in {"npm", "pnpm", "yarn"}:
        return None

    target_dir_override: str | None = None
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return None
        if tok in ("--if-present", "-r", "--recursive", "--workspaces"):
            return None
        if tok in ("-F", "--filter") or tok.startswith("--filter="):
            return None
        if pm == "npm" and (tok in ("-w", "--workspace") or tok.startswith("--workspace=")):
            return None
        if pm == "pnpm" and tok in ("-C", "--dir"):
            if i + 1 < len(args):
                target_dir_override = args[i + 1]
                i += 2
                continue
            return None
        if pm == "pnpm" and tok.startswith("--dir="):
            target_dir_override = tok.split("=", 1)[1]
            i += 1
            continue
        if pm == "npm" and tok == "--prefix":
            if i + 1 < len(args):
                target_dir_override = args[i + 1]
                i += 2
                continue
            return None
        if pm == "npm" and tok.startswith("--prefix="):
            target_dir_override = tok.split("=", 1)[1]
            i += 1
            continue
        if pm == "yarn" and tok == "--cwd":
            if i + 1 < len(args):
                target_dir_override = args[i + 1]
                i += 2
                continue
            return None
        if pm == "yarn" and tok.startswith("--cwd="):
            target_dir_override = tok.split("=", 1)[1]
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break

    if i >= len(args):
        return None

    subcmd = args[i]
    rest = args[i + 1 :]
    script_name: str | None = None

    if pm == "npm":
        if subcmd not in {"run", "run-script"}:
            return None
        j = 0
        while j < len(rest):
            tok = rest[j]
            if tok in ("--if-present", "-w", "--workspace", "--workspaces") or tok.startswith("--workspace="):
                return None
            if tok == "--prefix" and j + 1 < len(rest):
                target_dir_override = rest[j + 1]
                j += 2
                continue
            if tok.startswith("--prefix="):
                target_dir_override = tok.split("=", 1)[1]
                j += 1
                continue
            if tok == "--":
                return None
            if tok.startswith("-"):
                j += 1
                continue
            script_name = tok
            break
    else:
        if subcmd == "run":
            j = 0
            while j < len(rest):
                tok = rest[j]
                if tok in ("--if-present", "-r", "--recursive", "-F", "--filter") or tok.startswith("--filter="):
                    return None
                if tok == "--":
                    return None
                if tok.startswith("-"):
                    j += 1
                    continue
                script_name = tok
                break
        elif subcmd in _PKG_MANAGER_BUILTIN_SUBCOMMANDS:
            return None
        else:
            if any(
                tok in ("--if-present", "-r", "--recursive", "-F", "--filter") or tok.startswith("--filter=")
                for tok in rest
            ):
                return None
            script_name = subcmd

    if not script_name or "$" in script_name or "`" in script_name:
        return None

    if target_dir_override:
        if "$" in target_dir_override or "`" in target_dir_override:
            return None
        if _is_path_absolute(target_dir_override):
            pkg_dir = Path(target_dir_override)
        elif abs_cwd is not None:
            pkg_dir = abs_cwd / target_dir_override.replace("\\", "/")
        else:
            return None
    else:
        pkg_dir = abs_cwd

    if pkg_dir is None or not pkg_dir.is_dir():
        return None
    return pm, script_name, pkg_dir


def _extract_python_dash_m_module(args: list[str]) -> str | None:
    """Extract `<mod>` from Python CLI arguments like `[-u] -m <mod> ...`."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "-m":
            if i + 1 < len(args):
                mod = args[i + 1].strip()
                if mod and "$" not in mod and "`" not in mod and not mod.startswith("-"):
                    return mod
            return None
        if tok == "-c" or tok == "--" or not tok.startswith("-"):
            return None
        if tok in _PYTHON_OPTS_WITH_VALUE:
            i += 2
            continue
        i += 1
    return None


def _resolve_existing_python_executable(
    cmd: str,
    abs_cwd: Path | None,
    *,
    search_path: str | None = None,
) -> str | None:
    """Resolve an existing Python executable path for `probe=True` checks."""
    if "$" in cmd or "`" in cmd:
        return None
    if "/" in cmd or "\\" in cmd:
        if cmd.startswith("~/"):
            target = Path(cmd).expanduser()
        elif _is_path_absolute(cmd):
            target = Path(cmd)
        elif abs_cwd is not None and abs_cwd.is_dir():
            target = abs_cwd / cmd.replace("\\", "/")
        else:
            return None
        if target.is_file():
            return str(target)
        if os.name == "nt" and not target.suffix and target.with_suffix(".exe").is_file():
            return str(target.with_suffix(".exe"))
        return None

    effective_path = (
        augment_toolchain_path(os.environ.get("PATH"), home=os.environ.get("HOME") or None)
        if search_path is None
        else search_path
    )
    return shutil.which(cmd, path=effective_path)


def _probe_python_module_exists(
    py_path: str,
    module_name: str,
    *,
    cwd: Path | None = None,
) -> bool | None:
    """Return True if *module_name* is importable, False if missing, None if probe could not run."""
    run_cwd = str(cwd) if cwd is not None and cwd.is_dir() else None
    try:
        proc = subprocess.run(
            [
                py_path,
                "-c",
                "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec(sys.argv[1]) else 1)",
                module_name,
            ],
            cwd=run_cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PYTHON_MODULE_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.returncode == 0


def _analyze_verify_cmd_risks(
    task: TaskSpec,
    *,
    repo_root: Path | None = None,
    probe: bool = False,
) -> list[dict[str, str]]:
    """Run static and optional probe preflight checks on *task.verify_cmd*."""
    verify_cmd = (task.verify_cmd or "").strip()
    if not verify_cmd:
        return []

    risks: list[dict[str, str]] = []
    emitted_codes: set[str] = set()

    rel_parts: list[str] = []
    known_rel = True
    abs_cwd: Path | None = repo_root

    def _emit(code: str, message: str, *, severity: str = "warning") -> None:
        if code in emitted_codes:
            return
        emitted_codes.add(code)
        risks.append(
            {
                "task_id": task.id,
                "code": code,
                "severity": severity,
                "message": message,
            }
        )

    if (
        task.isolation == "worktree"
        and task.bootstrap_strategy == "none"
        and _WORKTREE_VENV_REF_RE.search(verify_cmd)
    ):
        _emit(
            "verify_worktree_unbootstrapped_venv",
            t("risk.verify_worktree_unbootstrapped_venv"),
            severity="warning",
        )

    for raw_seg in _split_top_level_shell_segments(verify_cmd):
        seg = raw_seg.strip().lstrip("(").strip()
        if not seg or seg.startswith("#"):
            continue
        tokens, idx, sets_pythonpath = _tokenize_verify_segment(seg)
        if idx >= len(tokens):
            continue
        cmd = tokens[idx].lstrip("(")
        args = tokens[idx + 1 :]

        # Track working directory changes via `cd`
        if cmd == "cd":
            cd_arg: str | None = None
            cd_i = 0
            while cd_i < len(args):
                if args[cd_i] == "--":
                    if cd_i + 1 < len(args):
                        cd_arg = args[cd_i + 1]
                    break
                if args[cd_i] in ("-L", "-P", "-e", "-@"):
                    cd_i += 1
                    continue
                cd_arg = args[cd_i]
                break

            if (
                not cd_arg
                or cd_arg in ("-", "~")
                or cd_arg.startswith(("~/", "$"))
                or "$" in cd_arg
                or "`" in cd_arg
            ):
                rel_parts = []
                known_rel = False
                abs_cwd = None
            elif _is_path_absolute(cd_arg):
                rel_parts = []
                known_rel = False
                p_abs = Path(cd_arg)
                if repo_root is not None and not p_abs.is_dir():
                    covered = False
                    try:
                        rel_to_root = p_abs.resolve(strict=False).relative_to(repo_root.resolve())
                        covered = _is_dir_covered_by_owned_paths(rel_to_root.as_posix(), task.owned_paths)
                    except (OSError, ValueError):
                        covered = False
                    if not covered:
                        _emit(
                            "missing_verify_cwd",
                            t("risk.missing_verify_cwd", dir=cd_arg),
                            severity="error",
                        )
                abs_cwd = p_abs if p_abs.is_dir() else None
            else:
                target_norm = cd_arg.replace("\\", "/")
                for part in PurePosixPath(target_norm).parts:
                    if part in ("", "."):
                        continue
                    if part == "..":
                        if rel_parts:
                            rel_parts.pop()
                        else:
                            known_rel = False
                            if abs_cwd is not None:
                                abs_cwd = abs_cwd.parent
                    else:
                        rel_parts.append(part)
                if known_rel and repo_root is not None:
                    cand = repo_root.joinpath(*rel_parts) if rel_parts else repo_root
                    abs_cwd = cand
                    if not cand.is_dir():
                        rel_display = "/".join(rel_parts)
                        if not _is_dir_covered_by_owned_paths(rel_display, task.owned_paths):
                            _emit(
                                "missing_verify_cwd",
                                t("risk.missing_verify_cwd", dir=cd_arg),
                                severity="error",
                            )
                elif abs_cwd is not None and not known_rel:
                    cand = abs_cwd / target_norm
                    if repo_root is not None and not cand.is_dir():
                        _emit(
                            "missing_verify_cwd",
                            t("risk.missing_verify_cwd", dir=cd_arg),
                            severity="error",
                        )
                    abs_cwd = cand if cand.is_dir() else None
            continue

        # 0a. Path-qualified executable existence check (contains `/` or `\`)
        if (
            ("/" in cmd or "\\" in cmd)
            and "$" not in cmd
            and "`" not in cmd
            and "(" not in cmd
            and ")" not in cmd
            and not cmd.startswith("-")
        ):
            target_exec: Path | None = None
            if cmd.startswith("~/"):
                target_exec = Path(cmd).expanduser()
            elif _is_path_absolute(cmd):
                target_exec = Path(cmd)
            elif abs_cwd is not None and abs_cwd.is_dir():
                target_exec = abs_cwd / cmd.replace("\\", "/")

            if target_exec is not None and not _is_executable_file(target_exec):
                cmd_posix = cmd.replace("\\", "/")
                suggestion: str | None = None
                if _VENV_PYTHON_PATH_RE.search(cmd_posix):
                    suggestion = _suggest_venv_python_replacement(abs_cwd, repo_root)
                if suggestion:
                    _emit(
                        "missing_verify_path_executable",
                        t(
                            "risk.missing_verify_path_executable_with_suggestion",
                            path=cmd,
                            suggestion=suggestion,
                        ),
                        severity="error",
                    )
                else:
                    _emit(
                        "missing_verify_path_executable",
                        t("risk.missing_verify_path_executable", path=cmd),
                        severity="error",
                    )

        # 0b. Package manager script existence check (`package.json` `scripts`)
        pkg_script_target = _extract_package_script_target(cmd, args, abs_cwd)
        if pkg_script_target is not None:
            pm_name, script_name, pkg_dir = pkg_script_target
            pkg_json_path = pkg_dir / "package.json"
            if pkg_json_path.is_file():
                try:
                    pkg_data = json.loads(pkg_json_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    pkg_data = None
                if isinstance(pkg_data, dict) and isinstance(pkg_data.get("scripts"), dict):
                    scripts_map = pkg_data["scripts"]
                    if script_name not in scripts_map:
                        avail_names = [str(k) for k in scripts_map.keys()]
                        if avail_names:
                            shown = avail_names[:_MAX_LISTED_PACKAGE_SCRIPTS]
                            avail_text = ", ".join(f"`{name}`" for name in shown)
                            if len(avail_names) > _MAX_LISTED_PACKAGE_SCRIPTS:
                                avail_text += ", ..."
                        else:
                            avail_text = t("cli.common.none")
                        pkg_display = "package.json"
                        if repo_root is not None:
                            try:
                                pkg_display = pkg_json_path.resolve().relative_to(repo_root.resolve()).as_posix()
                            except (OSError, ValueError):
                                pkg_display = "package.json"
                        _emit(
                            "missing_package_script",
                            t(
                                "risk.missing_package_script",
                                pm=pm_name,
                                script=script_name,
                                pkg_json=pkg_display,
                                available=avail_text,
                            ),
                            severity="error",
                        )

        # 0c. Optional live Python module probe (`<py> -m <mod>` when `probe=True`)
        if probe and _is_python_executable(cmd):
            mod_name = _extract_python_dash_m_module(args)
            if mod_name:
                py_exec = _resolve_existing_python_executable(cmd, abs_cwd)
                if py_exec is not None:
                    probe_ok = _probe_python_module_exists(py_exec, mod_name, cwd=abs_cwd or repo_root)
                    if probe_ok is False:
                        _emit(
                            "missing_python_module",
                            t("risk.missing_python_module", python=cmd, module=mod_name),
                            severity="error",
                        )

        # 1. Redundant relative path prefix after `cd <subpath>`
        if known_rel and rel_parts:
            rel_dir = "/".join(rel_parts)
            dup_re = re.compile(rf"(?<![A-Za-z0-9_./~:\\-]){re.escape(rel_dir)}/")
            if dup_re.search(seg):
                _emit(
                    "verify_redundant_cd_path",
                    t("risk.verify_redundant_cd_path", cd_dir=rel_dir),
                )

        # 2. Bare `pytest` / `python` / `python3` when a local venv exists (or bare `pytest`)
        if cmd in ("pytest", "python", "python3"):
            venv_hit = _find_local_venv_python(abs_cwd, repo_root)
            if venv_hit is not None:
                venv_py, _ = venv_hit
                suggested = f"{venv_py} -m pytest" if cmd == "pytest" else venv_py
                _emit(
                    "verify_bare_python_in_venv",
                    t(
                        "risk.verify_bare_python_in_venv",
                        cmd=cmd,
                        suggested=suggested,
                    ),
                )
            elif cmd == "pytest" and not sets_pythonpath:
                _emit(
                    "verify_bare_pytest",
                    t("risk.verify_bare_pytest"),
                )
            elif cmd in ("python", "python3"):
                third_party = _extract_bare_python_third_party_imports(
                    args,
                    cwd=abs_cwd,
                    repo_root=repo_root,
                )
                if third_party:
                    joined = ", ".join(f"`{m}`" for m in third_party)
                    _emit(
                        "verify_bare_python_third_party",
                        t(
                            "risk.verify_bare_python_third_party",
                            cmd=cmd,
                            modules=joined,
                        ),
                    )

        # 3. `python -m unittest tests.<mod>` when `tests/` lacks `__init__.py`
        if _is_python_executable(cmd) and len(args) >= 3 and args[0] == "-m" and args[1] == "unittest":
            dotted_targets = [a for a in args[2:] if _DOTTED_TESTS_MOD_RE.match(a)]
            if dotted_targets:
                check_dir = abs_cwd or repo_root
                if check_dir is not None:
                    tests_dir = check_dir / "tests"
                    if tests_dir.is_dir() and not (tests_dir / "__init__.py").is_file():
                        _emit(
                            "verify_unittest_dotted_tests",
                            t("risk.verify_unittest_dotted_tests", target=dotted_targets[0]),
                        )

        # 4. Repo-wide lint/test on a writable task with scoped owned_paths
        if not task.read_only and _has_scoped_owned_paths(task.owned_paths):
            wide_label = _detect_repo_wide_verify_segment(cmd, args)
            if wide_label:
                _emit(
                    "verify_repo_wide_check",
                    t("risk.verify_repo_wide_check", cmd=wide_label),
                )

    return risks


def classify_context_file(path_str: str) -> Literal["spec", "plan", "qa-report", "general"]:
    """Classify a context file into its artifact category."""
    norm = path_str.replace("\\", "/")
    name = Path(norm).name
    if (
        "/docs/context/" in norm
        or norm.startswith("docs/context/")
        or "/docs/specs/" in norm
        or norm.startswith("docs/specs/")
    ):
        return "spec"
    if (
        (name.startswith("task-") and name.endswith("-brief.md"))
        or name.endswith("-plan.md")
        or "/docs/plans/" in norm
        or norm.startswith("docs/plans/")
    ):
        return "plan"
    if "/.qa-artifacts/" in norm or norm.startswith(".qa-artifacts/"):
        return "qa-report"
    return "general"


_SENTENCE_END = "。！？!?"


def task_opening_line(prompt: str) -> str:
    """First sentence of the task, used as the worker session title."""
    for line in prompt.splitlines():
        text = line.strip()
        if not text:
            continue
        for idx, ch in enumerate(text):
            if ch in _SENTENCE_END:
                return text[: idx + 1].strip()
        return text
    return ""


def compose_task_prompt(
    task: TaskSpec,
    route: RouteDecision,
    dependency_summaries: dict[str, TaskResult] | None = None,
    execution_write_dirs: dict[str, str] | None = None,
    execution_read_dirs: dict[str, str] | None = None,
    verify_command: str | None = None,
    shared_context: str | None = None,
) -> str:
    """Build the per-task prompt in stable-prefix-first order for prompt caching."""
    lines: list[str] = []

    shared_ctx = (shared_context or "").strip()
    if shared_ctx:
        lines.append("## 公共上下文")
        lines.append(shared_ctx)
        lines.append("")

    lines.append("## 边界")

    write_map = execution_write_dirs or {}
    read_map = execution_read_dirs or {}

    if write_map:
        for repo_name, repo_path in write_map.items():
            lines.append(f"- 可写 `{repo_name}`: `{repo_path}`")
    else:
        lines.append(f"- 主工作目录 `{route.primary_repo}`")

    for repo_name, repo_path in read_map.items():
        lines.append(f"- 只读 `{repo_name}`: `{repo_path}`")

    if task.read_only:
        lines.append("- 本任务只读")

    if task.context_files:
        lines.append("")
        lines.append("## 参考")
        for cf in task.context_files:
            kind = classify_context_file(cf)
            lines.append(f"- [{kind}] `{cf}`")

    if task.owned_paths:
        lines.append("")
        lines.append("## 白名单")
        for pat in task.owned_paths:
            lines.append(f"- 白名单 `{pat}`")

    if dependency_summaries:
        lines.append("")
        lines.append("## 上游")
        for dep_id, dep_res in dependency_summaries.items():
            lines.append(f"- `{dep_id}`（状态：{dep_res.status}，执行者：{dep_res.worker}）")
            if dep_res.changed_files:
                flat_files = [
                    f"{repo}:{f}"
                    for repo, files in dep_res.changed_files.items()
                    for f in files
                ]
                if flat_files:
                    lines.append(f"  - 改动文件：{', '.join(flat_files[:20])}")
            if dep_res.response_summary:
                snippet = dep_res.response_summary.strip().replace("\n", " ")[:400]
                lines.append(f"  - 结果摘要：{snippet}")

    lines.append("")
    lines.append("## 任务")
    lines.append(task.prompt.strip())

    shown_verify = task.verify_cmd if verify_command is None else verify_command
    if shown_verify and task.verify_strict:
        lines.append("")
        lines.append("## 验证")
        lines.append(f"`{shown_verify}`")

    return "\n".join(lines)
