# Changelog

## [1.5.0] - 2026-12-30

> **CastRun (`castrun`) v1.5.0 — introduces the disposable sandboxed red-team scene (`cast interrogate`) with hardened worktree isolation, multi-seat concurrent consultation (`cast --panel`), cross-run failure pattern clustering (`audit --runs`), `blast-radius` / `resume --fresh` workflow guardrails, and overlay daemon & capsule mounting reliability fixes.**
>
> **CastRun（`castrun`）v1.5.0 —— 新增用完即焚的沙箱红军场景（`cast interrogate`）与全链路隔离加固、多席并发会诊与双视角盲跑（`cast --panel`）、跨 Run 失败模式聚类与分层防线诊断（`audit --runs`）、`blast-radius` / `resume --fresh` 调度护栏，以及顶栏胶囊与守护进程稳定性修复。**

### Highlights / 核心亮点

- **Disposable Sandbox Red-Team Scene (`cast interrogate`) & Hardened Isolation / 用完即焚沙箱红军场景（`cast interrogate`）与全链路隔离加固**
  Added the `interrogate` sandbox scene, which mirrors uncommitted host changes into an isolated temporary Git worktree, runs real reproduction scripts and boundary tests, captures a sanitized `sandbox.patch` (preserving non-ASCII and spaced paths under `core.quotePath=true` via `-c core.quotePath=false` and NUL-delimited `-z` parsing), and forcefully tears down the temporary worktree and branch while keeping the host workspace untouched. Hardened sandbox boundaries with single-repo `.code-workspace` enforcement, `WorktreeManager.bootstrap_worktree(..., sandbox_strict=True)` (blocking `.env*` leaks, host `node_modules` symlink write-through, and untrusted `setup_cmd`), safe mirroring of tracked symlinks and `0444` read-only files, non-UTF-8 porcelain `-z` desync protection, `..`-safe repo slugs, post-bootstrap baseline isolation, subdirectory `--context` relativization, and explicit `diff_error` / `init_exc` status persistence.
  新增内置沙箱红军场景 `interrogate`：在独立临时 Git worktree 中镜像主工作区未提交改动并建立独立基线提交，实跑复现脚本与边界测试，采集脱敏后的 `sandbox.patch`（全链路启用 `-c core.quotePath=false` 与 `-z` NUL 分隔解析，兼容中文与含空格路径），任务结束自动强删沙箱且保证主仓零改动。同时补齐 10+ 项隔离与健壮性加固：拦截多仓 `.code-workspace` 逃逸、`bootstrap_worktree(..., sandbox_strict=True)` 阻断 `.env*` 泄漏 / 宿主机 `node_modules` 符号链接写穿 / `setup_cmd` 越权执行、支持已跟踪符号链接与 `0444` 只读文件镜像、防御非 UTF-8 `R`/`C` token 流失步与 `copy_files` 非法 `"."` 路径、隔离 bootstrap 改动基线、子目录 `--context` 相对化以及显式落盘 `diff_error` 与初始化失败状态。
- **Multi-Seat Concurrent Panel Consultation (`cast --panel`) / 多席并发会诊与双视角盲跑（`cast --panel`）**
  Added `worker[:model][#lens]` seat syntax, four built-in read-only lenses, a three-tier automatic panel assembly ladder with configurable `cast_panels` presets (strictly honoring track isolation, `allowed_workers`, and model-family boundaries), and the concurrent `run_cast_panel` engine featuring single-pass diff capture, `reply.md` persistence, partial-failure tolerance, pool-scoped cooldowns, and output-length truncation guardrails.
  新增 `worker[:model][#lens]` 席位语法、4 个内置只读 Lens 与三层自动组盘阶梯（含 `cast_panels` 预设，严守赛道隔离、`allowed_workers` 与模型家族边界）；并发会诊引擎 `run_cast_panel` 支持单次 diff 采集、`reply.md` 落盘、`partial` 容错、按池冷却与输出长度截断护栏，并支持 `--panel lenses` 强制单主力双视角盲跑。
- **Cross-Run Failure Pattern Clustering (`audit --runs`) / 跨 Run 失败模式聚类与分层防线诊断（`audit --runs`）**
  Added `castrun audit --runs` (`--days`, `--limit`, `--workspace`, `--mode`, `--all-origins`) to aggregate historical run health, Worker/Model stability rankings, path-sanitized mistake-class clustering, and layered defense recommendations across past runs.
  新增 `castrun audit --runs`（支持 `--days`、`--limit`、`--workspace`、`--mode`、`--all-origins` 及参数互斥校验），通过路径脱敏签名归一化聚合历史 Run 健康度、Worker/Model 稳定性排行、高频失败模式聚类（Mistake Classes）并输出分层防线建议。
- **Workflow Guardrails: `blast-radius` Scene, Large-Diff Hints & `resume --fresh` / 调度护栏：`blast-radius` 场景、大 Diff 提示与 `resume --fresh`**
  Added the read-only `blast-radius` scene with an explicit L1–L5 evidence hierarchy (and aligned `review` evidence sourcing), tightened concise execution rules in `executor.md`, introduced large-diff file/patch-size context-protection hints in `build_handoff`, and added `resume --fresh` for clean retries carrying the previous `diff.patch` reference.
  新增只读场景 `blast-radius`（含 L1–L5 证据层级并同步升级 `review` 证据来源要求），在默认施工规则中收紧精简纪律，在 `build_handoff` 新增改动规模与补丁体积护栏提示，并为 `resume` 增加 `--fresh` 干净重跑选项（携带上一轮 `diff.patch` 路径）。
- **Overlay Daemon Lifecycle & Capsule Mounting Reliability / 顶栏胶囊挂载与守护进程稳定性修复**
  Added an event-loop keep-alive timer in `overlay/daemon.mjs` to prevent silent exits during transient zero-CDP windows, filtered POSIX zombie processes in `pid_alive` / `defaultIsPidAlive`, and introduced multi-thread-safe detached trampoline spawning (`spawn_detached_process`) to prevent orphaned zombie daemons. Fixed empty rounded frames after delayed capsule mounts, split-pane false detachment when expanding right sidebars, and `revealHostPanel` false clicks during sidebar slide-in transitions.
  为 `overlay/daemon.mjs` 增加保活定时器杜绝零 CDP 连接时静默退出，在 `pid_alive` 与守护进程判活中过滤 POSIX 僵尸进程并新增托孤派生 `spawn_detached_process` 避免长寿父进程遗留僵尸进程；同步修复胶囊延迟挂载空框、左右分屏展开右侧栏误摘除以及侧栏滑入期 `revealHostPanel` 误点问题。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.5.0/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.5.0/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.5.0/castrun-1.5.0-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.5.0.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.5.0.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.5.0-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.5.0.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.5.0/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.5.0/README.zh-CN.md)

## [1.4.0] - 2026-12-29

> **CastRun (`castrun`) v1.4.0 — introduces minimalist multi-surface version visibility & drift diagnostics, upgrades the Top-bar Capsule Tier 1 hover card to a full 5-state summary, and hardens overlay injection with a four-layer anti-misinjection guard that eliminates `fixed_fallback`.**
>
> **CastRun（`castrun`）v1.4.0 —— 新增极简多端版本号呈现与不一致诊断，将顶栏胶囊 Tier 1 悬停气泡升级为全状态三段式摘要卡片，并落地悬浮胶囊四道防误挂载防线、彻底移除 `fixed_fallback` 根治辅栏/预览器误注入问题。**

### Highlights / 核心亮点

- **Minimalist Version Display & Multi-Component Drift Diagnostics / 极简版本号展示与多端不一致诊断**
  Added `runtime_version` across Admin HTTP, MCP App, and IDE Bridge plus build-time `__CASTRUN_UI_VERSION__` injection and strict-CSP `data-extension-version` forwarding, removing the hardcoded `'1.0.0'` in `bridge-mcp.ts`. Monitor keeps the main header and capsule clutter-free while surfacing a silent primary version (with clickable amber mismatch dot) in the Settings Drawer footer and a 3-component version card (Python Runtime / Monitor UI / IDE Extension) with PEP 440/SemVer normalization and one-click copy in the Service & Diagnostics tab. `castrun doctor` now reports `castrun_version` and checks source-repo component alignment, and `scripts/bump-version.py` synchronizes all 6 manifests including `overlay/package.json`.
  在 Admin HTTP、MCP App 与 IDE Bridge 全链路透出 `runtime_version`，配合前端构建期 `__CASTRUN_UI_VERSION__` 注入与严格 CSP 下的 `data-extension-version` 透传，清除 `bridge-mcp.ts` 中的 `'1.0.0'` 硬编码。保持主界面与悬浮胶囊零多余元素，仅在设置抽屉左下角展示静默主版本与可点击琥珀色不一致圆点，并在「服务与诊断」Tab 提供三端版本明细（支持 PEP 440/SemVer 预发布等价归一化）、不一致标黄告警与一键复制；`castrun doctor` 同步展示版本号与源码模式子组件漂移告警，`scripts/bump-version.py` 扩展为统一管理含 `overlay/package.json` 在内的 6 个版本清单。
- **Top-bar Capsule Four-Layer Anti-Misinjection Guard / 悬浮胶囊四道防误挂载防线（移除 `fixed_fallback`）**
  Eliminated `fixed_fallback` in favor of an `unmounted_wait` strategy that actively detaches both `host` and `portalHost` whenever no valid host titlebar exists. Added strict CDP target filtering (blocking local file viewers/previews, `openerId` popups, IDE `auxiliaryWindow.html`, webviews, and DevTools), self-contained titlebar geometry & ancestor/sash blacklists, document eligibility guards (`window === window.top`, HTML MIME, visible workbench), and daemon health probing based on `UPDATE_HOOK_NAME` to prevent re-inject loops while reporting accurate `mounted` state.
  彻底删除 `fixed_fallback` 改用宁缺毋滥的 `unmounted_wait` 策略，找不到合法主顶栏时主动摘除 `host` 与 `portalHost` 残留；通过 CDP 目标过滤（拦截本地文件预览器、`openerId` 弹窗、IDE 辅助窗、webview 与 DevTools）、自包含顶栏几何与辅栏/sash 黑名单、文档资格守卫（顶层窗口/HTML MIME/可见 workbench）及 `daemon.mjs` 基于 `UPDATE_HOOK_NAME` 探活，彻底解决 Antigravity Desktop 右侧文件预览器等场景的误注入与自愈死循环。
- **Top-bar Capsule Tier 1 Five-State Summary Card / 顶栏胶囊 Tier 1 全状态三段式悬停卡片**
  Upgraded the Tier 1 hover bubble into a 300px frosted read-only summary card across all 5 states (`paused`, `needs_input`, `failed`, `running`, `idle`), featuring 160-character pending question previews, prioritized active mini-agents with overflow counts, lock and extra-run badges, viewport-clamped positioning, native `title` suppression, and `reduced_motion` support.
  将顶栏胶囊 Tier 1 悬停提示升级为 300px 磨砂只读三段式摘要卡片，完整覆盖五种运行态，支持待回复问题 160 字预览、活跃 Agent 优先级排序与溢出计数、锁与额外 Run 徽章、基于实测尺寸的视口边界定位、屏蔽原生 `title` 提示及减弱动效适配。
- **Active-Run Failure Isolation & Cross-Host Acknowledgement Sync / 活跃 Run 失败归属隔离与跨宿主已读同步**
  Scoped active-state capsule pills and Tier 1 hover cards strictly to failures belonging to active runs (and filtered finished historical failed tasks out of active hover agent lists), preventing prior completed/failed runs from mislabeling a healthy running run. Added per-origin persistence (`<home>/state/capsule_ack.json`) and an `acknowledgeFailure` RPC broadcast in `overlay/daemon.mjs` so clearing a failure badge in one host or window (e.g., Antigravity Desktop) immediately clears it across all sibling hosts/windows (e.g., Antigravity IDE) and persists across reloads and restarts.
  将活跃态顶栏胶囊与悬停卡片的失败红标严格限定在当前活跃 Run 自身，并从活跃卡片任务列表中过滤历史已结束的失败任务，避免旧 Run 的失败误挂到健康运行中的 Run；同时新增按 `origin` 持久化的 `<home>/state/capsule_ack.json` 与 `acknowledgeFailure` RPC 广播，在任意宿主/窗口（如 Antigravity Desktop）清除失败标记后，同源对端窗口（如 Antigravity IDE）立即同步清除且重载/重启不回弹。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.4.0/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.4.0/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.4.0/castrun-1.4.0-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.4.0.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.4.0.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.4.0-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.4.0.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.4.0/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.4.0/README.zh-CN.md)

## [1.3.0] - 2026-12-29

> **CastRun (`castrun`) v1.3.0 — hardens CLI/ACP orchestration with strict resume/escalate session isolation, model-aware effort clamping (including Antigravity `--effort` pass-through), worker circuit-breaker & `castrun-report` diff cross-checking, and prefix-cache-friendly prompt assembly.**
>
> **CastRun（`castrun`）v1.3.0 —— 全面加固 CLI/ACP 多 Agent 调度层：补齐续跑/升档严格会话断链边界、模型能力驱动的 `effort` 自动钳制与 Antigravity `--effort` 透传、Worker 2 次失败熔断与 `castrun-report` Diff 交叉核验，以及前缀缓存友好型 Prompt 重排与 Plan 级 `shared_context`。**

### Highlights / 核心亮点

- **Strict Resume & Escalate Session Isolation / 续跑与升档严格会话断链边界**
  `DispatcherEngine.resume_task` / `resume_task_async` and `castrun cast --resume` now automatically drop `resume_session_id` whenever escalating (`--escalate`) or switching `worker`, `model`, or `effort`, opening a clean session preloaded with the original task prompt and prior attempt summary (`changed_files`, `step_report.notes`, or error/verify output). Plain same-config resumes continue locking `model` and `effort` to preserve the existing session.
  `DispatcherEngine.resume_task` / `resume_task_async` 与 `castrun cast --resume` 在触发升档（`--escalate`）或切换 `worker`/`model`/`effort` 时自动清空旧 `resume_session_id` 并开启干净新会话，完整注入原始任务要求与上一轮摘要（已改文件、`step_report.notes` 或报错/验证输出）；无配置变更的普通续跑继续锁定 `model`/`effort` 复用原会话。
- **Model-Aware Effort Clamping & Antigravity `--effort` Support / 模型能力驱动的 Effort 自动钳制与 Antigravity `--effort` 透传**
  Added `EFFORT_ORDER`, configurable `model_capabilities` defaults (overridable in user config with most-specific wildcard matching), and `clamp_effort_for_model` in `castrun/config.py`, integrated across `engine.py` and `cast.py` and persisted onto `TaskResult.effort`. `AntigravityRunner` now forwards `--effort` automatically whenever the target model ID does not already end with a tier suffix (`-none` through `-max`).
  在 `castrun/config.py` 新增 `EFFORT_ORDER`、可覆盖的 `model_capabilities` 默认上限规则与 `clamp_effort_for_model` 钳制函数，全链路接入 `engine.py` 与 `cast.py` 并落盘 `TaskResult.effort`；`AntigravityRunner` 自动透传 `--effort`，并在模型名已自带档位后缀时跳过以避免冲突。
- **Worker Circuit Breaker & `castrun-report` Diff Cross-Checking / Worker 2 次失败熔断与 `castrun-report` Diff 交叉核验**
  Added the pure-stdlib `castrun-report` protocol (`castrun/report_protocol.py`) and updated `castrun/rules/executor.md` with a 2-consecutive-failure circuit-breaker rule and trailing JSON report contract (`done` / `blocked` / `partial`). Workers self-reporting `blocked` fail fast (skipping `verify_cmd` and blocking downstream DAG tasks), while `cross_check_report_diff` normalizes relative/repo-prefixed paths to flag claimed-vs-actual diff discrepancies in `castrun inspect` (`zh-CN` / `en`).
  新增纯标准库 `castrun-report` 汇报协议（`castrun/report_protocol.py`）并更新默认执行规则，约定同一阻塞连续失败 2 次立即停止重试并输出末尾结构化汇报块；Worker 自报 `blocked` 时调度器直接熔断置失败（跳过验证命令并阻断下游 DAG），同时通过 `cross_check_report_diff` 归一化路径核对声称改动与真实 Diff 偏差，并在 `castrun inspect` 中英双语告警。
- **Prefix-Cache-Friendly Prompt Assembly & Plan `shared_context` / 前缀缓存友好型 Prompt 重排与 Plan 级 `shared_context`**
  Added `PlanSpec.shared_context` and reordered `compose_task_prompt` to place stable shared sections (`## 公共上下文`, `## 边界`, `## 参考`) before per-task sections (`## 白名单`, `## 上游`, `## 任务`, `## 验证`), maximizing byte-identical prompt prefix reuse across parallel tasks while preserving full backward compatibility with legacy manifests.
  `PlanSpec` 新增可选 `shared_context` 字段并重排 `compose_task_prompt` 段落顺序，将稳定共享段（`## 公共上下文` → `## 边界` → `## 参考`）置于单任务独有段（`## 白名单` → `## 上游` → `## 任务` → `## 验证`）之前，提升并行任务前缀缓存命中率，同时完全兼容旧 manifest。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.3.0/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.3.0/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.3.0/castrun-1.3.0-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.3.0.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.3.0.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.3.0-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.3.0.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.3.0/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.3.0/README.zh-CN.md)

## [1.2.0] - 2026-12-29

> **CastRun (`castrun`) v1.2.0 — delivers the Topbar Capsule v2 with a redesigned 368×112 pixel-studio mini-office stage, full-stack run archiving & retention policies, workspace-targeted handoff session creation with cross-project guardrails, and hardened IDE extension/monitor routing.**
>
> **CastRun（`castrun`）v1.2.0 —— 带来顶栏胶囊 v2 与 368×112 像素工作室微舞台重构、历史归档与保留策略全链路、验收会话按目标工作区定向直建与跨项目防误建拦截，以及 IDE 扩展冲突修复与监控路由加固。**

### Highlights / 核心亮点

- **Topbar Capsule v2 & 368×112 Pixel-Studio Mini-Office / 顶栏胶囊 v2 与 368×112 像素工作室微舞台**
  Upgraded the topbar capsule to a three-tier progressive disclosure experience (compact pill with 2px micro-progress bar & 20s doneLatch, idle-silent hover bubble, and click-stable 368px popover with accordion inline reply & deduplicated Run rows) backed by a 368×112 (23×7 tile) Canvas 2D pixel studio aligned with the main office renderer. Includes 61 baked same-source sprites, warm wood plank floors, woven carpet, panoramic day/night windows, glass partition, 2.5D chair backrest occlusion, named-anchor anti-overlap lounge simulation, interactive desk props (lamp, rubber duck, lucky cat), resident `gitcat`, pure canvas footer overflow badges, and direct Diff tab navigation.
  将顶栏胶囊升级为三层渐进交互（2px 微进度条与 20s 完成锁存胶囊、空闲静默悬停气泡、368px 稳定点击浮层含手风琴就地回复与去重 Run 列表），并重构对齐主面板美术体系的 368×112（23×7 格）Canvas 2D 像素工作室微舞台：内嵌 61 张同源烘焙精灵、暖木地板、编织地毯、日夜全景窗、玻璃隔断、2.5D 椅背遮挡、具名锚点防穿模休息区引擎、桌面互动小摆件（台灯/小黄鸭/招财猫）、常驻 `gitcat`、画布底部溢出角标分离与全栈 Diff 直达。
- **Run Archiving & Retention Policies / 历史归档与保留策略全链路**
  Added end-to-end archiving (`castrun/archive.py`, `castrun archive` CLI, Admin HTTP API, MCP tools, and Monitor UI Archive Drawer) with configurable retention rules, safe restore/purge workflows, and hardened IDE Bridge path reloading.
  新增历史运行记录归档与保留策略全链路（`castrun/archive.py`、`castrun archive` CLI、Admin HTTP API、MCP 工具与监控面板归档抽屉），支持按策略自动归档、还原与清理，并加固 IDE Bridge 路径重载逻辑。
- **Workspace-Targeted Handoff & Cross-Project Guardrails / 验收会话按目标工作区定向直建与防误建拦截**
  Enhanced handoff and notification workflows (`castrun/ide_bridge.py`, `castrun/notify.py`, Monitor UI bridge) to target the exact workspace when creating inspection/handoff conversations and block accidental cross-project session creation.
  强化交接与通知链路（`castrun/ide_bridge.py`、`castrun/notify.py` 与前端 Bridge），支持按目标工作区定向直建验收会话，并在跨项目上下文不匹配时主动拦截防误建。
- **IDE Extension Conflict Fixes & Plan Preflight Hardening / IDE 双扩展冲突修复与计划预检补强**
  Resolved dual-extension registration conflicts across IDEs, refined Antigravity IDE monitor opening strategy, and strengthened preflight/context-adapter checks before run execution.
  修复多 IDE 双扩展冲突，优化 Antigravity IDE 监控面板打开策略，并补强执行前预检与上下文适配器校验。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.2.0/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.2.0/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.2.0/castrun-1.2.0-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.2.0.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.2.0.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.2.0-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.2.0.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.2.0/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.2.0/README.zh-CN.md)

## [1.1.0] - 2026-12-27

> **CastRun (`castrun`) v1.1.0 — introduces interactive worker Q&A (`needs_input` / `castrun-ask`) across CLI, MCP, Monitor UI, Pixel Office, and Topbar Capsule, plus copy-on-write worktree dependency cloning, `castrun doctor` environment diagnostics, and hardened overlay daemon locking.**
>
> **CastRun（`castrun`）v1.1.0 —— 新增跨 CLI、MCP、Monitor UI、像素办公室与顶栏胶囊的 Worker 交互提问与决策闭环（`needs_input` / `castrun-ask`），同时带来 Worktree CoW 零拷贝依赖克隆、`castrun doctor` 全栈只读环境诊断与 Overlay 守护进程并发锁加固。**

### Highlights / 核心亮点

- **Interactive Worker Q&A & Decision Loop (`needs_input` / `castrun-ask`) / Worker 交互式提问与全端决策闭环**
  Added the pure-stdlib `castrun-ask` protocol (`castrun/ask_protocol.py`) so Workers (and read-only `castrun cast --allow-ask`) can pause on genuine blockers with a structured question card (context, up to 6 options, and recommended choice) and enter `needs_input` state instead of guessing. Replies flow end-to-end through `castrun reply` (supporting `--option`, `--answer`, `--abort`, `--escalate`, and `--detach`), live in-flight delivery or offline resume in `DispatcherEngine`, Admin HTTP API, MCP (`reply_task` / `app_reply_task` with a strict no-impersonation guardrail), IDE Bridge, desktop notifications, timeline records, Monitor UI decision cards, Pixel Office status bubbles, and Topbar Capsule amber breathing alerts.
  新增纯标准库 `castrun-ask` 提问协议（`castrun/ask_protocol.py`），Worker 与只读 `castrun cast --allow-ask` 遇到关键阻塞时可输出结构化提问单（含上下文、最多 6 个候选项与推荐标记）并暂停进入 `needs_input` 状态；打通 `castrun reply`（支持选项、自由回复、中止、升档续跑与后台恢复）、运行中实时投递与离线续跑、Admin HTTP API、MCP 工具（`reply_task` / `app_reply_task`，内置禁止代答红线）、IDE Bridge、系统通知、时间线，以及 Monitor UI 决策卡片、像素办公室气泡与顶栏胶囊琥珀呼吸提醒。
- **Copy-on-Write Worktree Dependency Cloning / Worktree CoW 零拷贝依赖克隆与 Monorepo 支持**
  Added pure-stdlib CoW capability detection and strict cloning primitives in `castrun/platform_utils.py` (macOS APFS `clonefile` and Linux `cp --reflink=always`). `castrun/worktree.py` now discovers monorepo workspace package `node_modules`, supports configurable `cow_dirs`, and falls back safely when CoW is unavailable.
  在 `castrun/platform_utils.py` 新增纯标准库 CoW 探测与严格克隆原语（支持 macOS APFS 与 Linux reflink）；`castrun/worktree.py` 支持 monorepo 子包 `node_modules` 自动发现、`cow_dirs` 策略与不可用时的安全回退，大幅降低隔离工作区依赖准备耗时与磁盘占用。
- **Read-Only Environment Diagnostics (`castrun doctor`) / 全栈只读环境诊断命令**
  Added `castrun doctor [--live] [--json]` to audit runtime prerequisites, CoW support, network/proxy settings (including PAC detection), config validity, installed Agents, IDE/Overlay/Skills integrations, and workspace readiness with full `zh-CN` / `en` localization and Windows `cp1252`-safe output.
  新增 `castrun doctor [--live] [--json]` 只读诊断命令，覆盖运行环境、CoW 能力、网络与代理（含 PAC 提示）、配置、Agent 工具链、IDE/Overlay/Skills 集成与工作区健康度，提供完整中英双语文案并兼容 Windows `cp1252` 控制台输出。
- **Hardened Overlay Daemon Locking & Owner Lifecycle / Overlay 守护进程并发锁与租约硬化**
  Introduced a cross-platform sidecar mutex (`_overlay_lock_guard`) and owner merging for `overlay-daemon.lock` in `castrun/overlay_hosts.py` alongside daemon/local-store updates, preventing concurrent read-modify-write races and orphaned zero-owner daemon exits.
  为 `overlay-daemon.lock` 新增跨平台边车互斥锁与 owner 合并保护，并优化 Overlay 守护进程与本地状态读取逻辑，避免并发启停导致 owner 丢失或无主误退出。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.1.0/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.1.0/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.1.0/castrun-1.1.0-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.1.0.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.1.0.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.1.0-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.1.0.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.1.0/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.1.0/README.zh-CN.md)

## [1.0.2] - 2026-12-26

> **CastRun (`castrun`) v1.0.2 — adds repository toolchain probing, hard verify-command preflight & zero-cost re-verification, cross-process direct-write locks with zombie-timer freezing, and unified run-level token usage reporting.**
>
> **CastRun（`castrun`）v1.0.2 —— 新增仓库工具链探测、验收命令硬预检与零成本复验、跨进程 `direct` 并发写入锁与僵尸任务耗时冻结，以及全链路 Token 用量归一化汇总展示。**

### Highlights / 核心亮点

- **Toolchain Probing & Strict Verify Preflight / 工具链探测与验收预检硬门禁**
  Added `castrun probe <workspace>` to inspect real Python, Node.js, Go, and Rust toolchains with zero external dependencies and automatically inject verified environment facts into `castrun plan` prompts. `castrun preview` (with optional `--probe`), `run`, and `resume-run` now split risks into blocking errors and warnings, halting on missing binaries, invalid `cd` directories, unknown `package.json` scripts, or unbootstrapped worktree venvs with exit code `2` (overrideable via `--ignore-preflight`).
  新增 `castrun probe <workspace>` 零依赖探测仓库真实的 Python、Node.js、Go 与 Rust 工具链环境，并在 `castrun plan` 阶段自动注入环境事实，避免凭空猜测解释器或脚本名；`preview`（可选 `--probe`）、`run` 与 `resume-run` 将预检风险拆分为阻塞错误与警告，遇到缺失命令、无效 `cd` 目录、不存在的 `package.json` 脚本或未初始化依赖的 worktree 引用时以退出码 `2` 硬拦截（可通过 `--ignore-preflight` 跳过）。
- **Zero-Cost Task Re-Verification (`castrun verify`) / 零成本原地复验与错误归因**
  Classified environment-level verification failures (`command_not_found`, `permission_denied`) via `verify_error_kind` with direct recovery hints in `castrun inspect`, and added `castrun verify <run_id> <task_id> [--cmd ...] [--update-plan]` so misspelled or missing-path verify commands can be fixed and re-verified locally without re-running the Worker before resuming downstream tasks.
  通过 `verify_error_kind` 区分环境/命令缺失类验收失败（`command_not_found`、`permission_denied`）并在 `castrun inspect` 给出恢复指引；新增 `castrun verify <run_id> <task_id> [--cmd ...] [--update-plan]`，支持原地修正验收命令并零成本复验，无需重跑 Worker 即可直接 `resume-run` 恢复下游任务。
- **Cross-Process Write Lock & Zombie Timer Freezing / 跨进程写入锁与僵尸任务耗时冻结**
  Added cross-platform workspace write locks (`castrun/run_guard.py`) to detect and block concurrent `direct`-mode mutations on the same repository (bypassable with `--allow-concurrent`). Detached `SIGTERM` handlers now cleanly mark runs as interrupted, and dead/orphaned tasks freeze their elapsed timers across CLI status and live Monitor views.
  新增跨平台仓库写入锁与冲突检测，防止多个 `castrun` 进程在 `direct` 模式下并发修改同一仓库（可通过 `--allow-concurrent` 显式放行）；同时完善后台进程 `SIGTERM` 中断收尾，并在 CLI 与实时监控视图中冻结已失效/僵尸任务的运行耗时。
- **Run-Level Token Usage Aggregation & ACP Session Recovery / Token 用量归一化、ACP 日志回捞与 Run 级汇总**
  Introduced pure-stdlib token normalization, multi-turn runner usage accumulation, and cursor-based local session-log recovery for ACP workers (CodeBuddy and Gemini CLI). `castrun status`, `castrun inspect`, and the Monitor UI now display run-level token totals, per-worker/model breakdowns, and multi-attempt usage details with full `zh-CN` / `en` localization.
  新增纯标准库 Token 用量归一化与多轮累加逻辑，并为 ACP Worker（CodeBuddy、Gemini CLI）补齐基于游标去重的本地会话日志用量回捞；`castrun status`、`castrun inspect` 与 Monitor UI 同步展示 Run 级 Token 汇总、按 Worker/模型分组小计及多轮执行明细（含完整中英文文案）。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.0.2/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.0.2/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.0.2/castrun-1.0.2-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.0.2.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.0.2.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.0.2-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.0.2.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.0.2/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.0.2/README.zh-CN.md)

## [1.0.1] - 2026-12-25

> **CastRun (`castrun`) v1.0.1 — patch release fixing Topbar Capsule Overlay target filtering and stale session cleanup across Antigravity Desktop and IDE hosts.**
>
> **CastRun（`castrun`）v1.0.1 补丁版 —— 修复顶栏胶囊悬浮监控在 Antigravity Desktop 与 IDE 宿主内误挂内嵌浏览器标签页及失效会话残留问题。**

### Highlights / 核心亮点

- **Stricter Overlay Host Page Filtering / 更精准的顶栏胶囊宿主页面过滤**
  Topbar Capsule Overlay now validates mountable page protocols and origins in `classifyHostTarget`: Antigravity Desktop only accepts local desktop protocols or loopback main windows matching the Antigravity title (excluding the CastRun admin port, local dev previews, and external websites), while VS Code-family IDE hosts (`antigravity_ide`, `cursor`, `codebuddy`, `vscode`) only mount on workbench protocols (`vscode-file:`, `vscode-app:`, `file:`).
  顶栏胶囊悬浮监控现在会在 `classifyHostTarget` 中严格校验可挂载页面协议与来源：Antigravity Desktop 仅放行本地协议或标题匹配的非管理端回环主窗口（排除内嵌外部网页、本地开发页与 CastRun 管理端页面），其余 VS Code 系 IDE 宿主仅放行 workbench 协议页面，避免胶囊误入内嵌浏览器标签页。
- **Clean Detach for Unmountable Still-Open Pages / 仍打开但已不可挂载页面的自动卸载清理**
  During CDP target polling, `OverlayDaemon` now forwards `adminPort` and tracks currently open raw target IDs so pages that remain open after becoming unmountable are actively unmounted and cleaned up rather than leaving stale overlay sessions behind.
  `OverlayDaemon` 在 CDP 目标轮询中透传 `adminPort` 并记录当前存活的原始目标 ID；当页面保持打开但变为不可挂载状态时，自动执行卸载与会话清理，消除界面残留。
- **Expanded Overlay Regression Tests / 补充顶栏胶囊过滤单元测试**
  Added unit tests covering Antigravity Desktop loopback windows, rejected external/local/admin embedded tabs, and VS Code-family IDE workbench filtering.
  新增针对 Antigravity Desktop 回环主窗、内嵌外部/本地/管理端标签页拦截及 VS Code 系 IDE 过滤逻辑的回归单元测试。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.0.1/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.0.1/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.0.1/castrun-1.0.1-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.0.1.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.0.1.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.0.1-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.0.1.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.0.1/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.0.1/README.zh-CN.md)

## [1.0.0] - 2026-12-24

> **CastRun (`castrun`) v1.0.0 — initial public release of the local-first, zero-dependency multi-agent coding orchestrator for CLI & ACP agents.**
>
> **CastRun（`castrun`）v1.0.0 正式首发 —— 本地优先、核心零依赖的多 Agent 编程调度与协同编排器（支持 CLI 与 ACP）。**

### Highlights / 核心亮点

- **Multi-Agent DAG Orchestration & Automatic Isolation / 多 Agent DAG 编排与自动隔离**
  Orchestrate Claude Code, Codex, Cursor, Antigravity, Gemini CLI, CodeBuddy, Qwen, Kimi, OpenCode, and local Python plugins via structured DAG plans, 6 built-in roles (`scout`, `planner`, `builder`, `qa`, `chief`, `reviewer`), two-stage planning (`castrun plan`), and quota-aware routing. Single-writer runs execute directly with Git checkpoint rollback; concurrent writes to the same repository automatically upgrade to isolated `git worktree` branches.
  统一编排主流 CLI 与 ACP 编程 Agent，内置 DAG 依赖调度、6 个角色预设、两段式需求拆解（`castrun plan`）与额度感知路由；单写直改支持 Git Checkpoint 一键回滚，同仓库并发写自动升级独立 `git worktree` 隔离。
- **Lightweight Read-Only Cross-Model Collaboration (`cast`) / 轻量只读跨模型协同**
  Built-in `plan`, `check`, `review`, `ask`, and `scout` scenes with automatic `--diff` collection and multi-round `--resume`, backed by both ACP protocol-level write interception and `fs_guard` post-run filesystem verification.
  内置 5 大只读协作场景，支持自动采集 `--diff` 与受控多轮 `--resume`，由 ACP 协议层写拦截与 `fs_guard` 事后文件快照双重兜底。
- **Pure-Stdlib ACP & 1-Second Discovery / 纯标准库 ACP 与 1 秒工具发现**
  Zero third-party core dependencies (`AcpRunner` over JSON-RPC 2.0 stdio), zero-launch local agent discovery (`castrun discover`), and process-level recursion breaker (`CASTRUN_SUBAGENT`).
  核心运行零第三方依赖，1 秒零启动探测本机可用 Agent 与登录状态，内置进程级防递归熔断护栏。
- **Unified Live Monitor, Pixel Office & Topbar Capsule Overlay / 三端实时监控、像素工作室与顶栏胶囊**
  Prebuilt Live Monitor & Pixel Office UI shipped across standalone Web Console (`castrun console --open`), IDE Extension (`.vsix` for VS Code / Cursor / Antigravity / CodeBuddy), and MCP App, with millisecond-class lazy-loaded startup (`katex.js` / `mermaid.js`), unified `~/.castrun/monitor.json` preferences, and a zero-dependency Electron CDP topbar capsule overlay (`castrun overlay start|stop|status|authorize-host`).
  开箱即用的实时监控与 Pixel Office 像素工作室界面，覆盖独立 Web 控制台、IDE 编辑器扩展（`.vsix`）与 MCP App，具备百毫秒级按需懒加载启动、`~/.castrun/monitor.json` 多端配置热同步，以及免改 `app.asar` 的 Electron CDP 顶栏胶囊悬浮监控。
- **End-to-End Bilingual i18n (`zh-CN` / `en`) / 全栈端到端中英双语国际化**
  Full Simplified Chinese & English localization across Python CLI/core (`castrun/locales/*.json`), Monitor UI, Topbar Capsule, IDE Extension (`package.nls*.json`), and cross-platform installers (`install.sh --lang` / `install.ps1 -Lang`), with `castrun lang` and zero-reload language hot-switching.
  覆盖 Python CLI 与核心模块、监控 UI、顶栏胶囊、IDE 扩展及跨平台安装脚本的全栈中英双语化，支持 `castrun lang` 及界面无刷新实时热切换。
- **Zero-Build Cross-Platform Installer & Lifecycle / 免编译跨平台安装与全生命周期管理**
  Official installers for macOS, Linux, and Windows (`install.sh` / `install.ps1`) require only Python 3.11+ (no `git clone`, Node.js, or pnpm), with `SHA256SUMS.txt` verification, immutable runtime snapshots, and `castrun self update / rollback / sync-skills / install-ide / uninstall`.
  跨平台一键安装脚本仅需 Python 3.11+（免源码克隆、免 Node.js / pnpm），支持 `SHA256SUMS.txt` 完整性校验、不可变快照多版本回滚与完整自管理命令。

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/v1.0.0/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/v1.0.0/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/v1.0.0/castrun-1.0.0-py3-none-any.whl[all]"
```

> Add `--core-only` / `-CoreOnly` for zero-dependency offline CLI mode, `--lang zh-CN|en` / `-Lang zh-CN|en` to select installer language, or `--archive <local-archive>` / `-Archive <local-archive>` for air-gapped installation.
> 附加 `--core-only` / `-CoreOnly` 可启用纯标准库零依赖模式，通过 `--lang` / `-Lang` 指定安装器语言，或使用 `--archive` / `-Archive` 进行离线归档安装。

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-v1.0.0.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-v1.0.0.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Overlay + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-1.0.0-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI & locales / 含监控 UI 与双语包的 Python Wheel 包 |
| `castrun-ide-1.0.0.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/v1.0.0/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/v1.0.0/README.zh-CN.md)
