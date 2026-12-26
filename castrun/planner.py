"""Two-stage demand planning, workspace key derivation, and serial execution validation."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG, get_plans_dir, load_config
from .context_adapters import analyze_plan_risks, split_plan_risks
from .engine import validate_dev_server_url
from .i18n import get_runtime_lang, t
from .models import PlanSpec, TaskSpec, WorkspaceInfo
from .origin import resolve_origin
from .toolchain_probe import format_toolchain_facts_markdown, probe_repo_toolchains
from .workspace import resolve_target, select_task_repos

_WS_SUFFIX = ".code-workspace"


def workspace_dir_key(
    raw_path: str | Path,
    *,
    home_dir: str | Path | None = None,
) -> str:
    """Derive a stable directory key from a workspace or repository path.

    Rules:
    - Expand home prefix and normalize to an absolute path.
    - Strip user home prefix when inside home (otherwise strip leading '/').
    - Strip trailing '.code-workspace' suffix if present.
    - Lowercase each path segment, preserve '-', and join segments with '_'.
    Example: '/Users/demo/Projects/sample-portal' -> 'projects_sample-portal'.
    """
    raw_str = str(raw_path).strip()
    if not raw_str:
        return "workspace"

    home_path = (
        Path(home_dir).expanduser().resolve()
        if home_dir is not None
        else Path.home().resolve()
    )

    if raw_str == "~":
        target = home_path
    elif raw_str.startswith("~/"):
        target = (home_path / raw_str[2:]).resolve()
    else:
        target = Path(raw_str).expanduser().resolve()

    target_str = str(target)
    if target_str.lower().endswith(_WS_SUFFIX):
        target = Path(target_str[: -len(_WS_SUFFIX)])

    try:
        rel_parts = target.relative_to(home_path).parts
    except ValueError:
        rel_parts = tuple(
            part for part in target.parts if part and part != target.anchor and part != os.sep
        )

    cleaned: list[str] = []
    for seg in rel_parts:
        s = seg.strip().lower()
        s = re.sub(r"[^a-z0-9\u4e00-\u9fff_-]+", "-", s).strip("-_")
        if s:
            cleaned.append(s)

    return "_".join(cleaned) if cleaned else "workspace"


def slugify_name(text: str, max_len: int = 36, fallback: str = "plan") -> str:
    """Convert a requirement or title into a filesystem-safe slug."""
    first_line = ""
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if stripped:
            first_line = stripped
            break
    if not first_line:
        return fallback

    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", first_line.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if max_len > 0 and len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or fallback


def default_plan_out_dir(
    workspace: str,
    ws_info: WorkspaceInfo,
    name_or_requirement: str,
    *,
    home_override: Path | str | None = None,
    today: str | None = None,
    home_dir: str | Path | None = None,
    origin: str | None = None,
) -> Path:
    """Compute default out_dir: ~/.castrun/plans/<origin>/<ws_key>/<YYYYMMDD>-<slug>/."""
    target_path = ws_info.workspace_file or (
        ws_info.repos[0].path if ws_info.repos else workspace
    )
    ws_key = workspace_dir_key(target_path, home_dir=home_dir)
    date_str = today or datetime.now().strftime("%Y%m%d")
    slug = slugify_name(name_or_requirement)
    return get_plans_dir(home_override, origin=resolve_origin(origin)) / ws_key / f"{date_str}-{slug}"


def build_planner_prompt(
    requirement: str,
    workspace: str,
    ws_info: WorkspaceInfo,
    out_dir: Path | str,
    *,
    roles: dict[str, dict[str, Any]] | None = None,
    exec_worker: str | None = None,
    exec_profile: str | None = None,
    max_tasks: int | None = None,
    extra_context_files: list[str] | None = None,
    with_qa: bool = False,
    qa_url: str | None = None,
    qa_entry: str = "url",
    qa_level: str = "L0+L1",
    qa_start_cmd: str | None = None,
    qa_ready_url: str | None = None,
    qa_ready_timeout: int | None = None,
    qa_config: dict[str, Any] | None = None,
) -> str:
    """Build the Stage-1 Technical Architect prompt for analyzing and slicing a requirement."""
    out_path = Path(out_dir).expanduser().resolve()
    roles_map = roles if roles is not None else DEFAULT_CONFIG.get("roles", {})

    repo_lines = [
        f"- `{r.name}`: `{r.path}`（{'Git 仓库' if r.is_git else '目录'}，只读）"
        for r in ws_info.repos
    ]
    if not repo_lines:
        repo_lines = [f"- `{workspace}`（只读）"]

    probed_repos: list[dict[str, Any]] = []
    for repo in ws_info.repos:
        try:
            repo_path = Path(repo.path)
            if not repo_path.is_dir():
                continue
            probed = probe_repo_toolchains(repo_path)
            if repo.name:
                probed["repo_name"] = repo.name
            if probed.get("packages"):
                probed_repos.append(probed)
        except Exception:
            continue

    toolchain_md = format_toolchain_facts_markdown(probed_repos)
    toolchain_section = ""
    if toolchain_md:
        toolchain_section = (
            "\n## 已探测到的真实工具链事实（编写 verify_cmd 必须以此为准）\n"
            + toolchain_md
            + "\n"
        )

    role_lines: list[str] = []
    for role_id, cfg in roles_map.items():
        if role_id == "planner":
            continue
        label = cfg.get("label", role_id)
        desc = cfg.get("description", "")
        flags: list[str] = []
        if cfg.get("track"):
            flags.append(f"track={cfg['track']}")
        if cfg.get("profile"):
            flags.append(f"profile={cfg['profile']}")
        if cfg.get("read_only"):
            flags.append("read_only=true")
        if cfg.get("resource_locks"):
            flags.append(f"resource_locks={cfg['resource_locks']}")
        meta = f"（{', '.join(flags)}）" if flags else ""
        role_lines.append(f"- `{role_id}`（{label}）{meta}: {desc}")

    exec_override_lines: list[str] = []
    if exec_worker:
        exec_override_lines.append(
            f"- 用户指定阶段 2 执行 worker：`\"{exec_worker}\"`，请为所有需要写代码的子任务显式写入 `\"worker\": \"{exec_worker}\"`。"
        )
    if exec_profile:
        exec_override_lines.append(
            f"- 用户指定阶段 2 执行 profile：`\"{exec_profile}\"`，请为常规子任务显式写入 `\"profile\": \"{exec_profile}\"`（高难 `chief` 仍可保持 `strong`）。"
        )
    if max_tasks is not None and max_tasks > 0:
        exec_override_lines.append(
            f"- 子任务总数不超过 {max_tasks} 个，保证粒度聚焦且每个任务边界清晰。"
        )

    ctx_section = ""
    if extra_context_files:
        ctx_items = "\n".join(f"- `{p}`" for p in extra_context_files)
        ctx_section = f"\n## 额外参考文档\n{ctx_items}\n"

    override_section = ""
    if exec_override_lines:
        override_section = "\n## 阶段 2 显式覆盖要求\n" + "\n".join(exec_override_lines) + "\n"

    merged_qa_cfg: dict[str, Any] = dict(DEFAULT_CONFIG.get("qa") or {})
    if isinstance(qa_config, dict):
        merged_qa_cfg.update(qa_config)

    qa_section = ""
    if with_qa:
        artifacts_dir = str(merged_qa_cfg.get("artifacts_dir") or ".qa-artifacts").strip().rstrip("/") or ".qa-artifacts"
        qa_tool = str(merged_qa_cfg.get("tool") or "auto").strip() or "auto"
        qa_skill = merged_qa_cfg.get("skill")
        qa_enable_mcp = bool(merged_qa_cfg.get("enable_mcp", False))
        default_ready_timeout = int(merged_qa_cfg.get("ready_timeout_seconds") or 45)
        effective_ready_timeout = qa_ready_timeout if qa_ready_timeout is not None else default_ready_timeout
        effective_qa_url = (qa_url or "").strip()
        effective_ready_url = (qa_ready_url or qa_url or "").strip()
        effective_start_cmd = (qa_start_cmd or "").strip()
        qa_slug = slugify_name(requirement, max_len=24)

        qa_lines = [
            "## 末尾浏览器 QA 验收任务要求（已开启 `--with-qa`）",
            "- 请在串行链**最末尾**追加 **1 个** `role: \"qa\"` 浏览器验收节点（如 `id: \"qa-verify\"`），`depends_on` 指向最后一个开发任务。",
            "- 该 QA 节点必须显式包含以下字段：",
            "  - `\"role\": \"qa\"`",
            "  - `\"isolation\": \"direct\"`",
            "  - `\"read_only\": false`",
            f"  - `\"owned_paths\": [\"{artifacts_dir}/\"]`",
            "  - `\"resource_locks\": [\"browser\"]`",
            f"  - `\"enable_mcp\": {json.dumps(qa_enable_mcp)}`",
            f"  - `\"verify_cmd\": \"test -f {artifacts_dir}/<YYYYMMDD>-{qa_slug}/report.md\"`（请将 `<YYYYMMDD>-{qa_slug}` 替换为确定目录名，并在 QA 简报中写明一致路径）",
            "  - `\"verify_strict\": true`",
            f"- 验收入口：`qa_entry={qa_entry}`"
            + (f"，目标地址：`{effective_qa_url}`" if effective_qa_url else "（复用当前已登录浏览器会话）")
            + f"；验收级别：`{qa_level}`；浏览器工具偏好：`{qa_tool}`"
            + (f"；优先遵循 Skill：`{qa_skill}`" if qa_skill else "")
            + "。",
        ]
        if effective_start_cmd:
            dev_server_json = json.dumps(
                {
                    "start_cmd": effective_start_cmd,
                    "ready_url": effective_ready_url,
                    "ready_timeout_seconds": effective_ready_timeout,
                },
                ensure_ascii=False,
            )
            qa_lines.append(
                f"- 引擎托管启服：请在 QA 节点写入 `\"dev_server\": {dev_server_json}`，由引擎在执行 QA 前自动拉起并探活，QA 任务本身不要重复启动服务。"
            )
        qa_lines.extend(
            [
                "- QA 任务红线（必须写入 QA 子任务简报与 prompt）：",
                f"  1. **只验收不改业务代码**：仅允许在 `{artifacts_dir}/` 下落盘 `report.md` 与截屏证据，严禁修改任何业务源码。",
                f"  2. **严格遵守验收级别 `{qa_level}`（`L0`/`L0+L1`）**：禁止执行 L2 写库或破坏性数据变更操作。",
                "  3. **遇登录门禁快速退出**：若遇到登录页拦截、验证码或环境不可达，立即记录阻塞原因并写入 `report.md` 后退出，不要无限等待。",
                "  4. **无人值守执行**：不要重复向用户提问。",
            ]
        )
        qa_section = "\n" + "\n".join(qa_lines) + "\n"
        qa_constraint_line = (
            "5. **末尾 QA 节点规范**：严格按上方「末尾浏览器 QA 验收任务要求」在串行链最末尾生成 1 个 `role: \"qa\"` 节点，不可省略 `isolation: \"direct\"`、`read_only: false`、`resource_locks: [\"browser\"]` 与 `report.md` 校验命令。\n"
        )
    else:
        qa_constraint_line = (
            "5. **默认禁止自动生成 QA 任务**：当前未开启 `--with-qa`，**禁止自动生成 `role: \"qa\"` 浏览器测试任务**，留待主脑复核开发改动后按需补测。\n"
        )

    schema_example = json.dumps(
        {
            "run_name": f"exec-{slugify_name(requirement, max_len=24)}",
            "notes": "阶段 2 严格串行 direct 执行计划",
            "tasks": [
                {
                    "id": "t1-foundation",
                    "role": "builder",
                    "workspace": workspace,
                    "write_repos": [ws_info.repos[0].name] if ws_info.repos else [],
                    "isolation": "direct",
                    "depends_on": [],
                    "owned_paths": ["path/to/file_a.py"],
                    "context_files": [str(out_path / "task-01-t1-foundation.md")],
                    "verify_cmd": "局部验证命令",
                    "verify_strict": True,
                    "prompt": "按 task-01-t1-foundation.md 实现基础模块并跑通局部验证。",
                },
                {
                    "id": "t2-integration",
                    "role": "builder",
                    "workspace": workspace,
                    "write_repos": [ws_info.repos[0].name] if ws_info.repos else [],
                    "isolation": "direct",
                    "depends_on": ["t1-foundation"],
                    "owned_paths": ["path/to/file_b.py"],
                    "context_files": [str(out_path / "task-02-t2-integration.md")],
                    "verify_cmd": "局部验证命令",
                    "verify_strict": True,
                    "prompt": "按 task-02-t2-integration.md 接入上一步接口并完成单测。",
                },
            ],
        },
        ensure_ascii=False,
        indent=2,
    )

    prompt = (
        f"你是技术架构师（planner），负责只读调研目标业务仓库并将需求拆解为阶段 2 严格串行可执行计划。\n\n"
        f"## 原始需求\n{requirement.strip()}\n\n"
        f"## 目标业务仓库（严格只读，禁止修改任何文件）\n"
        + "\n".join(repo_lines)
        + "\n"
        + toolchain_section
        + ctx_section
        + f"\n## 唯一可写产物目录\n`{out_path}`\n\n"
        f"请在 `{out_path}` 中产出以下文件（不得在业务仓库中创建或修改任何文件）：\n"
        f"1. `{out_path}/overview.md`：代码调研结论、模块边界、核心数据/接口口径、风险点与串行执行顺序说明。\n"
        f"2. `{out_path}/task-01-<id>.md` ... `{out_path}/task-NN-<id>.md`：每个子任务一份独立简报，**每份严格 ≤ 5 KB**，"
        f"自包含精确文件路径、改动点、接口/类型定义与局部验证命令。\n"
        f"3. `{out_path}/plan-exec.json`：阶段 2 执行计划 JSON（必须符合下方硬约束）。\n\n"
        f"## 阶段 2 子任务角色选择指南（为每个子任务标注合适的 `role`）\n"
        + "\n".join(role_lines)
        + "\n"
        + override_section
        + qa_section
        + "\n## `plan-exec.json` 硬约束（必须全部满足）\n"
        "1. **严格串行 + 零 worktree**：\n"
        "   - 所有任务按依赖拓扑排成严格串行链：`tasks[0].depends_on = []`，`tasks[i].depends_on = [tasks[i-1].id]`（`i >= 1`），严禁同仓并发写。\n"
        "   - 每个任务必须显式写入 `\"isolation\": \"direct\"`，**禁止**使用 `\"worktree\"`。\n"
        "2. **拓扑分层防文件重叠**：\n"
        "   - 单任务 `owned_paths` ≤ 6 项且保持单一技术栈（Python 与 TS/CSS 不混在同一任务）。\n"
        "   - 同一业务文件尽量只归属 1 个任务的 `owned_paths`，避免跨任务重复 `owned_paths`；共享入口/路由/注册文件收口到前置基础任务或末尾装配任务。\n"
        "3. **上下文切片与角色**：\n"
        f"   - 每个子任务的 `workspace` 填写 `\"{workspace}\"`。\n"
        f"   - 每个子任务的 `context_files` 指向对应的 `{out_path}/task-NN-<id>.md` 绝对路径（禁止塞入整本大文档）。\n"
        + (
            "   - 按任务难度与类型标注合法 `role`（`builder`/`chief`/`qa`/`scout`/`reviewer`），不要给执行任务标 `planner`。\n"
            if with_qa
            else "   - 按任务难度与类型标注合法 `role`（`builder`/`chief`/`scout`/`reviewer`），不要给执行任务标 `planner`（未开启 `--with-qa` 时禁止使用 `qa`）。\n"
        )
        + "4. **局部验证命令**：为每个可写任务提供真实可执行的定向 `verify_cmd` 与 `\"verify_strict\": true`：\n"
        + "   - 中间子任务仅校验本任务 `owned_paths` 对应的定向单测 / 定向文件 lint，**避免**在局部白名单任务中跑全仓 `pnpm lint`、`eslint .` 或无参数全仓 `pytest`（易踩白名单外旧债或跨任务断言）；全仓回归收口到末尾汇总任务。\n"
        + "   - Python 项目若存在 `.venv`/`venv`，必须显式调用 `.venv/bin/python -m pytest <具体测试文件>`（勿裸调系统 `pytest` / `python3`，且 `tests/` 无 `__init__.py` 时勿写 `python -m unittest tests.xxx`）。\n"
        + "   - 使用 `cd <subpath> && ...` 后，后续命令内路径以 `<subpath>` 为基准，禁止重复拼接 `<subpath>/...`。\n"
        + qa_constraint_line
        + "\n"
        f"## `plan-exec.json` 结构示例\n```json\n{schema_example}\n```\n\n"
        "完成后请在最终回复中简明汇报：产物文件清单、任务数量与串行顺序、主要风险提示。"
    )
    if get_runtime_lang() == "en":
        prompt += "\n\nPlease respond in English."
    return prompt


def build_planner_plan(
    workspace: str,
    requirement: str,
    *,
    config: dict[str, Any] | None = None,
    home_override: Path | str | None = None,
    out_dir: Path | str | None = None,
    name: str | None = None,
    profile: str | None = None,
    model: str | None = None,
    context_files: list[str] | None = None,
    exec_worker: str | None = None,
    exec_profile: str | None = None,
    max_tasks: int | None = None,
    timeout_seconds: int | None = None,
    today: str | None = None,
    home_dir: str | Path | None = None,
    origin: str | None = None,
    with_qa: bool = False,
    qa_url: str | None = None,
    qa_entry: str = "url",
    qa_level: str = "L0+L1",
    qa_start_cmd: str | None = None,
    qa_ready_url: str | None = None,
    qa_ready_timeout: int | None = None,
) -> tuple[PlanSpec, Path]:
    """Construct the Stage-1 planner PlanSpec and its target out_dir.

    - Default out_dir: ~/.castrun/plans/<origin>/<ws_key>/<YYYYMMDD>-<slug>/
    - Worker/track/profile are resolved from config['roles']['planner']
    - Business repos are mounted read-only; only out_dir is writable.
    """
    effective_origin = resolve_origin(origin)
    cfg = config if config is not None else load_config(home_override, origin=effective_origin)
    ws_info = resolve_target(workspace, cfg)

    if out_dir is not None:
        resolved_out_dir = Path(out_dir).expanduser().resolve()
    else:
        resolved_out_dir = default_plan_out_dir(
            workspace=workspace,
            ws_info=ws_info,
            name_or_requirement=name or requirement,
            home_override=home_override,
            today=today,
            home_dir=home_dir,
            origin=effective_origin,
        )

    # All business repos mounted read-only; disambiguate by path if repo names collide.
    repo_names = [r.name for r in ws_info.repos]
    has_dup_names = len(repo_names) != len(set(repo_names))
    read_repos = [r.path if has_dup_names else r.name for r in ws_info.repos]

    normalized_ctx: list[str] = []
    for cf in context_files or []:
        s = str(cf).strip()
        if not s:
            continue
        p = Path(s).expanduser()
        normalized_ctx.append(str(p.resolve()) if p.is_absolute() or s.startswith("~") else s)

    prompt = build_planner_prompt(
        requirement=requirement,
        workspace=workspace,
        ws_info=ws_info,
        out_dir=resolved_out_dir,
        roles=cfg.get("roles"),
        exec_worker=exec_worker,
        exec_profile=exec_profile,
        max_tasks=max_tasks,
        extra_context_files=normalized_ctx,
        with_qa=with_qa,
        qa_url=qa_url,
        qa_entry=qa_entry,
        qa_level=qa_level,
        qa_start_cmd=qa_start_cmd,
        qa_ready_url=qa_ready_url,
        qa_ready_timeout=qa_ready_timeout,
        qa_config=cfg.get("qa"),
    )

    planner_role = (cfg.get("roles") or {}).get("planner") or {}
    planner_worker = planner_role.get("worker") or None
    planner_track = planner_role.get("track") or cfg.get("default_track", "planner")
    planner_profile = profile or planner_role.get("profile") or "balanced"

    task = TaskSpec(
        id="plan-analyze",
        prompt=prompt,
        workspace=workspace,
        write_repos=[str(resolved_out_dir)],
        read_repos=read_repos,
        worker=planner_worker,
        model=model,
        profile=planner_profile,
        track=planner_track,
        role="planner",
        isolation="direct",
        owned_paths=["overview.md", "plan-exec.json", "task-*.md"],
        context_files=normalized_ctx,
        depends_on=[],
        read_only=False,
        timeout_seconds=timeout_seconds,
    )
    run_slug = slugify_name(name or requirement, max_len=24)
    plan = PlanSpec(
        run_name=f"plan-{run_slug}",
        tasks=[task],
        notes=f"Stage-1 planner run outputting to {resolved_out_dir}",
    )
    return plan, resolved_out_dir


def _norm_owned_path(raw: str) -> tuple[str, bool]:
    """Normalize an owned_paths entry to (path_str, is_dir_prefix)."""
    s = raw.replace("\\", "/").strip().lstrip("./")
    if s.endswith("/**"):
        return s[:-3].rstrip("/"), True
    if s.endswith("/"):
        return s.rstrip("/"), True
    return s, False


def _owned_paths_overlap(raw_a: str, raw_b: str) -> bool:
    """Return True if two owned_paths entries target the same path or overlap via prefix."""
    path_a, dir_a = _norm_owned_path(raw_a)
    path_b, dir_b = _norm_owned_path(raw_b)
    if not path_a or not path_b:
        return False
    if path_a == path_b:
        return True
    if dir_a and path_b.startswith(path_a + "/"):
        return True
    if dir_b and path_a.startswith(path_b + "/"):
        return True
    return False


def _resolve_task_write_repo_keys(
    task: TaskSpec,
    config: dict[str, Any],
) -> tuple[set[str], str | None]:
    """Resolve writable repo keys and return an optional error reason on fallback."""
    unresolved_reason: str | None = None
    try:
        ws_info = resolve_target(task.workspace, config)
        write_repos, _ = select_task_repos(ws_info, task.write_repos, task.read_repos)
        if write_repos:
            return {r.path for r in write_repos}, None
    except Exception as exc:
        unresolved_reason = str(exc) or type(exc).__name__

    ws_key = str(task.workspace).strip()
    if task.write_repos:
        keys: set[str] = set()
        for wr in task.write_repos:
            s = str(wr).strip()
            if not s:
                continue
            p = Path(s).expanduser()
            if p.is_absolute() or s.startswith("~"):
                keys.add(str(p.resolve()))
            else:
                keys.add(f"{ws_key}::{s}")
        if keys:
            return keys, unresolved_reason
    return {f"{ws_key}::*"}, unresolved_reason


def _task_write_repo_keys(task: TaskSpec, config: dict[str, Any]) -> set[str]:
    """Best-effort set of writable repo identifiers for concurrency and overlap checks."""
    keys, _ = _resolve_task_write_repo_keys(task, config)
    return keys


def _task_context_base_dirs(
    task: TaskSpec,
    repo_keys: set[str],
    config: dict[str, Any],
) -> list[Path]:
    """Collect deduplicated candidate root directories for resolving relative context_files."""
    bases: list[Path] = []
    seen: set[str] = set()

    def _add_dir(candidate: Path) -> None:
        try:
            resolved = candidate.expanduser().resolve()
            if resolved.is_dir():
                key = str(resolved)
                if key not in seen:
                    seen.add(key)
                    bases.append(resolved)
        except OSError:
            return

    for rk in sorted(repo_keys):
        if "::" in rk:
            continue
        _add_dir(Path(rk))

    ws_raw = str(task.workspace).strip()
    if ws_raw:
        ws_path = Path(ws_raw).expanduser()
        try:
            if ws_path.is_dir():
                _add_dir(ws_path)
            elif ws_path.is_file():
                _add_dir(ws_path.parent)
        except OSError:
            pass

    workspaces = config.get("workspaces") or {}
    if ws_raw in workspaces:
        entry = workspaces[ws_raw]
        entry_path_str = entry if isinstance(entry, str) else str(entry.get("path") or "")
        if entry_path_str:
            ep = Path(entry_path_str).expanduser()
            try:
                if ep.is_dir():
                    _add_dir(ep)
                elif ep.is_file():
                    _add_dir(ep.parent)
            except OSError:
                pass

    return bases


def _context_file_exists(raw_path: str, base_dirs: list[Path]) -> bool:
    """Return True if a context_file path exists and is a regular file."""
    cf = str(raw_path).strip()
    if not cf:
        return False
    p = Path(cf).expanduser()
    if p.is_absolute() or cf.startswith("~"):
        try:
            return p.is_file()
        except OSError:
            return False
    for base in base_dirs:
        try:
            if (base / p).is_file():
                return True
        except OSError:
            continue
    return False


def _compute_ancestors_checked(
    tasks: list[TaskSpec],
) -> tuple[dict[str, set[str]], list[dict[str, str]]]:
    """Compute dependency ancestors while collecting unknown/cyclic errors."""
    errors: list[dict[str, str]] = []
    by_id = {t.id: t for t in tasks}

    for task in tasks:
        for dep in task.depends_on:
            if dep not in by_id:
                errors.append(
                    {
                        "code": "unknown_dependency",
                        "task_id": task.id,
                        "message": t("planner.validate.unknown_dependency", dep=dep),
                    }
                )

    if errors:
        return {}, errors

    ancestors: dict[str, set[str]] = {}
    visiting: set[str] = set()
    cycle_reported: set[str] = set()

    def _dfs(tid: str) -> set[str]:
        if tid in ancestors:
            return ancestors[tid]
        if tid in visiting:
            if tid not in cycle_reported:
                cycle_reported.add(tid)
                errors.append(
                    {
                        "code": "dependency_cycle",
                        "task_id": tid,
                        "message": t("planner.validate.dependency_cycle", tid=tid),
                    }
                )
            return set()
        visiting.add(tid)
        acc: set[str] = set()
        for dep in by_id[tid].depends_on:
            acc.add(dep)
            acc.update(_dfs(dep))
        visiting.remove(tid)
        ancestors[tid] = acc
        return acc

    for task in tasks:
        _dfs(task.id)

    return ancestors, errors


def validate_serial_exec_plan(
    plan_source: PlanSpec | dict[str, Any] | str | Path,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a Stage-2 serial execution plan against strict direct-serial rules.

    Checks:
    - JSON / Schema validity (file or dict or PlanSpec)
    - At least 1 task, unique IDs, valid field types, valid acyclic depends_on
    - Forbidden 'worktree' isolation
    - Valid role names against config['roles']
    - Strict serialization (no concurrent writers to the same repo/workspace)
    - Overlapping owned_paths across tasks (warning)
    - Merged risk warnings from analyze_plan_risks()
    """
    cfg = config if config is not None else DEFAULT_CONFIG
    roles_cfg = cfg.get("roles") or {}
    valid_roles = set(roles_cfg.keys())

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    raw_data: Any
    if isinstance(plan_source, PlanSpec):
        raw_data = plan_source.to_dict()
    elif isinstance(plan_source, (str, Path)):
        path = Path(plan_source).expanduser()
        if not path.is_file():
            errors.append(
                {
                    "code": "invalid_json",
                    "task_id": "",
                    "message": t("planner.validate.file_not_found", path=path),
                }
            )
            return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}
        try:
            raw_data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(
                {
                    "code": "invalid_json",
                    "task_id": "",
                    "message": t("planner.validate.invalid_json", error=exc),
                }
            )
            return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}
    elif isinstance(plan_source, dict):
        raw_data = plan_source
    else:
        errors.append(
            {
                "code": "invalid_schema",
                "task_id": "",
                "message": t(
                    "planner.validate.unsupported_input_type",
                    type_name=type(plan_source).__name__,
                ),
            }
        )
        return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}

    if not isinstance(raw_data, dict):
        errors.append(
            {
                "code": "invalid_schema",
                "task_id": "",
                "message": t("planner.validate.top_level_not_object"),
            }
        )
        return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}

    raw_tasks = raw_data.get("tasks")
    if not isinstance(raw_tasks, list):
        errors.append(
            {
                "code": "invalid_schema",
                "task_id": "",
                "message": t("planner.validate.missing_tasks_list"),
            }
        )
        return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}

    if len(raw_tasks) == 0:
        errors.append(
            {
                "code": "empty_tasks",
                "task_id": "",
                "message": t("planner.validate.empty_tasks"),
            }
        )
        return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}

    list_fields = (
        "write_repos",
        "read_repos",
        "owned_paths",
        "context_files",
        "depends_on",
        "resource_locks",
    )
    opt_str_fields = ("worker", "model", "profile", "track", "role", "isolation", "verify_cmd")

    seen_ids: set[str] = set()
    schema_ok = True
    for idx, item in enumerate(raw_tasks):
        if not isinstance(item, dict):
            schema_ok = False
            errors.append(
                {
                    "code": "invalid_schema",
                    "task_id": f"#{idx}",
                    "message": t("planner.validate.task_not_object", idx=idx),
                }
            )
            continue

        tid = str(item.get("id") or "").strip()
        label_id = tid or f"#{idx}"
        for req_field in ("id", "prompt", "workspace"):
            val = item.get(req_field)
            if not isinstance(val, str) or not val.strip():
                schema_ok = False
                errors.append(
                    {
                        "code": "missing_required_field",
                        "task_id": label_id,
                        "message": t("planner.validate.missing_required_field", field=req_field),
                    }
                )

        if tid:
            if tid in seen_ids:
                schema_ok = False
                errors.append(
                    {
                        "code": "duplicate_task_id",
                        "task_id": tid,
                        "message": t("planner.validate.duplicate_task_id", tid=tid),
                    }
                )
            seen_ids.add(tid)

        for lf in list_fields:
            if lf in item and item[lf] is not None and not isinstance(item[lf], list):
                schema_ok = False
                errors.append(
                    {
                        "code": "invalid_field_type",
                        "task_id": label_id,
                        "message": t("planner.validate.field_must_be_list", field=lf),
                    }
                )

        for sf in opt_str_fields:
            if sf in item and item[sf] is not None and not isinstance(item[sf], str):
                schema_ok = False
                errors.append(
                    {
                        "code": "invalid_field_type",
                        "task_id": label_id,
                        "message": t("planner.validate.field_must_be_str_or_null", field=sf),
                    }
                )

        if "dev_server" in item and item["dev_server"] is not None:
            ds = item["dev_server"]
            if not isinstance(ds, dict):
                schema_ok = False
                errors.append(
                    {
                        "code": "invalid_dev_server",
                        "task_id": label_id,
                        "message": t("planner.validate.dev_server_not_dict"),
                    }
                )
            else:
                ds_start = ds.get("start_cmd")
                if not isinstance(ds_start, str) or not ds_start.strip():
                    schema_ok = False
                    errors.append(
                        {
                            "code": "invalid_dev_server",
                            "task_id": label_id,
                            "message": t("planner.validate.dev_server_start_cmd_required"),
                        }
                    )
                ds_ready = ds.get("ready_url")
                if not isinstance(ds_ready, str) or not ds_ready.strip():
                    schema_ok = False
                    errors.append(
                        {
                            "code": "invalid_dev_server",
                            "task_id": label_id,
                            "message": t("planner.validate.dev_server_ready_url_required"),
                        }
                    )
                else:
                    try:
                        validate_dev_server_url(ds_ready)
                    except ValueError as exc:
                        schema_ok = False
                        errors.append(
                            {
                                "code": "invalid_dev_server",
                                "task_id": label_id,
                                "message": t("planner.validate.dev_server_ready_url_invalid", error=exc),
                            }
                        )
                if "ready_timeout_seconds" in ds and ds["ready_timeout_seconds"] is not None:
                    raw_to = ds["ready_timeout_seconds"]
                    if isinstance(raw_to, bool) or not isinstance(raw_to, int) or raw_to <= 0:
                        schema_ok = False
                        errors.append(
                            {
                                "code": "invalid_dev_server",
                                "task_id": label_id,
                                "message": t("planner.validate.dev_server_ready_timeout_invalid"),
                            }
                        )
                if "env" in ds and ds["env"] is not None and not isinstance(ds["env"], dict):
                    schema_ok = False
                    errors.append(
                        {
                            "code": "invalid_dev_server",
                            "task_id": label_id,
                            "message": t("planner.validate.dev_server_env_not_dict"),
                        }
                    )

    if not schema_ok:
        return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}

    try:
        plan = PlanSpec.from_dict(raw_data)
    except Exception as exc:
        errors.append(
            {
                "code": "invalid_schema",
                "task_id": "",
                "message": t("planner.validate.planspec_deserialize_failed", error=exc),
            }
        )
        return {"ok": False, "plan": None, "errors": errors, "warnings": warnings}

    # Role validation, isolation validation, and effective read_only computation
    effective_read_only: dict[str, bool] = {}
    for task in plan.tasks:
        role_cfg: dict[str, Any] = {}
        if task.role is not None:
            if task.role not in valid_roles:
                errors.append(
                    {
                        "code": "invalid_role",
                        "task_id": task.id,
                        "message": t(
                            "planner.validate.invalid_role",
                            role=task.role,
                            roles=", ".join(sorted(valid_roles)),
                        ),
                    }
                )
            else:
                role_cfg = roles_cfg.get(task.role) or {}

        is_ro = bool(task.read_only or role_cfg.get("read_only", False))
        effective_read_only[task.id] = is_ro

        if task.isolation == "worktree":
            errors.append(
                {
                    "code": "worktree_forbidden",
                    "task_id": task.id,
                    "message": t("planner.validate.worktree_forbidden"),
                }
            )
        elif task.role == "qa" and task.isolation != "direct":
            errors.append(
                {
                    "code": "qa_invalid_isolation",
                    "task_id": task.id,
                    "message": t(
                        "planner.validate.qa_invalid_isolation",
                        isolation=repr(task.isolation),
                    ),
                }
            )
        elif task.isolation is not None and task.isolation != "direct":
            errors.append(
                {
                    "code": "invalid_isolation",
                    "task_id": task.id,
                    "message": t("planner.validate.invalid_isolation", isolation=task.isolation),
                }
            )
        elif task.isolation is None:
            warnings.append(
                {
                    "code": "missing_direct_isolation",
                    "task_id": task.id,
                    "message": t("planner.validate.missing_direct_isolation"),
                }
            )

        if task.role == "qa":
            if effective_read_only[task.id]:
                errors.append(
                    {
                        "code": "qa_must_be_writable",
                        "task_id": task.id,
                        "message": t("planner.validate.qa_must_be_writable"),
                    }
                )
            if "browser" not in task.resource_locks:
                errors.append(
                    {
                        "code": "qa_missing_browser_lock",
                        "task_id": task.id,
                        "message": t("planner.validate.qa_missing_browser_lock"),
                    }
                )

    # DAG & strict same-repo serialization check
    ancestors, dag_errors = _compute_ancestors_checked(plan.tasks)
    errors.extend(dag_errors)

    task_repo_keys: dict[str, set[str]] = {}
    repo_to_writers: dict[str, list[str]] = {}
    for task in plan.tasks:
        keys, unresolved_reason = _resolve_task_write_repo_keys(task, cfg)
        task_repo_keys[task.id] = keys
        if unresolved_reason is not None:
            warnings.append(
                {
                    "code": "unresolved_workspace",
                    "task_id": task.id,
                    "message": t(
                        "planner.validate.unresolved_workspace",
                        workspace=task.workspace,
                        reason=unresolved_reason,
                    ),
                }
            )
        if not effective_read_only[task.id]:
            for rk in keys:
                repo_to_writers.setdefault(rk, []).append(task.id)

    # Check context_files existence (must exist and be a regular file)
    for task in plan.tasks:
        if not task.context_files:
            continue
        base_dirs = _task_context_base_dirs(task, task_repo_keys[task.id], cfg)
        for raw_cf in task.context_files:
            cf = str(raw_cf).strip()
            if not cf:
                continue
            if not _context_file_exists(cf, base_dirs):
                warnings.append(
                    {
                        "code": "missing_context_file",
                        "task_id": task.id,
                        "message": t("planner.validate.missing_context_file", path=cf),
                    }
                )

    if not dag_errors:
        reported_pairs: set[tuple[str, str]] = set()
        for repo_key, writer_ids in repo_to_writers.items():
            if len(writer_ids) < 2:
                continue
            for i, tid_a in enumerate(writer_ids):
                for tid_b in writer_ids[i + 1 :]:
                    pair = (min(tid_a, tid_b), max(tid_a, tid_b))
                    if pair in reported_pairs:
                        continue
                    if tid_a not in ancestors.get(tid_b, set()) and tid_b not in ancestors.get(tid_a, set()):
                        reported_pairs.add(pair)
                        errors.append(
                            {
                                "code": "concurrent_same_repo",
                                "task_id": tid_b,
                                "message": t(
                                    "planner.validate.concurrent_same_repo",
                                    task_a=tid_a,
                                    task_b=tid_b,
                                    repo=repo_key,
                                ),
                            }
                        )

    # Cross-task duplicate / overlapping owned_paths check
    writable_tasks = [t for t in plan.tasks if not effective_read_only[t.id] and t.owned_paths]
    reported_overlaps: set[tuple[str, str, str]] = set()
    for i, task_a in enumerate(writable_tasks):
        repos_a = task_repo_keys[task_a.id]
        for task_b in writable_tasks[i + 1 :]:
            repos_b = task_repo_keys[task_b.id]
            if not (repos_a & repos_b):
                continue
            for pat_a in task_a.owned_paths:
                for pat_b in task_b.owned_paths:
                    if _owned_paths_overlap(pat_a, pat_b):
                        sig = (task_a.id, task_b.id, f"{pat_a}<->{pat_b}")
                        if sig in reported_overlaps:
                            continue
                        reported_overlaps.add(sig)
                        warnings.append(
                            {
                                "code": "overlapping_owned_paths",
                                "task_id": task_b.id,
                                "message": t(
                                    "planner.validate.overlapping_owned_paths",
                                    path_b=pat_b,
                                    task_a=task_a.id,
                                    path_a=pat_a,
                                ),
                            }
                        )

    # Merge analyze_plan_risks() using effective read_only from role presets
    effective_tasks = [
        TaskSpec.from_dict({**t.to_dict(), "read_only": effective_read_only[t.id]})
        for t in plan.tasks
    ]
    effective_plan = PlanSpec(run_name=plan.run_name, tasks=effective_tasks, notes=plan.notes)
    risk_errors, risk_warnings = split_plan_risks(analyze_plan_risks(effective_plan, config=cfg))
    errors.extend(risk_errors)
    warnings.extend(risk_warnings)

    return {
        "ok": len(errors) == 0,
        "plan": plan,
        "errors": errors,
        "warnings": warnings,
    }
