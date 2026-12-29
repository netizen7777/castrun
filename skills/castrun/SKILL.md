---
name: castrun
description: >-
  跨客户端多 Agent 调度与认知协作技能（Antigravity / Cursor / Claude / Codex / CodeBuddy / Gemini CLI），覆盖重型工程派发（run）、可选 QA 验收及轻量只读协作（cast）。
---

# castrun

跨客户端平权调度入口：按任务选择 **重型工程 `run`**、**QA 补测** 或 **轻量只读 `cast`**。

## 触发范围

- **重型工程 `run`**：多文件/跨模块实现、修复或重构。
- **浏览器/E2E QA 验收**：已完成任务补测，或 `direct` 串行链末尾按需挂载。
- **轻量协作 `cast`**：只读（`plan`/`check`/`review`/`ask`/`scout`/`blast-radius`）与沙箱红军（`interrogate`）。

## 三条不可违背红线

1. **读写分离门禁**：只读 `cast` 与沙箱 `interrogate` 经用户同意后直接执行；写任务（`run`/QA/修复）须先 `castrun probe <workspace>` 再 `castrun preview <plan.json> --refresh-quota`（缺失环境将拦截返回 `2`），**等用户回复「开跑」**再 `run`；验收报错可先 `castrun verify` 复验。
2. **赛道红线**：尊重工作区赛道（`castrun preview` / `castrun cast show`）；受控/隔离赛道默认仅在其 worker 池调度，仅用户显式传 `--to <worker>` 时允许当次跨赛道破例。
3. **问答门禁禁止代答**：当 `get_run_status` / `inspect_run` / `watch` 返回 `needs_input` 任务时，宿主 Agent **必须**将 `pending_question`（问题、上下文与候选项）原样转达给用户，**严禁未经用户明确回复擅自调用 `reply_task` 或 `castrun reply` 代答**。

## 轻量认知协作（`cast`）

```bash
castrun cast show [--me <client>] [--cwd <dir>]
```

按返回指引执行 `castrun cast <scene> <workspace_or_dir> [task_or_file] [--to <worker>] [--diff [BASE]] [--resume <run_id>]`。可加 `--panel`（`auto`/`lenses`/多席）并发会诊；高风险需 L4/L5 实跑证据可用 `interrogate`（用完即焚 worktree 沙箱，复现 diff 落盘 `sandbox.patch`，见 `references/extend.md`）。拿到结果后按 `after` 核实源码，不盲信外援。

## 按需参考文档

- 重型工程调度与客户端增强：`references/engineering-run.md`
- 浏览器/E2E QA 验收与缺陷修复：`references/browser-qa-handoff.md`
- 自定义场景、接入新工具与偏好配置：`references/extend.md`
- 历史归档与空间维护：`castrun archive scan` / Monitor 顶栏归档抽屉
