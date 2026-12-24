"""Context adapters and plan risk analyzers for spec, plan, and QA report artifacts."""

from __future__ import annotations

import ast
import os
import re
import shlex
import shutil
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Literal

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


def analyze_plan_risks(
    plan: PlanSpec,
    *,
    config: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Analyze a PlanSpec for task-granularity, context-bloat, and verify_cmd anti-patterns."""
    warnings: list[dict[str, str]] = []
    has_worktree = any(task_item.isolation == "worktree" for task_item in plan.tasks)
    for task in plan.tasks:
        if not task.read_only and not task.owned_paths:
            warnings.append(
                {
                    "task_id": task.id,
                    "code": "missing_owned_paths",
                    "message": t("risk.missing_owned_paths"),
                }
            )
        if not task.read_only and len(task.owned_paths) > MAX_RECOMMENDED_OWNED_PATHS:
            warnings.append(
                {
                    "task_id": task.id,
                    "code": "too_many_owned_paths",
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
                warnings.append(
                    {
                        "task_id": task.id,
                        "code": "cross_stack_owned_paths",
                        "message": t("risk.cross_stack_owned_paths", stacks=", ".join(stacks)),
                    }
                )

        total_ctx_bytes = 0
        for cf in task.context_files:
            try:
                p = Path(cf).expanduser()
                if p.is_file():
                    total_ctx_bytes += p.stat().st_size
            except OSError:
                continue
        if total_ctx_bytes > MAX_RECOMMENDED_CONTEXT_BYTES:
            kb = total_ctx_bytes / 1024.0
            warnings.append(
                {
                    "task_id": task.id,
                    "code": "large_context_files",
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
            warnings.append(
                {
                    "task_id": task.id,
                    "code": "bundled_multiple_tasks",
                    "message": t("risk.bundled_multiple_tasks"),
                }
            )

        if task.verify_cmd:
            missing_bins = _find_missing_verify_binaries(task.verify_cmd)
            if missing_bins:
                joined = ", ".join(f"`{b}`" for b in missing_bins)
                warnings.append(
                    {
                        "task_id": task.id,
                        "code": "missing_verify_binary",
                        "message": t("risk.missing_verify_binary", bins=joined),
                    }
                )
            repo_root = _resolve_task_verify_root(task, config=config)
            warnings.extend(_analyze_verify_cmd_risks(task, repo_root=repo_root))

        if task.role == "qa":
            if has_worktree:
                warnings.append(
                    {
                        "task_id": task.id,
                        "code": "qa_with_worktree",
                        "message": t("risk.qa_with_worktree"),
                    }
                )
            if _prompt_declares_l2_write(task.prompt):
                warnings.append(
                    {
                        "task_id": task.id,
                        "code": "qa_inline_l2_forbidden",
                        "message": t("risk.qa_inline_l2_forbidden"),
                    }
                )
    return warnings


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


def _extract_verify_binaries(verify_cmd: str) -> list[str]:
    """Extract leading external command names from shell segments in *verify_cmd*."""
    binaries: list[str] = []
    seen: set[str] = set()
    for raw_seg in _split_top_level_shell_segments(verify_cmd.strip()):
        seg = raw_seg.strip().lstrip("(").strip()
        if not seg or seg.startswith("#"):
            continue
        try:
            tokens = shlex.split(seg, posix=True)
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
        tokens = shlex.split(seg, posix=True)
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


def _analyze_verify_cmd_risks(
    task: TaskSpec,
    *,
    repo_root: Path | None = None,
) -> list[dict[str, str]]:
    """Run static anti-pattern checks on *task.verify_cmd* to catch common verify_failed causes."""
    verify_cmd = (task.verify_cmd or "").strip()
    if not verify_cmd:
        return []

    warnings: list[dict[str, str]] = []
    emitted_codes: set[str] = set()

    rel_parts: list[str] = []
    known_rel = True
    abs_cwd: Path | None = repo_root

    def _emit(code: str, message: str) -> None:
        if code in emitted_codes:
            return
        emitted_codes.add(code)
        warnings.append({"task_id": task.id, "code": code, "message": message})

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
            if not args or args[0] in ("-", "~") or args[0].startswith(("~/", "$")):
                rel_parts = []
                known_rel = False
                abs_cwd = None
            elif args[0].startswith("/"):
                rel_parts = []
                known_rel = False
                p_abs = Path(args[0])
                abs_cwd = p_abs if p_abs.is_dir() else None
            else:
                target_norm = args[0].replace("\\", "/")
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
                    abs_cwd = repo_root.joinpath(*rel_parts) if rel_parts else repo_root
                elif abs_cwd is not None and not known_rel:
                    cand = abs_cwd / target_norm
                    abs_cwd = cand if cand.is_dir() else None
            continue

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

    return warnings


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
) -> str:
    """Build the per-task prompt. Executor discipline is loaded as worker rules."""
    opening = task_opening_line(task.prompt)
    lines: list[str] = [opening, "", "## 边界"] if opening else ["## 边界"]

    write_map = execution_write_dirs or {}
    read_map = execution_read_dirs or {}

    if write_map:
        for repo_name, repo_path in write_map.items():
            lines.append(f"- 可写 `{repo_name}`: `{repo_path}`")
    else:
        lines.append(f"- 主工作目录 `{route.primary_repo}`")

    for repo_name, repo_path in read_map.items():
        lines.append(f"- 只读 `{repo_name}`: `{repo_path}`")

    for pat in task.owned_paths:
        lines.append(f"- 白名单 `{pat}`")

    if task.read_only:
        lines.append("- 本任务只读")

    if task.context_files:
        lines.append("")
        lines.append("## 参考")
        for cf in task.context_files:
            kind = classify_context_file(cf)
            lines.append(f"- [{kind}] `{cf}`")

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
