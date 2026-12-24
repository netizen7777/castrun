---
name: castrun
description: >-
  CodeBuddy 跨客户端平权调度与多模型认知协作技能。覆盖重型工程拆解派发（run）、
  浏览器 QA 补测、工具发现（discover）与轻量只读多模型协作（cast：独立方案 / 顾问挑刺 / 审改动 / 随便问 / 摸底）。
---

# castrun — CodeBuddy 调度与协作工作流

通过 `castrun` CLI（与只读 MCP 工具）在 **CodeBuddy** 主会话中完成重型多任务拆解派发，或调用其他已安装 CLI / ACP 工具进行轻量只读认知协作。

## 核心约束

1. **主脑身份与 Origin 隔离**：
   - 命令建议显式带上 `--origin codebuddy`（或依赖环境自动识别），使 `runs/` 与 `plans/` 隔离在 `~/.castrun/runs/codebuddy/` 与 `plans/codebuddy/`。
2. **读写分离门禁**：
   - **轻量只读 `cast`**：用户点名或同意后直接执行；拿到结果后必须遵循输出末尾 `after` 核实纪律，**不要盲信外援结论**。
   - **任何写任务 `run`**：必须先 `preview <plan.json> --origin codebuddy --refresh-quota` 展示分配表，**等用户明确回复「开跑」后再 `run`**。
3. **赛道与 `self` 配置**：
   - 默认尊重项目赛道（由 `~/.castrun/config.json` 赛道与 `path_rules` 决定，如 `default` / `hard` 或自定义受控赛道）；如启用 `~/.castrun/configs/codebuddy.json` `self` 配置（`ignore_track_rules: true`、`allowed_workers: ["codebuddy"]`），工程任务默认在 `self` 赛道内按 `profile`（`fast` / `balanced` / `strong`）与 `resume --escalate` 调度；仅用户显式 `--to <worker>` 允许当次跨赛道破例。
4. **并发限流与跨主脑同仓保护**：
   - 同仓建议 `depends_on` 串行 + `isolation: "direct"`；跨仓并行控制在 2–3 个任务内防 429 限流。
   - 不同主脑（Antigravity / Cursor / CodeBuddy / Claude / Codex）的 `runs/` 互不可见；并发写同一业务仓库务必显式使用 `"isolation": "worktree"`。
5. **防递归硬熔断（`CASTRUN_SUBAGENT=1`）**：
   - 调度器启动的 Worker / Cast 子进程自动注入 `CASTRUN_SUBAGENT=1`（及 `CASTRUN_WORKER=1`），调用 `run`、`cast`、`scout`、`plan`、`resume`、`resume-run` 会直接熔断并返回 **exit code `5`**。禁止在子任务 Prompt 中要求二次调度。

## 轻量认知协作（`cast`）与工具探测

```bash
castrun discover [--all] [--json]
castrun cast show [--me codebuddy] [--cwd <dir>]
castrun cast <scene> <workspace_or_dir> [task_text_or_file] [--to <worker>] [--diff [BASE]] [--resume <run_id>] [--origin codebuddy]
castrun cast set <scene> [--prefer w1,w2] [--model w:m] [--effort lvl]
castrun cast reset [scene]
```

## 重型工程执行闭环（`plan` → `preview` → `run` → `inspect`）

1. **拆分与切片**：单任务 `owned_paths` ≤ 6 项、单一技术栈；上游 `spec` + `plan` > 25 KB 时切出 ≤ 5 KB 的 `task-<id>-brief.md` 传入 `context_files`；明确 `write_repos`、`read_repos` 与 `verify_cmd`。
2. **工作区与预演（硬门禁）**：
   ```bash
   castrun workspaces --origin codebuddy
   castrun preview /tmp/feature-xxx-plan.json --origin codebuddy --refresh-quota
   ```
   若提示粒度过大或上下文超限，先拆细再重跑 `preview`；等用户明确回复「开跑」进入下一步。
3. **后台派发与跟踪**：
   ```bash
   castrun run /tmp/feature-xxx-plan.json --detach --origin codebuddy
   castrun watch <run_id> --origin codebuddy
   castrun status <run_id> --origin codebuddy
   ```
   （已加载 `castrun` MCP 时也可用 `list_runs` / `get_run_status` / `inspect_run` 只读查询。）
4. **验收 4 项必查**：
   ```bash
   castrun inspect <run_id> --origin codebuddy
   ```
   核查 `status` 与 `verify_exit_code`、`out_of_bounds_files`、`read_repo_violations` 及 `diff_path` 指向的 `diff.patch`。
5. **返工 / 升档 / 清理**：
   ```bash
   castrun resume <run_id> <task_id> --prompt "具体 Review 修改意见..." --origin codebuddy
   castrun resume <run_id> <task_id> --prompt "排查报错..." --escalate --origin codebuddy
   castrun merge <run_id> --origin codebuddy
   castrun cleanup <run_id> --origin codebuddy
   ```
