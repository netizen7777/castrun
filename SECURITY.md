# Security Policy

## Scope & Threat Model

`castrun` is a local-first orchestrator that launches locally installed coding agent CLIs and ACP servers on your behalf. Please review the following security boundaries before running write tasks:

### 1. Autonomous Execution Permissions

When a task has `read_only: false`, built-in runners pass headless non-interactive execution flags to your local CLIs so automated runs can modify files inside the target workspace without blocking on TTY prompts:

- `antigravity`: `--mode auto --dangerously-skip-permissions`
- `claude`: `--dangerously-skip-permissions`
- `cursor`: `--trust --force`
- `codex`: `--full-auto`
- ACP runners (`AcpRunner`): automatically approves tool permission requests (`allow_once` / `allow_always`) when `read_only: false`; when `read_only: true`, permission enforcement is **fail-closed** via a strict allowlist (only read-only tool kinds such as `read`, `search`, `think`, `list`, `grep`, `glob` are permitted; all other or unknown kinds are explicitly cancelled).

**Mitigations built into `castrun`:**
- Always run `castrun preview <plan.json>` and inspect the routing table, target repos, `owned_paths`, and isolation mode before running write tasks.
- Prefer `isolation: "worktree"` or clean Git working trees so every write run can be reviewed via `diff.patch` or rolled back via checkpoints.
- Use `read_only: true` or `cast` scenes for exploratory analysis (`fs_guard` verifies no files were modified).
- Use the global write-pause kill switch (`pause_writes`) in the monitor console or CLI if you need an immediate stop.
- Repository-level shell hooks in `<repo>/.castrun.json` (`setup_cmd` / `verify_cmd`) and repo `.venv/bin` `PATH` injection are **disabled by default**; pass `--trust-repo-hooks` only for repositories you trust, and hooks never execute during `read_only: true` tasks or while `pause_writes` is active.
- Managed `dev_server.ready_url` probes are restricted to loopback hosts (`localhost`, `127.0.0.1`, `::1`), and `dev_server` startup is blocked for `read_only` tasks or while `pause_writes` is active.
- The IDE extension (`castrun-ide`) opts out of untrusted workspaces (`untrustedWorkspaces.supported: false`) and reads executable/runtime path settings (`repoPath`, `pythonPath`, `homeDir`) strictly from user/application scope rather than workspace `.vscode/settings.json`.

### 2. Local Privacy & External Session Scanning

- Scanning transcripts of other local IDEs/CLIs (`external_sessions.py`) is **disabled by default** (`monitor.scan_external_sessions: false`). Only enable it in `~/.castrun/config.json` if you explicitly want recent local sessions displayed in the Pixel Office view.
- Secret Shield (`castrun/security.py`) redacts common API keys, bearer tokens, private keys, and sensitive fields across the local Admin HTTP server (`127.0.0.1` loopback only with Host/Origin/CSRF checks), MCP server outputs, and IDE bridge responses. Redaction is best-effort and should not replace proper secrets hygiene.

### 3. Third-Party CLI Terms of Service

`castrun` only invokes CLI tools and credentials that you have already installed and authenticated locally. You are solely responsible for ensuring your usage complies with each provider's Terms of Service and rate/quota policies.

## Reporting a Vulnerability

If you discover a security vulnerability in `castrun` (such as command injection, path traversal bypassing `fs_guard` / `security.py`, CSRF/Origin bypass in `admin_server.py`, or credential exposure), please report it privately instead of opening a public issue:

- **GitHub Security Advisories**: https://github.com/netizen7777/castrun/security/advisories/new
- Please include reproduction steps, affected files/versions, and potential impact.
