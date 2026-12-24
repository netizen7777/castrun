# 浏览器 / E2E QA 验收与缺陷修复交接（`browser-qa-handoff`）

当用户要求对已完成的编码任务补做浏览器/E2E 验收、在 `direct` 串行链末尾按需挂载 QA 节点，或基于 QA 报告派发缺陷修复时读取本指南。本规范保持工具无关，不绑定特定浏览器 CLI 或私有技能。

## 1. 运行时配置（`~/.castrun/config.json`）

优先读取 `~/.castrun/config.json` 的 `qa` 段（零配置可直接按默认值工作）：

```json
{
  "qa": {
    "artifacts_dir": ".qa-artifacts",
    "default_level": "L0+L1",
    "max_inline_level": "L1",
    "tool": "auto",
    "skill": null,
    "enable_mcp": false,
    "ready_timeout_seconds": 45
  }
}
```

- `tool: "auto"`：自动适配本机已安装的浏览器/E2E 工具，支持 **Playwright**、**Chrome DevTools MCP**、**Cypress** 及其他已安装的 E2E CLI 工具。
- `skill`：默认为 `null`。**仅当本机显式配置了 `qa.skill`** 时，才读取并遵循该外部技能的前置采集协议与报告规范；未配置时直接按本文档的通用精简流程采集信息。
- `enable_mcp`：CLI 工具（如 Playwright CLI、Cypress 或其他 E2E CLI）保持 `false`；依赖 MCP 的工具（如 Chrome DevTools MCP）设为 `true`。
- `max_inline_level`：计划内挂载 QA 的硬上限（默认 `"L1"`，严禁写库）。
- `ready_timeout_seconds`：配置 `dev_server` 时的默认就绪探活超时秒数（默认 `45`）。

## 2. 双模式支持

1. **默认后置补测**：
   - 先确认目标 `run_id`（未提供时用 `castrun list` 查询）并运行 `castrun inspect <run_id>`；
   - 状态须为 `completed` 或 `completed_with_errors`；若原任务使用了 `worktree` 且尚未 `merge`，先提醒用户「验收节点看不到未合并分支改动」，待确认 `merge` 后再派发；
   - 新建独立补测 `plan.json`（仅含 QA 任务，**不要** `depends_on` 原编码 `run_id`）。
2. **`direct` 串行链计划内挂载（可选）**：
   - 仅在用户显式要求或使用 `castrun plan --with-qa` 时启用，且**禁用于含 `worktree` 的计划**；
   - 计划内硬上限为 **`L1`（严禁写库）**；需要 `L2` 写库验收时改走独立后置补测。

## 3. 前置信息采集与门禁（禁止提前开浏览器）

- 若本机配置了 `qa.skill`，按该外部技能的前置采集协议执行（逐题提问、不改写原技能文件、已答项不重复问）；
- 若未配置 `qa.skill`，复用已有需求上下文，仅向用户补问缺失项：入口/URL（或复用已登录会话）、验收目标与必测/不做清单、验收层级（默认 `L0+L1`，计划内不超过 `max_inline_level`）、可选 `dev_server` 启服命令。
- **采集期间严禁提前打开浏览器或修改业务代码**。
- 信息收齐后生成 `plan.json` 并运行 `castrun preview <plan.json> --refresh-quota` 展示分配表，**等用户明确回复「开跑」后再 `run`**。

## 4. 通用 `role: "qa"` 任务 JSON 形状

```json
{
  "id": "browser-qa",
  "role": "qa",
  "workspace": "<原 run 的工作区>",
  "write_repos": ["<原 run 的可写仓库>"],
  "isolation": "direct",
  "read_only": false,
  "owned_paths": [".qa-artifacts/"],
  "resource_locks": ["browser"],
  "enable_mcp": false,
  "dev_server": {
    "start_cmd": "npm run dev -- --port 5173",
    "ready_url": "http://127.0.0.1:5173",
    "ready_timeout_seconds": 45
  },
  "verify_cmd": "test -f .qa-artifacts/<日期-功能>/report.md",
  "verify_strict": true,
  "prompt": "..."
}
```

关键字段与执行纪律：
- **`role: "qa"` + `isolation: "direct"`**：标明为验收节点，直接读取目标工作区产物。
- **`read_only: false`**：必须可写，否则无法向 `artifacts_dir`（默认 `.qa-artifacts/`）落盘 `report.md` 与截图。
- **`resource_locks: ["browser"]`**：防止多个浏览器任务并发抢占会话。
- **`enable_mcp`**：与 `config.json` 中 `qa.enable_mcp` 保持一致（CLI 工具用 `false`，Chrome DevTools MCP 等用 `true`）。
- **`dev_server`（可选）**：填写后由引擎在执行 QA 前自动拉起并探活 `ready_url`，QA 任务本身**不要**重复启动服务；服务已在运行则省略该字段。
- **`prompt` 必含要求**：写入已采集的项目、入口/URL、登录态说明、层级与必测/不做清单，并明确声明：
  - **只验收，严禁修改任何业务代码**，仅将报告与截图写入 `.qa-artifacts/`；
  - **遇登录门禁/权限拦截时快速记录状态到 `report.md` 并退出**，不要长时间阻塞重试；
  - **不得再向用户重复发起前置采集提问**。

## 5. 缺陷修复闭环

1. 验收任务完成后，主脑读取 `.qa-artifacts/<当次>/report.md` 核对结论、证据与缺陷清单。
2. 存在待修缺陷时，**不要**让 QA 子任务直接修改业务代码；按缺陷编号（如报告中的缺陷 ID）拆分独立的修复 `plan.json`：
   - `context_files` 传入 `.qa-artifacts/<当次>/report.md`（缺陷较多时切出 ≤ 5 KB Brief）；
   - `owned_paths` 限定待修缺陷对应的业务文件；
   - 继续遵守 `preview --refresh-quota` → 用户确认「开跑」→ `run --detach` → `inspect` 闭环；
   - 修复完成后如需复测，再另派单任务 QA 复验（保持 `resource_locks: ["browser"]` 串行）。
