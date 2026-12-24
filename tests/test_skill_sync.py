"""Hermetic validation tests for unified skills/castrun and scripts/sync-skills.sh."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Unix bash maintenance script test",
)

REPO = Path(__file__).resolve().parents[1]
REAL_HOME = Path.home()
SKILL_DIR = REPO / "skills" / "castrun"
SKILL_MD = SKILL_DIR / "SKILL.md"
CODEBUDDY_SKILL_MD = REPO / "codebuddy-plugin" / "skills" / "castrun" / "SKILL.md"
SYNC_SCRIPT = REPO / "scripts" / "sync-skills.sh"

REFERENCE_FILES = (
    "references/engineering-run.md",
    "references/browser-qa-handoff.md",
    "references/extend.md",
)

CLIENT_LINK_RELPATHS = {
    "antigravity": Path(".gemini/config/plugins/castrun/skills/castrun"),
    "cursor": Path(".cursor/skills/castrun"),
    "claude": Path(".claude/skills/castrun"),
    "codex": Path(".codex/skills/castrun"),
    "codebuddy": Path(".codebuddy/skills/castrun"),
}


def _assert_sandbox_home(tmp_path: Path, home: Path) -> None:
    resolved_home = home.resolve()
    assert resolved_home.is_relative_to(tmp_path.resolve())
    assert resolved_home != REAL_HOME.resolve()


def _run_sync(tmp_path: Path, home: Path, *extra: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    _assert_sandbox_home(tmp_path, home)
    env = os.environ.copy()
    env["HOME"] = str(home)
    result = subprocess.run(
        ["bash", str(SYNC_SCRIPT), "--home", str(home), *extra],
        cwd=REPO,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"sync-skills.sh failed ({result.returncode})\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def test_unified_skill_constraints_and_references() -> None:
    assert SKILL_MD.is_file()
    raw = SKILL_MD.read_bytes()
    text = raw.decode("utf-8")
    lines = text.splitlines()

    assert len(lines) <= 60, f"SKILL.md exceeded 60 lines: {len(lines)}"
    assert len(raw) <= 2560, f"SKILL.md exceeded 2560 bytes: {len(raw)}"
    assert "仅 Cursor 主控" not in text
    assert "cast show" in text
    assert "cast <scene>" in text
    assert "preview" in text
    assert "开跑" in text
    assert ("（" + "bs" + "k" + "）") not in text
    assert ("dev-browser-" + "qa") not in text

    for rel in REFERENCE_FILES:
        assert rel in text, f"SKILL.md missing pointer to {rel}"
        ref_path = SKILL_DIR / rel
        assert ref_path.is_file(), f"Missing reference file: {ref_path}"
        assert ref_path.read_text(encoding="utf-8").strip()

    engineering_text = (SKILL_DIR / "references/engineering-run.md").read_text(encoding="utf-8")
    assert "计划内按需挂载 QA" in engineering_text
    assert "L1" in engineering_text
    assert "worktree" in engineering_text

    qa_handoff_text = (SKILL_DIR / "references/browser-qa-handoff.md").read_text(encoding="utf-8")
    assert "dev_server" in qa_handoff_text
    assert "config.json" in qa_handoff_text
    assert '"qa"' in qa_handoff_text
    assert "Playwright" in qa_handoff_text
    assert "Chrome DevTools" in qa_handoff_text


def test_codebuddy_plugin_skill_synced_with_cast_discover_and_guard() -> None:
    assert CODEBUDDY_SKILL_MD.is_file()
    text = CODEBUDDY_SKILL_MD.read_text(encoding="utf-8")
    assert "仅 Cursor 主控" not in text
    assert "cast show" in text
    assert "cast <scene>" in text
    assert "discover" in text
    assert "CASTRUN_SUBAGENT=1" in text
    assert "5" in text


def test_sync_skills_dry_run_makes_no_changes(tmp_path: Path) -> None:
    assert os.access(SYNC_SCRIPT, os.X_OK), "scripts/sync-skills.sh must be executable"
    home = tmp_path / "sandbox_home"
    home.mkdir()

    res = _run_sync(tmp_path, home, "--dry-run", "--clients", "antigravity,cursor,claude,codex,codebuddy")
    assert "[dry-run]" in res.stdout
    assert list(home.iterdir()) == []


def test_sync_skills_sandbox_five_clients_backup_and_idempotent(tmp_path: Path) -> None:
    home = tmp_path / "sandbox_home"
    home.mkdir()
    # Pre-create Antigravity plugin dir so default invocation links all 5 clients.
    (home / ".gemini/config/plugins/castrun").mkdir(parents=True)

    # Pre-populate a real directory for cursor to verify backup behavior.
    cursor_target = home / CLIENT_LINK_RELPATHS["cursor"]
    cursor_target.mkdir(parents=True)
    (cursor_target / "stale.txt").write_text("old-skill-content", encoding="utf-8")

    # Pre-populate stale symlink for claude to verify relinking.
    claude_target = home / CLIENT_LINK_RELPATHS["claude"]
    claude_target.parent.mkdir(parents=True, exist_ok=True)
    claude_target.symlink_to(tmp_path / "nonexistent-target")

    # First run (default 5 clients).
    _run_sync(tmp_path, home)

    canonical = home / ".agents/skills/castrun"
    assert canonical.is_dir() and not canonical.is_symlink()
    assert (canonical / "SKILL.md").read_bytes() == SKILL_MD.read_bytes()
    for rel in REFERENCE_FILES:
        assert (canonical / rel).read_bytes() == (SKILL_DIR / rel).read_bytes()

    # Verify all 5 symlinks resolve cleanly to canonical skill dir.
    for client, rel in CLIENT_LINK_RELPATHS.items():
        link_path = home / rel
        assert link_path.is_symlink(), f"{client} target should be a symlink: {link_path}"
        assert link_path.resolve() == canonical.resolve(), f"{client} symlink resolved incorrectly"
        assert (link_path / "SKILL.md").is_file()

    # Verify cursor old directory was backed up cleanly.
    cursor_backups = sorted(cursor_target.parent.glob("castrun.bak.*"))
    assert len(cursor_backups) == 1
    assert (cursor_backups[0] / "stale.txt").read_text(encoding="utf-8") == "old-skill-content"

    # Second run must be idempotent and create no extra backups.
    res_second = _run_sync(tmp_path, home)
    assert "[ok]" in res_second.stdout
    cursor_backups_after = sorted(cursor_target.parent.glob("castrun.bak.*"))
    assert cursor_backups_after == cursor_backups
    for client, rel in CLIENT_LINK_RELPATHS.items():
        assert (home / rel).resolve() == canonical.resolve()


def test_sync_skills_antigravity_parent_condition(tmp_path: Path) -> None:
    home_without_plugin = tmp_path / "home_no_plugin"
    home_without_plugin.mkdir()
    res = _run_sync(tmp_path, home_without_plugin)
    assert "[skip] antigravity" in res.stdout
    agy_link = home_without_plugin / CLIENT_LINK_RELPATHS["antigravity"]
    assert not agy_link.exists() and not agy_link.is_symlink()
    for client in ("cursor", "claude", "codex", "codebuddy"):
        assert (home_without_plugin / CLIENT_LINK_RELPATHS[client]).is_symlink()

    # Explicit --clients antigravity forces creation even if plugin dir didn't exist.
    _run_sync(tmp_path, home_without_plugin, "--clients", "antigravity")
    canonical = home_without_plugin / ".agents/skills/castrun"
    assert agy_link.is_symlink()
    assert agy_link.resolve() == canonical.resolve()


def test_sync_skills_rejects_unknown_client(tmp_path: Path) -> None:
    home = tmp_path / "home_bad_client"
    home.mkdir()
    res = _run_sync(tmp_path, home, "--clients", "unknown_ide", check=False)
    assert res.returncode != 0
    assert "不支持的客户端" in res.stderr


def test_sync_skills_parent_symlink_avoids_self_loop(tmp_path: Path) -> None:
    home = tmp_path / "home_parent_symlink"
    (home / ".agents/skills").mkdir(parents=True)
    (home / ".codebuddy").mkdir(parents=True)
    # Mirror real user layout: ~/.codebuddy/skills -> ~/.agents/skills
    (home / ".codebuddy/skills").symlink_to(home / ".agents/skills")

    res = _run_sync(tmp_path, home, "--clients", "codebuddy")
    assert "via parent symlink" in res.stdout

    canonical = home / ".agents/skills/castrun"
    assert canonical.is_dir() and not canonical.is_symlink()
    assert (canonical / "SKILL.md").read_bytes() == SKILL_MD.read_bytes()
    assert (home / ".codebuddy/skills/castrun/SKILL.md").read_bytes() == SKILL_MD.read_bytes()
    assert list((home / ".agents/skills").glob("castrun.bak.*")) == []
