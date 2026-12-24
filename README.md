<div align="center">

# CastRun

**One CLI to cast and run your local AI coding crew.**

*Local-first, zero-dependency multi-agent coding orchestrator for CLI & ACP agents.*

Orchestrate Claude Code, Codex, Cursor, Antigravity, Gemini CLI, CodeBuddy, Qwen, Kimi, OpenCode, and custom local plugins from one `castrun` CLI — featuring automatic `git worktree` isolation, strictly read-only cross-model review (`cast`), Git checkpoint rollback, a live **Pixel Office** monitor across 4 surfaces, and full English / Simplified Chinese localization.

[![Release](https://img.shields.io/badge/Release-v1.0.0-111827?logo=github)](https://github.com/netizen7777/castrun/releases/tag/v1.0.0)
[![License](https://img.shields.io/badge/License-Apache_2.0-2563eb.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/Platforms-macOS_%7C_Linux_%7C_Windows-0A7EA4)](pyproject.toml)
[![Core](https://img.shields.io/badge/Core-Zero_Dependencies-16a34a)](pyproject.toml)
[![Protocols](https://img.shields.io/badge/Protocols-CLI_%7C_ACP_%7C_MCP-7c3aed)](castrun/agents.json)

**English** · [简体中文](README.zh-CN.md)

[Why castrun](#why-castrun) · [Quick Start](#quick-start) · [3-Minute Tour](#3-minute-tour) · [Core Capabilities](#core-capabilities) · [Supported Agents](#supported-agents) · [Local Setup & Skills](#local-setup-skills--customization) · [Security](#security-privacy--compliance)

</div>

<p align="center">
  <img src="docs/assets/pixel-office-console-en.png" alt="CastRun Live Monitor & Pixel Office" width="900" />
</p>

---

## Why `castrun`?

Most developers already keep several AI coding CLIs installed — each with different strengths, context windows, and rate limits. Running them ad-hoc quickly hits four practical walls:

| Pain Point | How `castrun` Solves It |
| :--- | :--- |
| **Agents overwrite each other in the same repo** | Single-writer tasks run in `direct` mode with pre-task Git checkpoints; ≥2 concurrent writers targeting the same repo automatically upgrade to isolated `git worktree` branches with dependency & `.env` bootstrapping. |
| **No safe way to get a second opinion** | `cast` runs 5 strictly read-only cross-model scenes (`plan`, `check`, `review`, `ask`, `scout`), enforced by both ACP write-tool interception and `fs_guard` pre/post filesystem audits. |
| **Blind background execution & risky edits** | Mandatory `preview` routing table before execution, live timelines & diffs across Web / IDE / MCP / Topbar Capsule, global emergency stop (`pause`), and one-command direct-mode `rollback`. |
| **Quota exhaustion & vendor lock-in** | Zero-launch local agent discovery (`discover`), pure-stdlib ACP (JSON-RPC 2.0 over stdio) covering 14 built-in adapters, quota-aware routing with explicit cooldown discipline, and local Python runner plugins. |

---

## Quick Start

Official `v1.0.0` GitHub Release artifacts ship with the prebuilt Monitor UI, offline `katex.js` / `mermaid.js` bundles, Topbar Capsule daemon, IDE extension (`.vsix`), and cross-platform installers — **no `git clone`, Node.js, or pnpm required**. Only **Python 3.11+** is needed on macOS, Linux, and Windows.

### Option 1: Ask Your AI Coding Agent to Install It (Recommended)

Paste this prompt into Claude Code, Cursor, Antigravity, Codex, or CodeBuddy:

```text
Install and initialize castrun (https://github.com/netizen7777/castrun) from the official GitHub Release:
1. Do not `git clone`, and do not require Node.js or pnpm. Verify Python 3.11+ is available, then run the official installer for my OS:
   - macOS / Linux: `curl -fsSL https://github.com/netizen7777/castrun/releases/latest/download/install.sh | bash`
   - Windows (PowerShell): `irm https://github.com/netizen7777/castrun/releases/latest/download/install.ps1 | iex`
   (For offline/local archive installs, pass `--archive <file>` / `-Archive <file>`; for zero-dependency core-only mode, pass `--core-only` / `-CoreOnly`.)
2. Run `castrun init`, preview skill syncing with `castrun self sync-skills --dry-run`, and apply it only after my confirmation.
3. Run `castrun discover`, then report the discovered local agents and how to launch `castrun console --open`. Do not modify any of my existing repositories.
```

### Option 2: One-Line Installer (macOS / Linux / Windows)

The installer detects Python 3.11+, downloads the release archive from GitHub Releases (or your custom mirror), verifies `SHA256SUMS.txt`, and deploys an immutable runtime under `~/.castrun/runtime/current`:

```bash
# macOS / Linux (installs CLI entrypoint to ~/.local/bin by default)
curl -fsSL https://github.com/netizen7777/castrun/releases/latest/download/install.sh | bash
```

```powershell
# Windows PowerShell 5.1+ / 7+ (installs CLI entrypoint to %LOCALAPPDATA%\castrun\bin by default)
irm https://github.com/netizen7777/castrun/releases/latest/download/install.ps1 | iex
```

In an interactive terminal, the installer guides you through optional extras (MCP Server & Web Console), `config.json` initialization, cross-client skill sync, and IDE extension installation.

<details>
<summary><strong>Installer Flags, Offline Archive & Direct <code>.whl</code> Installation</strong></summary>

#### Scripted / Custom Installer Flags

| Flag (Bash / PowerShell) | Description |
| :--- | :--- |
| `--core-only` / `-CoreOnly` | Zero-dependency pure-stdlib mode (fully offline; skips optional MCP / Console packages) |
| `--pip-index <url>` / `-PipIndex <url>` | Custom pip / uv mirror index URL for optional extras |
| `--non-interactive` / `-NonInteractive` | Disable interactive prompts (ideal for CI / automation) |
| `--init` / `-Init` | Initialize default `~/.castrun/config.json` after installation |
| `--sync-skills [csv]` / `-SyncSkills <csv>` | Sync the `castrun` skill after install (optional comma-separated client list) |
| `--install-ide <target>` / `-InstallIde <target>` | Install the packaged IDE extension (`antigravity\|cursor\|code\|codebuddy\|all`) |
| `--lang <zh-CN\|en>` / `-Lang <zh-CN\|en>` | Set installer output language (auto-detected from system locale by default) |
| `--archive <file>` / `-Archive <file>` | Install offline from a local `.tar.gz` or `.zip` release archive |
| `CASTRUN_RELEASE_BASE_URL` | Env var to override the release download base URL (or `--release-base-url` / `-ReleaseBaseUrl`) |

```bash
# Example: non-interactive install with custom PyPI mirror, config init, and skill sync
curl -fsSL https://github.com/netizen7777/castrun/releases/latest/download/install.sh \
  | bash -s -- --non-interactive --pip-index https://pypi.tuna.tsinghua.edu.cn/simple --init --sync-skills
```

#### Offline Release Archive

```bash
# macOS / Linux (verify against SHA256SUMS.txt from the same release)
tar -xzf castrun-v1.0.0.tar.gz && cd castrun-v1.0.0 && ./install.sh
```

```powershell
# Windows PowerShell
Expand-Archive .\castrun-v1.0.0.zip -DestinationPath .
cd .\castrun-v1.0.0 && .\install.ps1
```

#### Direct `.whl` Install (Prebuilt Monitor UI & Locales Included)

```bash
# With pip and all optional extras (MCP Server + Web Console); drop [all] for zero-dependency CLI only
pip install "https://github.com/netizen7777/castrun/releases/download/v1.0.0/castrun-1.0.0-py3-none-any.whl[all]"

# Or isolate globally via uv tool
uv tool install "https://github.com/netizen7777/castrun/releases/download/v1.0.0/castrun-1.0.0-py3-none-any.whl[all]"
```

</details>

<details>
<summary><strong>Lifecycle Management: Update, Rollback, Skills, IDE Extension & Uninstall</strong></summary>

```bash
castrun --version                                     # Print current version

castrun self update                                   # Update to latest GitHub Release
castrun self update --version v1.0.0                  # Pin or switch to a specific release
castrun self list                                     # List immutable runtime snapshots
castrun self rollback [release_id]                    # Atomic rollback to previous or specific snapshot

castrun self sync-skills --dry-run                    # Preview cross-client skill sync
castrun self sync-skills --clients antigravity,cursor,claude,codex,codebuddy

castrun self install-ide --target antigravity         # antigravity | cursor | code | codebuddy | all

castrun self uninstall --dry-run                      # Preview uninstall (keeps config & history by default)
castrun self uninstall                                # Remove runtime & entrypoints only
castrun self uninstall --purge                        # Also remove ~/.castrun config & run history
```

</details>

---

## 3-Minute Tour

### 1. Initialize Config, Sync Skills & Discover Local Agents

```bash
castrun init                           # Generate ~/.castrun/config.json (safe if it already exists)
castrun self sync-skills --dry-run     # Preview skill links for Antigravity/Cursor/Claude/Codex/CodeBuddy
castrun self sync-skills               # Install canonical skill into ~/.agents/skills/castrun and link clients
castrun discover                       # Sub-second zero-launch scan of installed CLI/ACP agents
castrun discover --all                 # Show all 14 built-in adapters and login hints
```

### 2. Run a Zero-Risk Read-Only Review (`cast`)

Safe to try immediately on any repository — read-only at both the protocol and filesystem levels:

```bash
# Review uncommitted git changes with another installed agent
castrun cast review . --diff

# Ask for an independent design proposal (blind to your current thread)
castrun cast plan . "Design a resilient cache invalidation strategy"

# Follow up in the same worker session (bounded by scene max_rounds)
castrun cast check . "Verify race conditions during graceful shutdown" --resume <run_id>
```

### 3. Plan, Preview, Run & Roll Back Engineering Tasks

```bash
# Stage 1: Read-only breakdown (writes artifacts outside your repo to ~/.castrun/plans/...)
castrun plan /path/to/repo "Add SMS countdown timer to login flow"

# Preview routing table, isolation mode, model tiers, and warnings before any write
castrun preview ~/.castrun/plans/<ws_key>/<date>-<slug>/plan-exec.json --refresh-quota

# Execute DAG (use --detach for long-running background runs)
castrun run ~/.castrun/plans/<ws_key>/<date>-<slug>/plan-exec.json --detach

# Watch progress, inspect diffs/audits, or roll back direct-mode edits
castrun watch <run_id>
castrun inspect <run_id>
castrun rollback <run_id>
```

### 4. Open the Live Monitor, Pixel Office & Topbar Capsule

```bash
# Launch the loopback Web Console (http://127.0.0.1:28891/)
castrun console --open

# Optional: start the zero-dependency Electron Topbar Capsule daemon (requires Node.js 18+)
castrun overlay start
castrun overlay status
```

---

## Architecture

```mermaid
flowchart LR
    Host["Host Clients (Terminal / Cursor / Antigravity / Claude / Codex / CodeBuddy)"] --> Entry["CLI / MCP Server / IDE Bridge"]
    Entry --> Engine["Dispatcher Engine (DAG, 6 Roles, Quota Router, Worktree, Checkpoints)"]
    Engine --> Guards["Safety Guardrails (fs_guard, Recursion Breaker, pause_writes, Secret Shield)"]
    Guards --> CLI["Native CLI Runners (Antigravity, Cursor, Claude, Codex)"]
    Guards --> ACP["Pure-Stdlib ACP Runner (CodeBuddy, Gemini CLI, Qwen, Kimi, OpenCode...)"]
    Guards --> Plugin["Local Runner Plugins (~/.castrun/runners/)"]
    Engine --> Store["Origin-Isolated Store (~/.castrun/runs & plans)"]
    Store --> UI["Unified Monitor & Pixel Office (Web Console / IDE Extension / MCP App / Topbar Capsule)"]
```

---

## Core Capabilities

### 1. Lightweight Read-Only Collaboration (`cast`)

Built-in scenes live in [`castrun/scenes/`](castrun/scenes/) and can be overridden or extended in `~/.castrun/scenes/<id>.md`:

| Scene | Purpose | Default Diff |
| :--- | :--- | :---: |
| `plan` | Independent blind design proposal | No |
| `check` | Adversarial critique of an existing proposal or file | No |
| `review` | Code review of uncommitted or base-ref changes (`--diff [BASE]`) | Yes |
| `ask` | Focused technical Q&A grounded in the target repository | No |
| `scout` | Read-only codebase reconnaissance (concise ≤3 KB brief) | No |

* **Explicit cooldown discipline**: If a preferred or requested agent is cooling down after a rate limit, `cast` fails fast with suggested alternatives instead of silently swapping models (override explicitly via `--to <worker>` or `--force`).
* **Persistent routing preferences**: Save per-scene preferences with `castrun cast set <scene> --prefer cursor,antigravity --effort high`.

### 2. Engineering DAG Orchestration & Dynamic Isolation

* **Multi-repo `.code-workspace` support**: Parses JSONC workspace files (including relative paths such as `../shared-ui/...`), separating `write_repos` from read-only `read_repos` with post-run audit checks.
* **Two-stage planning (`castrun plan`)**: Stage 1 runs read-only analysis and writes `overview.md`, `task-NN-<id>.md`, and `plan-exec.json` outside your repo (`~/.castrun/plans/...`), keeping `git status` untouched until you preview and run Stage 2.
* **Automatic worktree upgrades**: Single-writer tasks run in `direct` mode with recorded Git checkpoints; ≥2 concurrent tasks targeting the same repo automatically upgrade to isolated `git worktree` branches with dependency and filtered `.env` bootstrapping.
* **6 built-in role presets** (`task field > role preset > track default`):

| Role ID | Default Profile | Read-Only | Purpose |
| :--- | :---: | :---: | :--- |
| `scout` | `fast` | Yes | Codebase exploration & concise research briefs |
| `planner` | `balanced` | Yes* | Stage-1 analysis & task breakdown (`planner` track) |
| `builder` | `fast` | No | Feature implementation, styling, unit tests |
| `qa` | `fast` | No | Browser E2E verification (`resource_locks: ["browser"]`) |
| `chief` | `strong` | No | High-difficulty debugging & complex refactors (`hard` track) |
| `reviewer` | `balanced` | Yes | Read-only code review & risk verification |

<sub>*Stage-1 `planner` writes plan artifacts only to its external `out_dir`; all target business repositories remain strictly read-only audited.</sub>

### 3. Live Monitor, Pixel Office & Topbar Capsule

One shared TypeScript UI ([`ui/`](ui/)) powers four synchronized monitoring surfaces, backed by a single config source (`~/.castrun/monitor.json`):

* **Standalone Local Web Console**: `castrun console --open` — strict loopback (`127.0.0.1`) Starlette/Uvicorn server with `Host`/`Origin` validation, `X-CSRF-Token` write protection, real-time SSE updates, zero-JS first-byte boot splash, and lazy-loaded offline `katex.js` / `mermaid.js` bundles for millisecond-class startup.
* **IDE Editor Tab Extension**: [`ide-extension/`](ide-extension/) — embeds the full monitor directly in an editor tab across VS Code, Cursor, Antigravity, and CodeBuddy, complete with URI deep-linking and an unobtrusive status-bar indicator.
* **MCP App & Host Plugins**: [`castrun/mcp_server.py`](castrun/mcp_server.py) exposes `open_monitor`, `list_runs`, `get_run_status`, and `inspect_run` over stdio MCP; dedicated CodeBuddy package lives in [`codebuddy-plugin/`](codebuddy-plugin/).
* **Topbar Capsule Overlay**: [`overlay/`](overlay/) (`castrun overlay start|stop|status|authorize-host`) — zero-dependency Node.js CDP daemon that injects a Shadow DOM status capsule and hover summary card (with mini Pixel Office agents & quick pause/kill controls) into Antigravity, Cursor, CodeBuddy, and VS Code titlebars without modifying `app.asar`, jumping straight to the native monitor pane on click.
* **Full-Stack Bilingual i18n (`en` / `zh-CN`)**: Unified Settings drawer and `castrun lang [auto|zh-CN|en]` (`--lang`, `CASTRUN_LANG`) with instant zero-reload topbar switching (`EN` / `中`) across the Python CLI, Monitor UI, Topbar Capsule, IDE Extension, and cross-platform installers.

<p align="center">
  <img src="docs/assets/pixel-office-diff-en.png" alt="CastRun Live Monitor — Syntax-Highlighted Diff & Multi-Agent Audit View" width="900" />
</p>

### 4. Safety Guardrails & Recovery

* **Read-only filesystem audit (`fs_guard`)**: Captures pre/post Git and file metadata snapshots on every read-only and `cast` run, flagging any unexpected modification.
* **ACP permission interception**: In read-only mode, `AcpRunner` intercepts `session/request_permission` write/execute tool calls (`edit`, `write`, `delete`, `execute`, `shell`, `command`) and returns `cancelled`.
* **Process-level recursion breaker**: Child workers receive `CASTRUN_SUBAGENT=1` and `CASTRUN_WORKER=1`; nested invocations of `run`/`cast`/`scout`/`plan`/`resume`/`resume-run` fail immediately with exit code `5`.
* **Git checkpoints & emergency stop**: Direct-mode writes record pre-task checkpoints (`castrun rollback <run_id> [--task <id>] [--repo <name>]`), and `castrun pause` / `unpause` toggles a global write kill switch.
* **Secret Shield**: Automatically redacts API keys, private keys, bearer tokens, and sensitive fields across the Web Console, MCP Server, and IDE bridge.
* **Origin isolation**: Runs and plans are bucketed per host client (`--origin antigravity|cursor|codebuddy|...`) so multiple orchestrators never mix histories.

---

## Supported Agents

Built-in definitions live in [`castrun/agents.json`](castrun/agents.json). Override or extend them in `~/.castrun/agents.json`.

| Agent ID | Tool | Transport | Binary / Invocation | Default Login Hint |
| :--- | :--- | :---: | :--- | :--- |
| `antigravity` | Antigravity | Native CLI | `agy` | `castrun quota login` |
| `cursor` | Cursor Agent | Native CLI | `agent` | `agent login` |
| `claude` | Claude Code | Native CLI | `claude` | `claude login` |
| `codex` | OpenAI Codex | Native CLI | `codex` | `codex login` |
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

### Local Custom Runner Plugins

Need a custom non-ACP adapter? Drop a Python module defining a `BaseRunner` subclass (or `RUNNER` / `create_runner()`) into `~/.castrun/runners/<worker_id>.py`, or register it explicitly in `~/.castrun/agents.json`:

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

## Local Setup, Skills & Customization

All personal preferences live under `~/.castrun/` and `~/.agents/skills/` — completely outside the runtime snapshot, so `castrun self update` never overwrites your setup.

### 1. Initialize & Customize Local Config

```bash
# Create default global config (~/.castrun/config.json)
castrun init

# Optional: create a host-specific override (~/.castrun/configs/cursor.json)
castrun init --origin cursor

# Optional: set CLI & Monitor language (auto | zh-CN | en)
castrun lang en
```

Common customizations in `~/.castrun/config.json` (full schema in [`config.example.json`](config.example.json)):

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

For per-repository overrides (such as default test command or track), add an optional `<repo>/.castrun.json`:

```json
{
  "track": "default",
  "verify_cmd": "pytest -q",
  "bootstrap_strategy": "auto"
}
```

> **Security note**: To prevent untrusted repositories from executing arbitrary commands, shell hooks defined in `<repo>/.castrun.json` (`setup_cmd` / `verify_cmd`) are **skipped by default** unless you explicitly pass `--trust-repo-hooks` (or pin the repo's `.castrun.json` hash). They never run on `read_only: true` tasks or while `pause_writes` is enabled.

### 2. Sync Client Skills & Add Personal Rules

**Sync the built-in `castrun` skill to your AI clients** (installs the canonical copy at `~/.agents/skills/castrun` and symlinks it into each client's skills folder):

```bash
# Preview changes first
castrun self sync-skills --dry-run

# Sync to all supported clients, or pick specific ones
castrun self sync-skills
castrun self sync-skills --clients antigravity,cursor,claude,codex,codebuddy
```

> Source-checkout developers can run `./scripts/sync-skills.sh --dry-run` / `./scripts/sync-skills.sh` directly.

**Append your own worker execution discipline (upgrade-safe)**:

Create `~/.castrun/rules/executor.local.md`. `castrun` automatically appends it after the built-in generic rules whenever dispatching workers — ideal for personal coding conventions, lint/test commands, or forbidden shell actions:

```markdown
## Local Worker Rules

- Prefer `pnpm` over `npm` in TypeScript repositories.
- Run targeted unit tests before reporting a task complete.
- Never run database migrations against non-local environments.
```

**Add or override custom `cast` scenes**:

Drop a Markdown file with YAML frontmatter into `~/.castrun/scenes/<scene_id>.md` (for example `~/.castrun/scenes/sec-review.md`), then invoke it via `castrun cast sec-review . --diff`:

```markdown
---
name: Security Review
say: Audit auth, input validation, and secret handling
access: read
effort: high
max_rounds: 1
prefer: claude antigravity
diff: true
---
You are a security reviewer operating in strict read-only mode.
Focus on auth bypasses, injection sinks, secret leaks, and missing bounds checks.
```

### 3. Configuration Layering Overview

| Layer | Path | Scope & Purpose |
| :--- | :--- | :--- |
| Global config | `~/.castrun/config.json` | Tracks, roles, workspaces, `path_rules`, model tiers, `monitor.scan_external_sessions` (default `false`), optional `bootstrap.npm_registry` |
| Unified monitor config | `~/.castrun/monitor.json` | Monitor UI, Pixel Office, Topbar Capsule, theme & `appearance.language` synced live across all 4 surfaces |
| Host override | `~/.castrun/configs/<origin>.json` | Per-host-client track/routing overrides (e.g., `antigravity`, `cursor`, `codebuddy`) |
| Local worker rules | `~/.castrun/rules/executor.local.md` | Personal worker instructions appended automatically to built-in rules |
| Local scenes / agents / plugins | `~/.castrun/scenes/`, `agents.json`, `runners/` | Custom read-only `cast` scenes, agent overrides, and local Python runners |
| Repo override | `<repo>/.castrun.json` | Optional per-repo `track`, `bootstrap_strategy`, and opt-in (`--trust-repo-hooks`) `verify_cmd` / `setup_cmd` |

<details>
<summary><strong>Full CLI Command Cheatsheet</strong></summary>

```bash
# Setup, version, language & discovery
castrun --version
castrun init [--force] [--origin <client>]
castrun lang [auto|zh-CN|en] [--json]
castrun workspaces [--json]
castrun discover [--all] [--json]          # alias: castrun workers
castrun models [--worker <id>] [--live]

# Lifecycle management (self)
castrun self update [--version v1.0.0] [--archive <file>] [--core-only] [--pip-index <url>] [--release-base-url <url>]
castrun self list [--json]
castrun self rollback [release_id]
castrun self sync-skills [--dry-run] [--clients <csv>] [--home <dir>]
castrun self install-ide [--target antigravity|cursor|code|codebuddy|all] [--vsix <file>]
castrun self uninstall [--dry-run] [--purge] [-y]

# Quota management
castrun quota show --refresh
castrun quota set cursor low               # normal | low | exhausted
castrun quota clear
castrun quota login

# Lightweight read-only collaboration (cast)
castrun cast show [--me <worker>] [--cwd <dir>]
castrun cast <plan|check|review|ask|scout> <workspace> [prompt_or_file] [--to <worker>] [--diff [BASE]] [--resume <run_id>]
castrun cast set <scene> --prefer <w1,w2> --effort <low|medium|high>
castrun cast reset [scene]

# Engineering DAG execution & recovery
castrun plan <workspace> "<requirement>" [--dry-run] [--detach]
castrun preview <plan.json> [--refresh-quota] [--strict]
castrun run <plan.json> [--detach] [--run-id <id>]
castrun list [--limit 20]
castrun watch <run_id>
castrun status <run_id>
castrun inspect <run_id> [--task <task_id>]
castrun handoff <run_id>
castrun resume <run_id> <task_id> --prompt "..." [--escalate]
castrun resume-run <run_id> [--detach]
castrun merge <run_id>
castrun cleanup <run_id>
castrun rollback <run_id> [--task <id>] [--repo <name>]

# Emergency controls, local console, topbar overlay & audit
castrun pause [--reason "..."]
castrun unpause
castrun console [--port 28891] [--open]
castrun overlay start [--standalone] [--port <port>]
castrun overlay stop
castrun overlay status [--json]
castrun overlay authorize-host <antigravity_desktop|antigravity_ide|cursor|codebuddy|vscode>
castrun audit [conversation_id]
```

</details>

<details>
<summary><strong>Cross-Client Skills, IDE Extension & CodeBuddy Plugin</strong></summary>

* **Cross-client skill sync**: Unified skill source lives in [`skills/castrun/SKILL.md`](skills/castrun/SKILL.md) with references under [`skills/castrun/references/`](skills/castrun/references/):
  ```bash
  ./scripts/sync-skills.sh --dry-run
  ./scripts/sync-skills.sh --clients antigravity,cursor,claude,codex,codebuddy
  ```
* **IDE Editor Extension**: See [`ide-extension/README.md`](ide-extension/README.md).
* **CodeBuddy Plugin**: See [`codebuddy-plugin/README.md`](codebuddy-plugin/README.md). `codebuddy-plugin/bin/mcp-server` resolves the code root in order: `CASTRUN_RUNTIME`, `CASTRUN_REPO`, `${CASTRUN_HOME:-~/.castrun}/runtime/current`, and the repository relative to the plugin directory.

</details>

<details>
<summary><strong>Developer Mode: Source Install, Testing, Local Runtime & Releases</strong></summary>

Use a source checkout only when contributing to `castrun`, debugging the Monitor UI / Overlay, or cutting custom builds:

```bash
git clone https://github.com/netizen7777/castrun.git
cd castrun

python3 -m venv .venv
.venv/bin/pip install -e '.[all]'   # or `-e .` for zero-dependency CLI only

# Build Monitor UI & IDE extension (prebuilt bundles are excluded from Git)
pnpm --dir ui install && pnpm --dir ui run build
pnpm --dir ide-extension install && pnpm --dir ide-extension run build
```

#### Test Suites & Hygiene Checks

```bash
# Python unit & integration tests (plus Windows cp1252 packaging check)
.venv/bin/pytest -q
PYTHONIOENCODING=cp1252 .venv/bin/pytest -q tests/test_packaging_and_release.py

# Overlay daemon & capsule tests (Node.js 18+)
node --test overlay/test/*.test.mjs

# Monitor UI & IDE extension typecheck, tests, and production builds
pnpm --dir ui run typecheck && pnpm --dir ui test && pnpm --dir ui run build
pnpm --dir ide-extension run typecheck && pnpm --dir ide-extension test && pnpm --dir ide-extension run build

# Verify bundled Pixel Office sprites & repository open-source hygiene
node scripts/generate-office-sprites.mjs --verify
.venv/bin/python scripts/check-oss-hygiene.py --all
```

#### Immutable Local Runtime & Dev Home Isolation

Develop on `castrun` without disrupting active production runs by isolating dev state in `~/.castrun-dev` (`CASTRUN_DEV_HOME`) and atomically switching `~/.castrun/runtime/current`:

```bash
scripts/release-runtime.sh --bootstrap        # Initial setup: runtime/.venv, castrun & castrun-dev entrypoints
scripts/release-runtime.sh                    # Test, build UI, back up config, snapshot & switch runtime/current
scripts/release-runtime.sh --list             # List installed snapshots (* marks current)
scripts/release-runtime.sh --rollback         # Roll back to previous snapshot
scripts/release-runtime.sh --install-ide all  # Package & install VSIX across local IDEs

scripts/dev-home.sh status                    # Inspect isolated ~/.castrun-dev state
scripts/dev-ui-preview.sh                     # Preview monitor.html locally on 127.0.0.1:18765
```

#### Cutting a Release

Follow [`docs/RELEASING.md`](docs/RELEASING.md):

```bash
.venv/bin/python scripts/bump-version.py --set X.Y.Z
.venv/bin/python scripts/bump-version.py --check vX.Y.Z
git commit -am "chore: release vX.Y.Z"
git tag vX.Y.Z && git push origin main vX.Y.Z
```

</details>

---

## Security, Privacy & Compliance

* **Autonomous write permissions**: For tasks with `read_only: false`, built-in runners pass non-interactive execution flags (`--dangerously-skip-permissions`, `--trust --force`, `--full-auto`) and `AcpRunner` auto-approves tool calls. Always inspect `castrun preview` first, work on clean Git trees or `worktree` isolation, and review [SECURITY.md](SECURITY.md).
* **Local privacy**: Scanning transcripts from other local IDEs (`external_sessions`) is **disabled by default**. Opt in only if desired by setting `"monitor": {"scan_external_sessions": true}` in `~/.castrun/config.json`.
* **Third-party CLI Terms of Service**: `castrun` only invokes CLI/ACP tools already installed and authenticated on your machine. You are solely responsible for complying with each provider's Terms of Service and usage limits.
* **Trademarks**: This is an independent open-source project and is not affiliated with or endorsed by Anthropic, OpenAI, Google, Microsoft, Cursor, Tencent, xAI, Alibaba, Moonshot AI, or MiniMax. All product names and trademarks belong to their respective owners.

---

## Acknowledgments & License

### Acknowledgments

* **Pixel Office Art & Inspiration**:
  * **[Pixel Agents](https://github.com/pixel-agents-hq/pixel-agents)** by Pablo De Lucca (MIT License) — selected floor, wall, carpet, furniture, and pet sprites, plus visual and interaction inspiration.
  * **[Metro City Character Pack](https://jik-a-4.itch.io/metrocity-free-topdown-character-pack)** by JIK-A-4 (CC0 1.0) — base wardrobe sprite layers used to composite role characters.
  * Additional office props (day/night windows, coffee machine, water cooler, snack bar, arcade cabinet, cat tree, server racks, sticky board, glass partition), inline UI SVG icons, and the multi-agent orchestration/rendering engine are original to this project (system/host fonts and native MathML only; no bundled third-party web fonts or icon packs).
* **Open Protocols & Ecosystem**:
  * **[Agent Client Protocol (ACP)](https://agentclientprotocol.com)** & **[Model Context Protocol (MCP)](https://modelcontextprotocol.io)** (including [`@modelcontextprotocol/ext-apps`](https://github.com/modelcontextprotocol/ext-apps) and the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)) — powering cross-CLI orchestration and embedded monitor surfaces.
* **UI Rendering, Console & Build Tools**:
  * **[marked](https://marked.js.org)**, **[KaTeX](https://katex.org)**, **[Mermaid](https://github.com/mermaid-js/mermaid)**, **[highlight.js](https://highlightjs.org/)**, **[DOMPurify](https://github.com/cure53/DOMPurify)**, **[i18next](https://www.i18next.com/)**, and **[Zod](https://zod.dev)** for offline Markdown, math, diagram, syntax, and localized UI rendering with sanitization and schema validation.
  * **[Starlette](https://starlette.dev/)** & **[Uvicorn](https://uvicorn.dev/)** for the optional loopback web console, and **[esbuild](https://github.com/evanw/esbuild)** for bundling the UI and IDE extension.

### License

* Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for copyright attribution.
* Full third-party license texts, bundled Pixel Office asset attributions, and transitive dependency notices are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [`ui/src/office/assets/ASSET-LICENSE.md`](ui/src/office/assets/ASSET-LICENSE.md).
* Release history is tracked in [CHANGELOG.md](CHANGELOG.md).
