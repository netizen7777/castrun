---
name: castrun
description: >-
  跨客户端多 Agent 调度与认知协作技能（Antigravity / Cursor / Claude / Codex / CodeBuddy / Gemini CLI）。
  覆盖重型工程拆解派发（run）、可选浏览器/E2E QA 验收，以及轻量只读多模型协作（cast：独立方案、顾问挑刺、审改动、随便问、摸底）。
---

# castrun

跨客户端平权调度入口：按任务类型选择 **重型工程 `run`**、**QA 补测** 或 **轻量只读 `cast`**。

## 触发范围

- **重型工程 `run`**：多文件/跨模块实现、修复或重构（支持需求口径、设计计划与 QA 报告修复产物）。
- **浏览器/E2E QA 验收**：对已完成任务补测，或在 `direct` 串行链末尾按需挂载。
- **轻量只读 `cast`**：独立盲出方案（`plan`）、顾问挑刺（`check`）、审改动（`review`）、随便问（`ask`）、只读摸底（`scout`）。

## 两条不可违背红线

1. **读写分离门禁**：
   - 只读 `cast` 场景在用户点名或同意后直接执行；
   - 任何写任务（`run`、QA 补测、缺陷修复）必须先 `castrun probe <workspace>` 探测环境，再 `castrun preview <plan.json> --refresh-quota` 展示分配表（缺失命令/路径/script 会拦截返回 `2`），**等用户明确回复「开跑」**后再 `run`；验收命令报错可先 `castrun verify` 零成本复验。
2. **赛道红线**：
   - 尊重工作区配置的赛道（可通过 `castrun preview` / `castrun cast show` 查看）；受控/隔离赛道（`isolated: true` 或 `allow_auto_escalate: false`）默认仅在其配置的 worker 池内调度；
   - 仅当用户显式指定 `--to <worker>` 时，才允许当次跨赛道破例。

## 轻量认知协作（`cast`）

调用前先看可用工具与默认路由：

```bash
castrun cast show [--me <client>] [--cwd <dir>]
```

按返回指引执行 `castrun cast <scene> <workspace_or_dir> [task_or_file] [--to <worker>] [--diff [BASE]] [--resume <run_id>]`。
拿到结果后**严格遵循输出末尾 `after` 核实纪律**：逐项核对真实代码与行号，明确标出一致点与分歧点，**不要盲信外援结论**。

## 按需参考文档

- 重型工程调度与客户端增强：`references/engineering-run.md`
- 浏览器/E2E QA 验收与缺陷修复：`references/browser-qa-handoff.md`
- 自定义场景、接入新工具与偏好配置：`references/extend.md`
