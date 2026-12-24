# Changelog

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
