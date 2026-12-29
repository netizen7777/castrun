# 重型工程调度与客户端增强（`engineering-run`）

当任务需要拆解并改写业务代码时读取本指南。本规范适用于所有支持 `castrun` 的客户端主脑，零侵入上游需求口径、实施计划与 QA 报告产物，仅通过 `context_files` 消费其产物。

## 1. 任务拆分与上下文切片

1. **单任务粒度**：单个任务 `owned_paths` 控制在 **≤ 6 项**、单一技术栈 / 单一职责；禁止将多个独立 Task 或「装依赖 + 跨端重构」塞进同一任务，优先用 `depends_on` 串联或 `worktree` 并行。
2. **上下文切片与落盘位置**：上游 `spec` + `plan` 合计超过 **25 KB** 时，必须按任务切出 **≤ 5 KB** 的 `task-<id>-brief.md`（只含目标文件、接口契约、精确改动点、验收命令），在 `context_files` 中仅传对应 Brief。
   - **安全落盘约束**：手工编写的 `plan.json` 与切分出的 `task-<id>-brief.md` 必须放到 `~/.castrun/plans/<origin>/<slug>/`（或业务仓库目录内）；**严禁**放进 `~/.gemini/`、`~/.claude/`、`~/.cursor/`、`~/.codex/`、`~/.codebuddy/` 等受保护客户端目录（包括其 `brain/`、`scratch/` 等子目录），否则会在 `preview` / `run` 阶段被安全路径护栏拦截。
3. **边界声明与局部定向 `verify_cmd`**：显式区分 `write_repos`（可写）与 `read_repos`（只读挂载并在事后审计），尽量声明 `owned_paths` 与 `verify_cmd`：
   - 局部白名单子任务只跑与改动直接相关的定向单测 / 文件级 lint，**避免**全仓 `pnpm lint`、`eslint .` 或无参数全仓 `pytest` 撞上白名单外旧债（全仓回归收口到末尾汇总任务）。
   - Python 项目存在 `.venv` 时优先用 `.venv/bin/python -m pytest <具体测试文件>`，避免裸调系统 `pytest`/`python3` 缺依赖或漏 `sys.path`；`cd <subpath>` 后切勿在后续路径中重复拼接 `<subpath>/`。
4. **隔离与分档（严禁抄旧计划硬编码 `model`）**：
   - 单写默认 `isolation: "direct"`；≥ 2 个并行任务写同一仓库自动升级 `worktree`。
   - 按复杂度指定 `profile`：`fast`（常规施工，默认）、`balanced`（中等复杂度）、`strong`（高难攻关/疑难排查），或使用 `role` 预设。
   - **禁止硬编码 `model`（常规情况也省略 `worker`）**：让调度器依据 `~/.castrun/config.json` 中各档位模型池与实时配额动态路由。参考仓库旧 `*-plan.json` 时**严禁照抄其中的 `model` / `worker` 字段**；仅在用户明确要求临时指定某模型或跨赛道破例时，才显式填写 `model` / `worker`。
   - 最小 `plan.json` 任务骨架（按需补充 `depends_on`、`read_repos`、`role`、`timeout_seconds`）：
     ```json
     {
       "run_name": "feature-short-slug",
       "tasks": [
         {
           "id": "t1-module-a",
           "workspace": "/abs/path/or/alias",
           "write_repos": ["/abs/path/to/repo"],
           "profile": "balanced",
           "isolation": "direct",
           "owned_paths": ["src/module_a"],
           "context_files": ["~/.castrun/plans/<origin>/<slug>/task-t1-brief.md"],
           "depends_on": [],
           "verify_cmd": "pytest tests/test_module_a.py",
           "verify_strict": true,
           "prompt": "按附带 brief 实现模块 A，仅改 owned_paths 内文件并跑通验收命令。"
         }
       ]
     }
     ```

### 计划内按需挂载 QA（可选）

- **默认后置补测**：普通开发计划不自动插入 `role: "qa"` 节点，避免拉长常规实现链路。
- **显式触发为主**：当用户明确要求同步验收，或使用 `castrun plan --with-qa`（可配 `--qa-entry`、`--qa-url`、`--qa-level`、`--qa-start-cmd`、`--qa-ready-url`、`--qa-ready-timeout`）时，在开发链路末尾挂载 QA 节点；遇到明显前端/页面改动且为 `direct` 串行链时，主脑可在 `preview` 前顺口问一次是否顺带挂载末尾 QA。
- **最小补问**：启用时直接复用已有需求上下文，仅补问缺失的入口/URL、验收层级（`L0` / `L0+L1`）与可选 `dev_server` 启服命令。
- **两条硬红线**：
  1. 计划内 QA 层级硬上限为 **`L1`（严禁写库）**，涉及写库/造数的 `L2` 验收必须独立后置执行；
  2. **禁用于含 `worktree` 的计划**（验收进程看不到未合并分支改动），须在 `merge` 后另起独立补测计划。

## 2. 标准执行闭环

1. **对齐工作区、工具链与额度**：
   ```bash
   castrun workspaces
   castrun probe <workspace>
   castrun quota show --refresh
   ```
   调用 `castrun probe <workspace>` 获取真实 Python 解释器、Node `package.json` scripts 与工具链事实，**禁止凭记忆猜 `.venv/bin/python` 或脚本名**。
2. **编写 `plan.json` 并预演（硬门禁）**：
   ```bash
   castrun preview <plan.json> --refresh-quota [--probe]
   ```
   完整展示分配表（任务 ID、工作区与可写仓库、赛道、隔离模式、Worker/模型、额度状态、验收命令）。`preview`（可选 `--probe`）与 `run`/`resume-run` 会自动硬拦截受保护敏感路径（如 `~/.gemini/` 下的 `context_files`）、缺失命令、缺失路径可执行文件、不存在的 `cd` 目录与无效 `package.json` script（返回退出码 **`2`**）；仅在任务自身会创建环境/安装工具时才使用 `--ignore-preflight`。若提示粒度过大或上下文超限，先拆细再重跑 `preview`。**必须等用户明确回复「开跑」后再执行 `run`**。
3. **派发执行（强制 `--detach` 规则）**：
   - `preview` 提示上下文偏大或预计耗时 > 2 分钟时，**必须** `--detach` 后台执行，避免主会话前台阻塞导致缓存失效：
     ```bash
     castrun run <plan.json> --detach
     ```
   - 短任务（< 2 分钟且主会话上下文小）可直接前台运行。
4. **验收（`inspect` 4 项必查）**：
   ```bash
   castrun inspect <run_id>
   ```
   失败任务的 `inspect` 已内置 stderr 尾部、关键事件、模型尝试与用量诊断，一次即可定位：
   1. `status` 与 `verify_exit_code`（是否为 `0`）；
   2. `out_of_bounds_files`（是否越界修改 `owned_paths` 之外的文件）；
   3. `read_repo_violations`（只读参考库是否被误改）；
   4. 阅读 `diff_path` 指向的 `diff.patch` 做 Code Review。
5. **返工 / 恢复 / 升档 / 合并清理**：
   - **命令/环境缺失（`exit=126/127`）零成本恢复**：验收命令拼错或解释器路径缺失时，不必重跑 Worker，直接复验并写回 `plan.json` 后恢复下游：
     ```bash
     castrun verify <run_id> <task_id> --cmd "<修正后的验收命令>" --update-plan
     castrun resume-run <run_id>
     ```
   - **返工**：`castrun resume <run_id> <task_id> --prompt "具体修改意见..."`（前 3 轮原地续聊）。
   - **干净重跑（`--fresh`）**：当旧会话陷入错误推理、上下文被污染或同会话连续返工无进展时，加 `--fresh` 丢弃旧会话 ID，并自动携带上一轮改动文件、Diff 路径与原始任务要求开启干净新会话：`castrun resume <run_id> <task_id> --prompt "具体修改意见..." --fresh`。
   - **升档**：多次失败或疑难问题用 `castrun resume <run_id> <task_id> --prompt "..." --escalate` 切入 `hard` 强力池。
   - **收尾**：`worktree` 任务经用户确认后执行 `castrun merge <run_id>`，全量验证后再 `castrun cleanup <run_id>`。
   - **复盘**：`castrun audit [conversation_id]` 查看 token 与缓存命中率；`castrun audit --runs [--days N] [--limit N] [--workspace <name>] [--json]` 聚合跨历史 Run 的失败/越界模式与分层防线建议。
   - **归档维护（可选）**：当 `list_runs` 的 `archive_hint` 提示有待归档积压或阶段性里程碑交付完成后，可运行 `castrun archive scan` 评估并按需执行 `castrun archive run` 或通过 Monitor 顶栏归档抽屉释放磁盘空间。

## 3. 防递归与跨主脑隔离

- **防递归硬熔断**：调度器启动的 Worker / Cast 子进程自动注入 `CASTRUN_SUBAGENT=1`（或 `CASTRUN_WORKER=1`），禁止子进程再调用 `run`、`cast`、`scout`、`plan`、`resume`、`resume-run`，触发即拦截并返回退出码 **`5`**。
- **Origin 隔离**：`runs/` 与 `plans/` 按 `--origin <client>`（或 `CASTRUN_ORIGIN`）分桶存放。不同客户端主脑对同一业务仓库并发写时，务必显式使用 `"isolation": "worktree"`。

## 4. 按 `origin` 分层的客户端专属增强

| 客户端 `origin` | 专属增强能力 | 使用说明 |
| :--- | :--- | :--- |
| **`antigravity`（Antigravity IDE）** | 编辑器区 CastRun + `auto_conversation` | `--detach` 完成后发送桌面通知并按 `notifications.auto_conversation` 自动新建干净验收会话填入 `handoff_prompt`；启动任务（`castrun run` / `resume-run`）时自动打开**编辑器区 CastRun 标签页**，**默认不要调用 `open_monitor` MCP 工具**（避免弹出 Agent 对话框右侧栏插件页），仅在用户明确要求打开右侧栏插件页时才调用 |
| **`antigravity`（Antigravity Desktop）** | `auto_conversation` + `open_monitor` | 无编辑器区标签页；`--detach` 完成后发送桌面通知并按 `notifications.auto_conversation` 自动新建干净验收会话填入 `handoff_prompt`；若插件提供 `open_monitor` MCP 工具，可在派发后调用 `open_monitor(run_id="<run_id>")` 打开右侧栏实时面板 |
| **`cursor`** | IDE Monitor 扩展 + `auto_conversation` | 可通过命令面板 **CastRun: Open Monitor** 查看实时时间轴与 Diff；`--detach` 完成后支持新建验收会话与桌面通知 |
| **`claude` / `codex` / `codebuddy` / `gemini-cli`** | 标准 CLI + 桌面通知 | 使用 `watch <run_id>` / `status <run_id>` / `inspect <run_id>` / `handoff <run_id>` 跟进与交接；`--detach` 完成后触发 macOS 桌面通知；需要显式切分目录时传入 `--origin <client>` |
