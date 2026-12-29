<div align="center">

# 卡司工坊 · CastRun

**一条命令，拉起你的全明星 AI 编程班底（自带像素工作室监控）。**

*本地优先、核心零依赖的多 Agent 编程调度与协同编排器（支持 CLI 与 ACP）。*

用统一的 `castrun` 命令行编排 Claude Code、Codex、Cursor、Antigravity、Gemini CLI、CodeBuddy、Qwen、Kimi、OpenCode 及本地自定义插件 —— 内置自动 `git worktree` 隔离、严格只读的跨模型协同（`cast`）、Git Checkpoint 一键回滚、四端联动的实时 **Pixel Office** 像素工作室监控，以及全栈中英双语体验。

[![Release](https://img.shields.io/badge/Release-v1.5.0-111827?logo=github)](https://github.com/netizen7777/castrun/releases/tag/v1.5.0)
[![License](https://img.shields.io/badge/License-Apache_2.0-2563eb.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/Platforms-macOS_%7C_Linux_%7C_Windows-0A7EA4)](pyproject.toml)
[![Core](https://img.shields.io/badge/Core-Zero_Dependencies-16a34a)](pyproject.toml)
[![Protocols](https://img.shields.io/badge/Protocols-CLI_%7C_ACP_%7C_MCP-7c3aed)](castrun/agents.json)

[English](README.md) · **简体中文**

[为什么做 castrun](#为什么做-castrun) · [快速上手](#快速上手) · [3 分钟体验](#3-分钟体验) · [核心能力](#核心能力) · [支持的 Agent](#支持的-agent) · [本地配置与 Skill](#本地配置skill-与个人定制) · [安全与合规](#安全隐私与合规声明)

</div>

<p align="center">
  <img src="docs/assets/pixel-office-console.png" alt="CastRun 实时监控面板与 Pixel Office 像素工作室" width="900" />
</p>

---

## 为什么做 `castrun`？

很多开发者本机同时装了多款 AI 编程 CLI，它们在速度、推理能力、上下文窗口和额度策略上各有长板，但手工混用很快会碰到四个现实痛点：

| 痛点 | `castrun` 的解法 |
| :--- | :--- |
| **多个 Agent 并发改同一个仓库互相打架** | 单写任务走 `direct` 模式并带跨进程写入锁与任务前 Git Checkpoint；同一仓库并发 ≥2 个写任务时自动升级为独立 `git worktree` 分支，并支持 CoW 零拷贝依赖引导与 `.env` 过滤同步。 |
| **想找第二个模型审代码或出方案，又怕它乱改文件** | `cast` 内置 6 个严格只读场景（`plan` / `check` / `review` / `ask` / `scout` / `blast-radius`）、多席并发会诊（`--panel`）与用完即焚的沙箱红军场景（`interrogate`），由 ACP 写拦截、`fs_guard` 快照与严格沙箱隔离多重兜底。 |
| **后台跑任务像黑盒，改坏了难撤回** | 内置工具链探测（`probe`）、验收预检硬门禁、开跑前强制 `preview`、Worker 交互提问（`needs_input` / `reply`）、四端实时监控与 Diff 审阅、全局急停（`pause`）、一键 `rollback` 及跨 Run 失败聚类诊断（`audit --runs`）。 |
| **额度耗尽、工具碎片化、厂商锁定** | 亚秒级零启动探测本机可用工具（`discover`）；纯标准库 ACP（JSON-RPC 2.0 over stdio）覆盖 14 个内置适配器；支持额度感知路由、冷却期显式约束与本地 Python 插件扩展。 |

---

## 快速上手

官方 `v1.5.0` GitHub Release 产物已预含监控面板 UI、离线 `katex.js` / `mermaid.js` 懒加载包、顶栏胶囊守护进程、IDE 扩展（`.vsix`）及跨平台安装脚本 —— **无需 `git clone`，无需 Node.js 或 pnpm**，仅需 **Python 3.11+** 即可在 macOS、Linux、Windows 上开箱即用。

### 方式一：让你的 AI 编程工具帮你安装（推荐）

把下面这段提示词直接发给 Claude Code、Cursor、Antigravity、Codex 或 CodeBuddy：

```text
帮我在本机通过官方 GitHub Release 免编译安装并初始化 castrun（https://github.com/netizen7777/castrun）：
1. 不要 `git clone`，也不需要 Node.js / pnpm；确认本机有 Python 3.11+ 后，根据操作系统运行官方一键安装脚本：
   - macOS / Linux：`curl -fsSL https://github.com/netizen7777/castrun/releases/latest/download/install.sh | bash`
   - Windows (PowerShell)：`irm https://github.com/netizen7777/castrun/releases/latest/download/install.ps1 | iex`
   （离线环境或已有本地压缩包时传 `--archive <文件>` / `-Archive <文件>`；仅需零依赖核心模式可加 `--core-only` / `-CoreOnly`。）
2. 运行 `castrun init`，先用 `castrun self sync-skills --dry-run` 预览 Skill 同步方案，经我确认后再执行同步。
3. 运行 `castrun discover`，把探测到的可用 Agent 清单以及启动 `castrun console --open` 的命令汇报给我，不要改动我现有的任何业务仓库。
```

### 方式二：一行命令安装（macOS / Linux / Windows）

安装脚本会自动探测 Python 3.11+、从 GitHub Releases（或自定义镜像基址）下载归档并校验 `SHA256SUMS.txt`，随后将不可变运行时部署至 `~/.castrun/runtime/current`：

```bash
# macOS / Linux（默认安装 CLI 入口到 ~/.local/bin）
curl -fsSL https://github.com/netizen7777/castrun/releases/latest/download/install.sh | bash
```

```powershell
# Windows PowerShell 5.1+ / 7+（默认安装 CLI 入口到 %LOCALAPPDATA%\castrun\bin）
irm https://github.com/netizen7777/castrun/releases/latest/download/install.ps1 | iex
```

交互式终端下会依次引导确认：可选依赖（MCP Server 与 Web 控制台）、`config.json` 初始化、跨客户端 Skill 同步及 IDE 扩展安装。

<details>
<summary><strong>安装参数、离线归档解包与直接安装 <code>.whl</code></strong></summary>

#### 常用脚本化 / 定制安装参数

| 选项（Bash / PowerShell） | 说明 |
| :--- | :--- |
| `--core-only` / `-CoreOnly` | 零依赖纯标准库模式（完全离线，不联网安装 MCP / Console 可选依赖） |
| `--pip-index <镜像源>` / `-PipIndex <镜像源>` | 安装可选依赖时使用的自定义 pip / uv 镜像源 URL |
| `--non-interactive` / `-NonInteractive` | 禁用交互式提问（适合 CI 与自动化脚本） |
| `--init` / `-Init` | 安装后自动初始化默认 `~/.castrun/config.json` |
| `--sync-skills [csv]` / `-SyncSkills <csv>` | 安装后同步 `castrun` Skill（可选逗号分隔客户端列表） |
| `--install-ide <target>` / `-InstallIde <target>` | 安装内置 IDE 扩展（`antigravity\|cursor\|code\|codebuddy\|all`） |
| `--lang <zh-CN\|en>` / `-Lang <zh-CN\|en>` | 指定安装脚本输出语言（默认自动检测系统语言） |
| `--archive <文件>` / `-Archive <文件>` | 从本地 `.tar.gz` 或 `.zip` Release 压缩包离线安装 |
| `CASTRUN_RELEASE_BASE_URL` | 环境变量覆盖 Release 下载镜像基址（也可用 `--release-base-url` / `-ReleaseBaseUrl`） |

```bash
# 示例：非交互安装 + 国内 PyPI 源 + 自动初始化与同步 Skill
curl -fsSL https://github.com/netizen7777/castrun/releases/latest/download/install.sh \
  | bash -s -- --non-interactive --pip-index https://pypi.tuna.tsinghua.edu.cn/simple --init --sync-skills
```

#### 离线归档解包安装

```bash
# macOS / Linux（建议先对照同版本 SHA256SUMS.txt 核验）
tar -xzf castrun-v1.5.0.tar.gz && cd castrun-v1.5.0 && ./install.sh
```

```powershell
# Windows PowerShell
Expand-Archive .\castrun-v1.5.0.zip -DestinationPath .
cd .\castrun-v1.5.0 && .\install.ps1
```

#### 直接安装预含监控前端与双语包的 `.whl`

```bash
# 使用 pip 安装全部可选依赖（MCP Server + Web 控制台）；纯零依赖 CLI 可去掉 [all]
pip install "https://github.com/netizen7777/castrun/releases/download/v1.5.0/castrun-1.5.0-py3-none-any.whl[all]"

# 或使用 uv tool 全局隔离安装
uv tool install "https://github.com/netizen7777/castrun/releases/download/v1.5.0/castrun-1.5.0-py3-none-any.whl[all]"
```

</details>

<details>
<summary><strong>生命周期管理：升级、回滚、补装 Skill / IDE 扩展与卸载</strong></summary>

```bash
castrun --version                                     # 查看当前版本

castrun self update                                   # 升级到最新 GitHub Release
castrun self update --version v1.5.0                  # 切换到指定 Release 版本
castrun self list                                     # 查看已安装的不可变运行时快照
castrun self rollback [release_id]                    # 原子回滚至上一版或指定快照

castrun self sync-skills --dry-run                    # 预览跨客户端 Skill 同步
castrun self sync-skills --clients antigravity,cursor,claude,codex,codebuddy

castrun self install-ide --target antigravity         # antigravity | cursor | code | codebuddy | all

castrun self uninstall --dry-run                      # 预览卸载（默认保留配置与历史记录）
castrun self uninstall                                # 仅卸载运行时与 CLI 入口
castrun self uninstall --purge                        # 彻底清除 ~/.castrun 配置与运行历史
```

</details>

---

## 3 分钟体验

### 1. 初始化配置、同步 Skill 并探测本机 Agent

```bash
castrun init                           # 初始化 ~/.castrun/config.json（已有配置不会覆盖）
castrun self sync-skills --dry-run     # 预览同步到 Antigravity/Cursor/Claude/Codex/CodeBuddy 的软链
castrun self sync-skills               # 安装真源至 ~/.agents/skills/castrun 并自动链接各客户端
castrun discover                       # 亚秒级零启动探测本机可用 CLI / ACP 工具
castrun discover --all                 # 查看全部 14 个内置适配器与默认登录方式
castrun doctor                         # 全栈只读环境诊断（运行环境、CoW、代理、Agent 与多端版本一致性）
```

### 2. 先试一次零风险的跨模型审校、多席会诊或沙箱红军（`cast`）

只读场景由协议层与文件系统层双重兜底；高风险改动还可启用 `interrogate`，在用完即焚的独立临时 worktree 沙箱里实跑复现脚本，绝不污染主工作区：

```bash
# 让另一个模型审查当前未提交改动（自动采集 diff）
castrun cast review . --diff

# 拉起多席并发会诊（自动 2 席异构，或单主力双视角盲跑兜底）
castrun cast review . --diff --panel

# 独立盲出一份技术方案（不受当前上下文锚定）
castrun cast plan . "设计一套可靠的缓存失效策略"

# 在用完即焚的独立沙箱中实跑边界复现测试（产物落盘 sandbox.patch）
castrun cast interrogate . "针对当前未提交改动实跑边界拷问与异常路径复现"

# 在同一 Worker 会话里追问（受场景 max_rounds 轮次上限保护）
castrun cast check . "核查优雅停机时的竞态边界" --resume <run_id>
```

### 3. 工程级探测、拆解、预演、派发、问答与复盘

```bash
# 可选：零依赖探测仓库真实的 Python / Node / Go / Rust 工具链
castrun probe /path/to/repo

# 阶段 1：只读需求拆解（产物写入仓库外的 ~/.castrun/plans/...，不污染 git status）
castrun plan /path/to/repo "实现登录页短信验证码倒计时"

# 开跑前预演路由表、隔离模式、模型档位与验收预检硬门禁
castrun preview ~/.castrun/plans/<ws_key>/<date>-<slug>/plan-exec.json --refresh-quota

# 派发执行 DAG（长任务推荐 --detach 后台运行）
castrun run ~/.castrun/plans/<ws_key>/<date>-<slug>/plan-exec.json --detach

# 实时盯盘、回复阻塞提问（needs_input）、审阅 Diff、零成本原地复验或一键回滚
castrun watch <run_id>
castrun reply <run_id> <task_id> --option <id>
castrun inspect <run_id>
castrun verify <run_id> <task_id> --cmd "pytest -q" --update-plan
castrun rollback <run_id>
castrun audit --runs --days 14         # 跨 Run 失败模式聚类与分层防线诊断
```

### 4. 打开实时监控面板、像素工作室与顶栏胶囊

```bash
# 启动纯本机回环 Web 控制台（http://127.0.0.1:28891/）
castrun console --open

# 可选：启动零依赖 Electron 顶栏胶囊守护进程（需要 Node.js 18+）
castrun overlay start
castrun overlay status
```

---

## 整体架构

```mermaid
flowchart LR
    Host["主控入口 (终端 / Cursor / Antigravity / Claude / Codex / CodeBuddy)"] --> Entry["CLI / MCP Server / IDE Bridge"]
    Entry --> Engine["调度引擎 (DAG 依赖、6 角色、额度路由、Worktree 隔离、Checkpoint)"]
    Engine --> Guards["安全护栏 (fs_guard 只读审计、防递归熔断、pause_writes 急停、Secret Shield)"]
    Guards --> CLI["原生 CLI 适配器 (Antigravity、Cursor、Claude、Codex)"]
    Guards --> ACP["纯标准库 ACP 适配器 (CodeBuddy、Gemini CLI、Qwen、Kimi、OpenCode...)"]
    Guards --> Plugin["本地自定义 Runner 插件 (~/.castrun/runners/)"]
    Engine --> Store["按来源隔离存储 (~/.castrun/runs & plans)"]
    Store --> UI["统一监控面板与 Pixel Office (Web 控制台 / IDE 扩展 / MCP App / 顶栏胶囊)"]
```

---

## 核心能力

### 1. 轻量跨模型协同与沙箱红军（`cast`）

内置 7 个协同场景真源位于 [`castrun/scenes/`](castrun/scenes/)，可在 `~/.castrun/scenes/<id>.md` 覆写或新增自定义场景：

| 场景 | 权限模式 | 用途 | 默认采集 Diff |
| :--- | :---: | :--- | :---: |
| `plan` | `read` | 独立盲出方案，避免锚定偏差 | 否 |
| `check` | `read` | 顾问挑刺，对现有方案或文档做反向审视 | 否 |
| `review` | `read` | 审查未提交改动或相对基线改动（`--diff [BASE]`） | 是 |
| `ask` | `read` | 基于代码库的聚焦技术问答 | 否 |
| `scout` | `read` | 只读代码摸底，输出 ≤3 KB 调研摘要 | 否 |
| `blast-radius` | `read` | 评估跨边界爆炸半径与安全核心前提（带 L1–L5 证据层级标注） | 是 |
| `interrogate` | `sandbox` | 用完即焚的独立 Git worktree 沙箱红军：实跑复现脚本并采集 `sandbox.patch` | 否 |

* **多席并发会诊（`--panel`）**：支持 `--panel`（严守赛道隔离与模型家族边界的三层自动组盘）、`--panel lenses`（单主力双视角盲跑）或显式指定 2–4 席 `worker[:model][#lens]` 与 `cast_panels` 预设，支持单次 diff 采集、`reply.md` 落盘与 `partial` 容错。
* **用完即焚沙箱红军（`interrogate`）**：自动把主工作区未提交改动镜像至独立临时 worktree 并启用严格沙箱引导（阻断 `.env*` 泄漏、宿主机 `node_modules` 符号链接写穿与未授权 `setup_cmd`），采集脱敏 `sandbox.patch` 后自动强删临时 worktree 与分支，保证主仓零改动。
* **冷却期不静默换人**：目标或首选成员触发限流冷却时，默认直接报错阻断并给出备选建议，绝不偷偷换成其它模型（需显式 `--to <worker>` 或 `--force`）。
* **持久化偏好**：通过 `castrun cast set <scene> --prefer cursor,antigravity --effort high` 按场景记住路由偏好。

### 2. 工程级 DAG 编排与动态隔离

* **多工作区与多仓库原生支持**：解析 `.code-workspace`（支持 JSONC 与相对路径如 `../shared-ui/...`），显式区分 `write_repos`（可写）与 `read_repos`（只读挂载 + 事后防越界审计）。
* **工具链探测、验收预检硬门禁与零成本复验**：`castrun probe <workspace>` 零依赖探测真实的 Python / Node.js / Go / Rust 环境并注入 `castrun plan`；`preview` / `run` / `resume-run` 遇到缺失命令或无效验收路径时以退出码 `2` 硬拦截；支持 `castrun verify` 原地修正验收命令并零成本复验，无需重跑 Worker。
* **两段式需求拆解（`castrun plan`）**：阶段 1 只读分析目标仓库，将 `overview.md`、`task-NN-<id>.md` 与 `plan-exec.json` 落盘到仓库外的 `~/.castrun/plans/...`，保持工作区 `git status` 干净，直到你确认预演后再启动阶段 2。
* **动态隔离升级与 CoW 零拷贝克隆**：单写默认走 `direct` 并加跨进程写入锁与 Git Checkpoint；同一仓库并发 ≥2 个写任务时自动升级为独立 `git worktree` 分支，支持 CoW 零拷贝依赖克隆（macOS APFS `clonefile` / Linux `reflink`，兼容 monorepo）与脱敏过滤后的 `.env` 同步。
* **Worker 交互式提问决策闭环（`needs_input` / `castrun-ask`）**：Worker（以及只读 `castrun cast --allow-ask`）遇到关键阻塞时可暂停并弹出结构化提问单而非自行瞎猜，可通过 `castrun reply`、监控面板、顶栏胶囊或 MCP `reply_task` 回复（内置禁止 Agent 代答红线）。
* **执行加固、严格会话断链与 Token / 归档治理**：内置 Worker 连续失败 2 次熔断与 `castrun-report` Diff 交叉核验、模型能力驱动的 `effort` 自动钳制、`resume --escalate` / `--fresh` 或切换模型时的严格会话断链、前缀缓存友好型 `shared_context` 组装、Run 级 Token 用量归一化汇总，以及 `castrun archive` 历史归档与保留策略。
* **6 大内置角色预设**（优先级：`任务单显式字段 > role 预设 > track 赛道默认`）：

| 角色 ID | 中文名 | 默认档位 | 只读 | 职责 |
| :--- | :--- | :---: | :---: | :--- |
| `scout` | 代码摸底员 | `fast` | 是 | 只读翻源码、理调用链、输出 ≤3 KB 调研摘要 |
| `planner` | 技术架构师 | `balanced` | 是* | 阶段 1 需求分析与任务拆解（`planner` 赛道） |
| `builder` | 一线搬砖侠 | `fast` | 否 | 常规模块开发、页面样式、单测落地 |
| `qa` | 找茬测开 | `fast` | 否 | 浏览器 E2E 与回归测试（`resource_locks: ["browser"]`） |
| `chief` | 救火大队长 | `strong` | 否 | 高难攻关、复杂重构、疑难 Bug 排障（`hard` 赛道） |
| `reviewer` | 终审主程 | `balanced` | 是 | 只读 Code Review、口径复核、改动风险排查 |

<sub>*阶段 1 `planner` 仅向外部 `out_dir` 写拆解文档，所有目标业务仓库均保持只读审计。</sub>

### 3. 实时监控、Pixel Office 与顶栏胶囊

同一份 TypeScript 前端代码（[`ui/`](ui/)）驱动四端实时监控体验，并以 `~/.castrun/monitor.json` 作为唯一配置真源实时热同步：

* **独立本机 Web 控制台**：`castrun console --open` —— 严格绑定 `127.0.0.1`，内置 `Host`/`Origin` 校验、写接口 `X-CSRF-Token` 防护、实时 SSE 推送、`needs_input` 交互决策卡片、历史归档抽屉、三端版本漂移诊断（Runtime / UI / IDE 扩展）、零 JS 首字节启动动画，以及 `katex.js` / `mermaid.js` 离线按需懒加载。
* **IDE 编辑器页签扩展**：[`ide-extension/`](ide-extension/) —— 在 VS Code / Cursor / Antigravity / CodeBuddy 编辑器内直接打开完整监控页签，支持 URI 精准跳转、按目标工作区定向创建验收会话与底部状态栏静默计数。
* **MCP App 与宿主插件**：[`castrun/mcp_server.py`](castrun/mcp_server.py) 通过 stdio MCP 暴露 `open_monitor`、`list_runs`、`get_run_status`、`inspect_run` 与 `reply_task`；独立的 CodeBuddy 插件位于 [`codebuddy-plugin/`](codebuddy-plugin/)。
* **顶栏胶囊悬浮监控（Topbar Capsule）**：[`overlay/`](overlay/)（`castrun overlay start|stop|status|authorize-host`）—— 零依赖 Node.js CDP 守护进程，内置四道防误挂载防线，免改 `app.asar` 通过 Shadow DOM 向 Antigravity / Cursor / CodeBuddy / VS Code 顶栏注入三层渐进式胶囊（微进度条药丸、全 5 态三段式悬停卡片，以及带 368×112 像素工作室微舞台、就地回复与跨宿主失败已读同步的点击浮层）。
* **全栈中英双语（`zh-CN` / `en`）**：内置统一设置抽屉与 `castrun lang [auto|zh-CN|en]`（支持 `--lang` / `CASTRUN_LANG`），点击顶栏 `中` / `EN` 即可无刷新热切换，覆盖 Python CLI、监控面板、顶栏胶囊、IDE 扩展与跨平台安装脚本。

<p align="center">
  <img src="docs/assets/pixel-office-diff.png" alt="CastRun 实时监控面板 — 语法高亮 Diff 与多 Agent 审阅视图" width="900" />
</p>

### 4. 安全护栏与可恢复机制

* **只读事后核验（`fs_guard`）**：所有只读任务与 `cast` 协作在执行前后自动采集 Git 与文件元数据快照并比对，一旦发现越界改动立刻告警阻断。
* **ACP 写权限拦截**：只读模式下 `AcpRunner` 拦截 `session/request_permission` 中的写/执行类工具请求（`edit` / `write` / `delete` / `execute` / `shell` / `command`）并返回 `cancelled`。
* **进程级防递归熔断**：子进程统一注入 `CASTRUN_SUBAGENT=1` 与 `CASTRUN_WORKER=1`，Worker 内部再次调用 `run` / `cast` / `scout` / `plan` / `resume` / `resume-run` 会立即拒绝并返回退出码 `5`。
* **Git Checkpoint、写入锁与全局急停**：`direct` 模式写任务自动获取跨进程仓库写入锁（可通过 `--allow-concurrent` 放行）并保存任务前检查点，支持 `castrun rollback <run_id> [--task <id>] [--repo <name>]` 一键还原；支持 `castrun pause` / `unpause` 全局暂停所有写任务。
* **跨 Run 失败审计与环境自检**：`castrun audit --runs` 将历史 Run 的高频失败模式脱敏聚类并输出分层防线建议；`castrun doctor [--live]` 一键核验运行环境、CoW 能力、代理配置与多端版本一致性。
* **Secret Shield 自动脱敏**：在 Web 控制台、MCP Server 与 IDE Bridge 输出链路自动识别并脱敏 API Key、私钥、Bearer Token 与敏感字段。
* **多主脑 Origin 隔离**：不同宿主客户端的运行记录与计划按 `--origin` 分桶存放，互不干扰。

---

## 支持的 Agent

内置工具注册表位于 [`castrun/agents.json`](castrun/agents.json)，可在 `~/.castrun/agents.json` 中浅合并覆写或新增。

| Agent ID | 工具名称 | 协议 | 启动命令 / 二进制 | 默认登录方式 |
| :--- | :--- | :---: | :--- | :--- |
| `antigravity` | Antigravity | 原生 CLI | `agy` | `castrun quota login` |
| `cursor` | Cursor Agent | 原生 CLI | `agent` | `agent login` |
| `claude` | Claude Code | 原生 CLI | `claude` | `claude login` |
| `codex` | OpenAI Codex | 原生 CLI | `codex` | `codex login` |
| `codebuddy` | CodeBuddy | ACP (stdio) | `codebuddy --acp` | `codebuddy login` |
| `gemini-cli` | Gemini CLI | ACP (stdio) | `gemini --acp` | `gemini` (OAuth / `GEMINI_API_KEY`) |
| `grok` | Grok CLI | ACP (stdio) | `grok agent stdio` | `grok login` / `XAI_API_KEY` |
| `opencode` | OpenCode | ACP (stdio) | `opencode acp` | `opencode auth login` |
| `hermes` | Hermes | ACP (stdio) | `hermes acp` | `hermes login` |
| `pi` | Pi | ACP (stdio) | `pi-acp` | `pi /login` |
| `dsh` | DSH | ACP (stdio) | `dsh --profile acp` | `dsh login` |
| `qwen` | Qwen Code | ACP (stdio) | `qwen --acp` | `qwen /auth` |
| `kimi` | Kimi CLI | ACP (stdio) | `kimi acp` | `kimi login` |
| `minimax` | MiniMax | ACP (stdio) | `mcode acp` | `mcode login` / `MINIMAX_API_KEY` |

### 本地自定义 Runner 插件

如需接入非 ACP 协议的自定义工具，只需将继承 `BaseRunner`（或提供 `RUNNER` / `create_runner()`）的 Python 脚本放入 `~/.castrun/runners/<worker_id>.py`，或在 `~/.castrun/agents.json` 中显式注册，无需改动主仓源码：

```json
{
  "my-custom-agent": {
    "name": "My Custom Agent",
    "transport": "plugin",
    "binary": "my-agent-cli",
    "runner": "~/.castrun/runners/my_custom_agent.py:MyCustomRunner",
    "default_tracks": ["default"]
  }
}
```

---

## 本地配置、Skill 与个人定制

所有个人配置、规则与扩展均保存在 `~/.castrun/` 与 `~/.agents/skills/` 中，与不可变运行时快照彻底解耦 —— 以后执行 `castrun self update` 升级版本不会覆盖你的任何本地定制。

### 1. 初始化与定制本地配置

```bash
# 生成默认全局配置（~/.castrun/config.json）
castrun init

# 可选：为指定宿主客户端生成独立覆盖配置（~/.castrun/configs/cursor.json）
castrun init --origin cursor

# 可选：持久化设置 CLI 与监控面板语言（auto | zh-CN | en）
castrun lang zh-CN
```

`~/.castrun/config.json` 最常用的自定义片段（完整字段见 [`config.example.json`](config.example.json)）：

```json
{
  "workspaces": {
    "my-app": { "path": "/Users/demo/Projects/my-app", "track": "default" }
  },
  "tracks": {
    "restricted": {
      "isolated": true,
      "preferred_workers": ["claude"],
      "allow_auto_escalate": false,
      "default_profile": "fast"
    }
  },
  "path_rules": [
    { "match": "~/Work/restricted/**", "track": "restricted" },
    { "match": "~/Projects/**", "track": "default" }
  ]
}
```

如需针对单个仓库定制默认赛道或验收命令，可在仓库根目录放置可选的 `<repo>/.castrun.json`：

```json
{
  "track": "default",
  "verify_cmd": "pytest -q",
  "bootstrap_strategy": "auto"
}
```

> **安全说明**：为防止不可信仓库自动执行宿主机命令，`<repo>/.castrun.json` 中定义的 Shell 钩子（`setup_cmd` / `verify_cmd`）**默认不执行**，需在运行时显式传入 `--trust-repo-hooks`（或通过哈希固定信任该仓库配置）；且在 `read_only: true` 只读任务或全局写暂停（`pause_writes`）开启时严禁执行。

### 2. 同步客户端 Skill 与添加个人规则

**一键把内置 `castrun` Skill 同步到本机 AI 客户端**（写入真源 `~/.agents/skills/castrun`，并自动软链到各客户端的 skills 目录，让 AI 对话里直接识别 `castrun` 调度能力）：

```bash
# 先预览将要创建的链接（不修改磁盘）
castrun self sync-skills --dry-run

# 同步到全部支持的客户端，或指定部分客户端
castrun self sync-skills
castrun self sync-skills --clients antigravity,cursor,claude,codex,codebuddy
```

> 源码开发模式可直接运行 `./scripts/sync-skills.sh --dry-run` / `./scripts/sync-skills.sh`。

**追加你自己的 Worker 执行纪律（升级不丢失）**：

新建 `~/.castrun/rules/executor.local.md`。每次派发 Worker 时，`castrun` 会自动将其拼接在内置通用执行规则之后 —— 非常适合沉淀你的个人代码规范、测试约定或禁令，无需修改仓库源码：

```markdown
## 本地执行补充纪律

- TypeScript 项目优先使用 `pnpm` 而非 `npm`。
- 任务完成前必须先跑受影响模块的单元测试。
- 禁止对非本地环境执行数据库迁移或破坏性命令。
```

**新增或覆写自定义 `cast` 只读场景**：

在 `~/.castrun/scenes/<scene_id>.md` 放入带 YAML Frontmatter 的 Markdown（例如 `~/.castrun/scenes/sec-review.md`），即可直接通过 `castrun cast sec-review . --diff` 调用：

```markdown
---
name: 安全审校
say: 专项排查鉴权、输入校验与密钥泄露风险
access: read
effort: high
max_rounds: 1
prefer: claude antigravity
diff: true
---
你是一名安全审计专家（严格只读模式，严禁修改文件）。
重点检查越权绕过、注入点、密钥硬编码与边界校验缺失。
```

### 3. 配置分层合并总览

| 层级 | 路径 | 作用范围与说明 |
| :--- | :--- | :--- |
| 全局配置 | `~/.castrun/config.json` | 赛道、角色预设、工作区别名、`path_rules`、模型档位、`monitor.scan_external_sessions`（默认 `false`）、可选 `bootstrap.npm_registry` |
| 统一监控配置 | `~/.castrun/monitor.json` | 监控面板、像素工作室、顶栏胶囊、主题与 `appearance.language`，四端实时热同步 |
| 宿主覆盖配置 | `~/.castrun/configs/<origin>.json` | 按宿主客户端隔离的赛道与路由覆盖（如 `antigravity`、`cursor`、`codebuddy`） |
| 本地执行纪律 | `~/.castrun/rules/executor.local.md` | 自动追加到内置规则之后的个人 Worker 补充规范 |
| 本地场景 / Agent / 插件 | `~/.castrun/scenes/`、`agents.json`、`runners/` | 自定义只读 `cast` 场景、Agent 定义覆盖与本地 Python Runner 插件 |
| 单仓库覆盖 | `<repo>/.castrun.json` | 可选单仓 `track`、`bootstrap_strategy`，以及需显式信任（`--trust-repo-hooks`）才执行的 `verify_cmd` / `setup_cmd` |

<details>
<summary><strong>完整命令行速查表</strong></summary>

```bash
# 初始化、版本、语言、发现与诊断
castrun --version
castrun init [--force] [--origin <client>]
castrun lang [auto|zh-CN|en] [--json]
castrun workspaces [--json]
castrun probe <workspace> [--json]
castrun discover [--all] [--json]          # 别名：castrun workers
castrun doctor [workspace] [--live] [--json]
castrun models [--worker <id>] [--live]

# 生命周期管理 (self)
castrun self update [--version v1.5.0] [--archive <file>] [--core-only] [--pip-index <url>] [--release-base-url <url>]
castrun self list [--json]
castrun self rollback [release_id]
castrun self sync-skills [--dry-run] [--clients <csv>] [--home <dir>]
castrun self install-ide [--target antigravity|cursor|code|codebuddy|all] [--vsix <file>]
castrun self uninstall [--dry-run] [--purge] [-y]

# 额度与冷却管理
castrun quota show --refresh
castrun quota set cursor low               # normal | low | exhausted
castrun quota clear
castrun quota login

# 轻量跨模型协同与沙箱红军 (cast)
castrun cast show [--me <worker>] [--cwd <dir>]
castrun cast <plan|check|review|ask|scout|blast-radius|interrogate> <workspace> [prompt_or_file] [--to <worker>] [--panel [lenses|seats]] [--diff [BASE]] [--resume <run_id>] [--allow-ask]
castrun cast set <scene> --prefer <w1,w2> --effort <low|medium|high>
castrun cast reset [scene]

# 工程调度、交互问答、复验与归档恢复
castrun plan <workspace> "<需求描述>" [--dry-run] [--detach]
castrun preview <plan.json> [--refresh-quota] [--probe] [--strict]
castrun run <plan.json> [--detach] [--run-id <id>] [--ignore-preflight] [--allow-concurrent] [--trust-repo-hooks]
castrun list [--limit 20] [--archived]
castrun watch <run_id>
castrun status <run_id>
castrun inspect <run_id> [--task <task_id>]
castrun handoff <run_id>
castrun reply <run_id> [task_id] [answer] [--option <id>] [--answer "..."] [--escalate] [--abort] [--detach]
castrun verify <run_id> <task_id> [--cmd "..."] [--update-plan]
castrun resume <run_id> <task_id> --prompt "..." [--escalate] [--fresh]
castrun resume-run <run_id> [--detach]
castrun merge <run_id>
castrun cleanup <run_id>
castrun rollback <run_id> [--task <id>] [--repo <name>]
castrun archive <scan|run|list|restore|purge> [...]

# 急停控制、本地控制台、顶栏胶囊与审计
castrun pause [--reason "..."]
castrun unpause
castrun console [--port 28891] [--open]
castrun overlay start [--standalone] [--port <port>]
castrun overlay stop
castrun overlay status [--json]
castrun overlay authorize-host <antigravity_desktop|antigravity_ide|cursor|codebuddy|vscode>
castrun audit [conversation_id]
castrun audit --runs [--days 14] [--limit 50] [--workspace <ws>] [--all-origins]
```

</details>

<details>
<summary><strong>跨客户端 Skill 同步、IDE 扩展与 CodeBuddy 插件</strong></summary>

* **跨客户端 Skill 同步**：统一真源位于 [`skills/castrun/SKILL.md`](skills/castrun/SKILL.md) 及 [`skills/castrun/references/`](skills/castrun/references/)，可一键同步至多客户端：
  ```bash
  ./scripts/sync-skills.sh --dry-run
  ./scripts/sync-skills.sh --clients antigravity,cursor,claude,codex,codebuddy
  ```
* **IDE 编辑器扩展**：详见 [`ide-extension/README.md`](ide-extension/README.md)。
* **CodeBuddy 插件**：详见 [`codebuddy-plugin/README.md`](codebuddy-plugin/README.md)。`codebuddy-plugin/bin/mcp-server` 按 `CASTRUN_RUNTIME` → `CASTRUN_REPO` → `${CASTRUN_HOME:-~/.castrun}/runtime/current` → 插件相对路径仓库的顺序解析代码根目录。

</details>

<details>
<summary><strong>开发者模式：源码安装、测试套件、本地运行时与发版</strong></summary>

仅在你需要向 `castrun` 贡献代码、调试监控前端 / 顶栏胶囊或定制构建时使用源码模式：

```bash
git clone https://github.com/netizen7777/castrun.git
cd castrun

python3 -m venv .venv
.venv/bin/pip install -e '.[all]'   # 仅需零依赖 CLI 时可运行 `-e .`

# 构建监控前端与 IDE 扩展（仓库不提交压缩构建产物）
pnpm --dir ui install && pnpm --dir ui run build
pnpm --dir ide-extension install && pnpm --dir ide-extension run build
```

#### 测试与开源卫生守卫

```bash
# Python 全量测试与 Windows cp1252 打包回归测试
.venv/bin/pytest -q
PYTHONIOENCODING=cp1252 .venv/bin/pytest -q tests/test_packaging_and_release.py

# 顶栏胶囊守护进程与注入脚本单测（Node.js 18+）
node --test overlay/test/*.test.mjs

# 监控前端与 IDE 扩展类型检查、单测与生产构建
pnpm --dir ui run typecheck && pnpm --dir ui test && pnpm --dir ui run build
pnpm --dir ide-extension run typecheck && pnpm --dir ide-extension test && pnpm --dir ide-extension run build

# 离线校验 Pixel Office 像素素材与仓库隐私脱敏守卫
node scripts/generate-office-sprites.mjs --verify
.venv/bin/python scripts/check-oss-hygiene.py --all
```

#### 不可变本地运行时发布与开发 Home 隔离

修改调度器本身时可将开发状态隔离在 `~/.castrun-dev`（`CASTRUN_DEV_HOME`），并通过原子切换 `~/.castrun/runtime/current` 发布本机快照，不中断运行中的任务：

```bash
scripts/release-runtime.sh --bootstrap        # 首次初始化 runtime/.venv 与 castrun / castrun-dev 入口
scripts/release-runtime.sh                    # 测试、构建 UI、备份配置、写不可变快照并切换 runtime/current
scripts/release-runtime.sh --list             # 查看已安装快照（* 为 current）
scripts/release-runtime.sh --rollback         # 原子回滚到上一版快照
scripts/release-runtime.sh --install-ide all  # 打包并安装 VSIX 到本机已装 IDE

scripts/dev-home.sh status                    # 查看隔离开发目录 ~/.castrun-dev 状态
scripts/dev-ui-preview.sh                     # 本地预览 monitor.html（默认 127.0.0.1:18765）
```

#### 标准发版流程

详见 [`docs/RELEASING.md`](docs/RELEASING.md)：

```bash
.venv/bin/python scripts/bump-version.py --set X.Y.Z
.venv/bin/python scripts/bump-version.py --check vX.Y.Z
git commit -am "chore: release vX.Y.Z"
git tag vX.Y.Z && git push origin main vX.Y.Z
```

</details>

---

## 安全、隐私与合规声明

* **高权限执行提示**：当任务为可写模式（`read_only: false`）时，内置 Runner 会向本机 CLI 传递非交互自动执行参数（如 `--dangerously-skip-permissions`、`--trust --force`、`--full-auto`），ACP Runner 会自动放行写工具权限请求。请务必在干净的 Git 工作区或 `worktree` 隔离模式下使用，并始终先执行 `castrun preview` 确认边界。详见 [SECURITY.md](SECURITY.md)。
* **本地隐私保护**：扫描本机其他 IDE 会话记录的功能（`external_sessions`）**默认关闭**；仅当你在 `~/.castrun/config.json` 中显式设置 `"monitor": {"scan_external_sessions": true}` 时才会启用。
* **第三方服务条款（ToS）**：本项目仅编排你本机已安装并授权的官方 CLI / ACP 工具，不内置或绕过任何鉴权机制。使用者须自行遵守各 AI 工具与模型提供商的服务条款及配额政策。
* **商标声明**：本项目为独立开源项目，与 Anthropic、OpenAI、Google、Microsoft、Cursor、Tencent、xAI、Alibaba、Moonshot AI、MiniMax 等任何厂商无隶属或官方背书关系。文中提及的所有产品名称与商标均归各自权利人所有。

---

## 致谢与许可证

### 致谢

* **像素工作室素材与视觉灵感**：
  * **[Pixel Agents](https://github.com/pixel-agents-hq/pixel-agents)**（by Pablo De Lucca，MIT License）—— 地板、墙面、地毯、家具、宠物等精选离线像素素材，以及像素办公室的视觉与交互灵感。
  * **[Metro City Character Pack](https://jik-a-4.itch.io/metrocity-free-topdown-character-pack)**（by JIK-A-4，CC0 1.0）—— 用于合成各角色精灵表的换装层基础像素素材。
  * 其余办公场景道具（昼夜窗户、咖啡机、饮水机、零食吧、街机、猫爬架、机柜、便利贴墙、玻璃隔断）、全部内联 SVG 图标以及多 Agent 实时调度与渲染引擎均为本项目原创实现（字体全部使用宿主/系统字体栈与原生 MathML，未捆绑第三方字体或图标库）。
* **开放协议与生态**：
  * **[Agent Client Protocol (ACP)](https://agentclientprotocol.com)** 与 **[Model Context Protocol (MCP)](https://modelcontextprotocol.io)**（含 [`@modelcontextprotocol/ext-apps`](https://github.com/modelcontextprotocol/ext-apps) 与 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)）—— 支撑多 CLI 统一调度与宿主内嵌监控界面。
* **监控前端渲染、控制台与构建工具**：
  * **[marked](https://marked.js.org)**、**[KaTeX](https://katex.org)**、**[Mermaid](https://github.com/mermaid-js/mermaid)**、**[highlight.js](https://highlightjs.org/)**、**[DOMPurify](https://github.com/cure53/DOMPurify)**、**[i18next](https://www.i18next.com/)** 与 **[Zod](https://zod.dev)** —— 支撑离线 Markdown / 公式 / 图表 / 代码高亮 / 多语言 UI 渲染、HTML 净化与数据校验。
  * **[Starlette](https://starlette.dev/)** 与 **[Uvicorn](https://uvicorn.dev/)**（可选本机回环 Web 控制台），以及 **[esbuild](https://github.com/evanw/esbuild)**（监控前端与 IDE 扩展构建打包）。

### 许可证

* 本项目采用 [Apache License 2.0](LICENSE) 开源，版权归属见 [NOTICE](NOTICE)。
* 完整的第三方素材许可文本、前端构建依赖及传递依赖声明详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [`ui/src/office/assets/ASSET-LICENSE.md`](ui/src/office/assets/ASSET-LICENSE.md)。
* 版本演进记录见 [CHANGELOG.md](CHANGELOG.md)。
