# CastRun Project Guidelines (AGENTS.md)

## Repository Architecture & Constraints

- **Core Runtime (`castrun/`)**: Python 3.11+, zero third-party core dependencies (pure stdlib). Optional extras (`mcp`, `admin`) live under `[project.optional-dependencies]` in `pyproject.toml`.
- **Cross-Platform Support**: macOS, Linux, and Windows are all first-class targets. Any script/CLI printing non-ASCII text must guard against Windows `cp1252` (`reconfigure(encoding="utf-8", errors="replace")` / `PYTHONUTF8=1`), and subprocess tests must pass `encoding="utf-8"`.
- **Version Synchronization**: Never edit version numbers in only one file. Always use `python scripts/bump-version.py --set <X.Y.Z>` and verify with `python scripts/bump-version.py --check`.
- **Tests**: Run `python -m pytest -q` (and `tests/test_packaging_and_release.py` whenever modifying workflows, packaging, or release scripts).

## Open-Source Hygiene & Privacy Policy (Mandatory)

This repository is public/open-source. Personal workflow rules, local machine paths, private project names, and company credentials MUST NEVER enter Git:

1. **No Real Local Paths or Private Names**: In source code, tests, docs, and fixtures, never write real OS home directories, private repository/project names, internal domains, or work email addresses. Always use `tmp_path` or generic placeholders (`/Users/demo/...`, `/Users/alice/...`, `sample-app`, `test@example.com`).
2. **Keep Personal Preferences External**: Repository defaults (`castrun/rules/executor.md`, `config.example.json`, `skills/castrun/`) must stay generic and vendor-neutral. Put personal disciplines and track mappings in `~/.castrun/rules/executor.local.md` and `~/.castrun/config.json`.
3. **Never Commit Sensitive Dictionaries**: Do not hardcode private project names or personal blocklists inside tracked tests or scripts; keep local deny lists outside the repository (e.g. `~/.config/castrun-oss-guard/deny.txt`) and enforce them via `scripts/check-oss-hygiene.py` and local Git hooks.

## Release & Tagging Policy (Mandatory)

Whenever asked to prepare a release, bump a version, write release notes, tag a version, re-release, or modify CI/Release workflows:

1. **Follow [`docs/RELEASING.md`](docs/RELEASING.md)** (and activate the workspace skill `.agents/skills/castrun-release/SKILL.md` when available).
2. **Keep Commit History Clean**: Squash/tidy trial-and-error CI/fixup commits before tagging so `main` and the release stay clean (Conventional Commits in Simplified Chinese).
3. **Curated Bilingual Release Notes**: Always add a `## [X.Y.Z] - YYYY-MM-DD` section at the top of `CHANGELOG.md` in **English + Simplified Chinese** (Highlights, Quick Install, Release Assets table, Requirements). Never let a formal release silently fall back to raw `--generate-notes` commit dumps.
4. **Verify Locally Before Pushing**: Run `bump-version.py --check`, `extract-release-notes.py` (including under `PYTHONIOENCODING=cp1252`), YAML checks, and `pytest` before pushing tags.
5. **Preserve Draft Release Transport**: `.github/workflows/release.yml` transfers build artifacts via a Draft GitHub Release to stay within Actions Artifact storage limits; do not revert to `actions/upload-artifact` / `actions/download-artifact`.
