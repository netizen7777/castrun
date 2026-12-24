"""Regression guards for open-source sanitization, local rule hooks, and legacy track compat."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from castrun.cast import _is_isolated_only, resolve_cast_worker
from castrun.config import is_isolated_track
from castrun.engine import _resolve_npm_registry_env
from castrun.executor_rules import (
    ensure_rule_dir,
    get_local_executor_rule_path,
    load_executor_rule,
)
from castrun.models import QuotaSnapshot
from castrun.registry import load_agents_registry
from castrun.scenes import SceneSpec

REPO_ROOT = Path(__file__).resolve().parents[1]

_TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".json",
    ".jsonc",
    ".sh",
    ".ps1",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".vue",
    ".html",
    ".css",
    ".yml",
    ".yaml",
    ".toml",
    ".txt",
}

_GUARD_DIRS = ("castrun", "skills", "codebuddy-plugin")
_GUARD_FILES = ("config.example.json", "README.md", "README.zh-CN.md", "CHANGELOG.md")
_ALLOWED_PLACEHOLDER_USERS = frozenset(
    {
        "alice",
        "bob",
        "demo",
        "dev",
        "example",
        "runner",
        "test",
        "tester",
        "user",
        "username",
        "yourname",
        "your-user",
        "you",
    }
)
_HOME_PATH_RE = re.compile(
    r"(?:/Users/|/home/|C:\\\\Users\\\\|C:\\Users\\)([A-Za-z0-9._-]+)"
)


def _build_forbidden_pattern() -> re.Pattern[str]:
    """Build forbidden-term regex dynamically so this file does not leak raw literals."""
    term_parts: tuple[tuple[str, ...], ...] = (
        ("comp", "any"),
        ("公", "司"),
        ("dev-req-", "impl"),
        ("dev-browser-", "qa"),
        ("super", "powers"),
        ("Browser", "Skill"),
        ("Sites/", "Jobs"),
        ("bs", "k"),
    )
    alternatives: list[str] = []
    for parts in term_parts:
        term = "".join(parts)
        if term.isascii() and "-" not in term and "/" not in term:
            # Guard against matching escaped regex literals such as \bsk- in security rules.
            alternatives.append(r"(?<![A-Za-z0-9_\\])" + re.escape(term) + r"\b")
        else:
            alternatives.append(re.escape(term))
    return re.compile("|".join(alternatives), re.IGNORECASE)


def _iter_guard_files() -> list[Path]:
    """Collect tracked public files under the guarded paths."""
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "--", *_GUARD_DIRS, *_GUARD_FILES],
            cwd=REPO_ROOT,
            text=True,
            encoding="utf-8",
            stderr=subprocess.DEVNULL,
        )
        candidates = [REPO_ROOT / line for line in out.splitlines() if line.strip()]
    except (OSError, subprocess.CalledProcessError):
        candidates = []
        for rel_dir in _GUARD_DIRS:
            base = REPO_ROOT / rel_dir
            if base.is_dir():
                candidates.extend(sorted(base.rglob("*")))
        for rel_file in _GUARD_FILES:
            candidates.append(REPO_ROOT / rel_file)

    files: list[Path] = []
    for path in candidates:
        if not path.is_file():
            continue
        if "__pycache__" in path.parts:
            continue
        if path.suffix in _TEXT_SUFFIXES or path.name in _GUARD_FILES:
            files.append(path)
    return files


def test_executor_local_rule_appends_when_non_empty(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    base_rule = load_executor_rule(home_override=home)

    local_path = get_local_executor_rule_path(home_override=home)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_text = "## Local Override\n\n- Follow local project discipline."
    local_path.write_text(f"\n{local_text}\n\n", encoding="utf-8")

    merged = load_executor_rule(home_override=home)
    assert merged == f"{base_rule.rstrip()}\n\n{local_text}\n"

    cursor_root = ensure_rule_dir("cursor", home_override=home)
    cursor_mdc = (cursor_root / ".cursor" / "rules" / "dispatch-executor.mdc").read_text(
        encoding="utf-8"
    )
    assert cursor_mdc.startswith("---\n")
    assert cursor_mdc.endswith(merged)

    agy_root = ensure_rule_dir("antigravity", home_override=home)
    agy_agents = (agy_root / "AGENTS.md").read_text(encoding="utf-8")
    assert agy_agents == merged


def test_executor_local_rule_ignored_when_missing_or_blank(tmp_path: Path) -> None:
    home_missing = tmp_path / "missing_home"
    home_blank = tmp_path / "blank_home"

    expected = load_executor_rule(home_override=home_missing)
    assert expected.endswith("\n")
    assert not expected.endswith("\n\n")

    blank_local = get_local_executor_rule_path(home_override=home_blank)
    blank_local.parent.mkdir(parents=True, exist_ok=True)
    blank_local.write_text("   \n\t\n  ", encoding="utf-8")

    assert load_executor_rule(home_override=home_blank) == expected
    agy_root = ensure_rule_dir("antigravity", home_override=home_blank)
    assert (agy_root / "AGENTS.md").read_text(encoding="utf-8") == expected


def test_legacy_isolated_track_zero_change_compat(tmp_path: Path) -> None:
    locked_root = tmp_path / "Work" / "locked"
    open_root = tmp_path / "Projects" / "demo"
    locked_repo = locked_root / "app"
    open_repo = open_root / "app"
    locked_repo.mkdir(parents=True)
    open_repo.mkdir(parents=True)

    # Simulate an existing user config with no explicit `isolated` key and custom track names.
    legacy_cfg: dict[str, Any] = {
        "default_track": "open_home",
        "npm_registry": "https://registry.npmmirror.com",
        "tracks": {
            "open_home": {
                "preferred_workers": ["antigravity", "cursor"],
                "routing_strategy": "quota_first",
                "default_profile": "fast",
            },
            "legacy_locked": {
                "preferred_workers": ["codebuddy"],
                "allow_auto_escalate": False,
                "default_profile": "fast",
            },
            "planner": {
                "preferred_workers": ["antigravity"],
                "allow_auto_escalate": False,
                "default_profile": "balanced",
            },
            "explicit_open": {
                "preferred_workers": ["cursor"],
                "allow_auto_escalate": False,
                "isolated": False,
                "default_profile": "fast",
            },
        },
        "workspaces": {},
        "path_rules": [
            {"match": f"{locked_root}/**", "track": "legacy_locked"},
            {"match": f"{open_root}/**", "track": "open_home"},
        ],
    }

    # Explicit `isolated: False` must override `allow_auto_escalate: False`.
    assert is_isolated_track(legacy_cfg["tracks"]["legacy_locked"]) is True
    assert is_isolated_track(legacy_cfg["tracks"]["explicit_open"]) is False
    assert is_isolated_track(legacy_cfg["tracks"]["open_home"]) is False

    home = tmp_path / ".castrun"
    registry = load_agents_registry(home_override=home)
    assert _is_isolated_only("codebuddy", registry, legacy_cfg) is True
    # Antigravity belongs to both `planner` (allow_auto_escalate: False) and `open_home`.
    assert _is_isolated_only("antigravity", registry, legacy_cfg) is False

    # Cast isolation: `codebuddy` must stay out of open track and inside legacy isolated track.
    quota = QuotaSnapshot(cursor_level="normal")
    scene_prefer_cb = SceneSpec(id="ask", prefer=["codebuddy", "cursor"])
    open_worker, open_override, _ = resolve_cast_worker(
        scene_prefer_cb,
        "open_home",
        config=legacy_cfg,
        quota=quota,
        home_override=home,
        installed_workers=["codebuddy", "cursor", "antigravity"],
    )
    assert open_worker == "cursor"
    assert open_override is False

    locked_worker, locked_override, _ = resolve_cast_worker(
        SceneSpec(id="ask", prefer=["cursor", "codebuddy"]),
        "legacy_locked",
        config=legacy_cfg,
        quota=quota,
        home_override=home,
        installed_workers=["codebuddy", "cursor", "antigravity"],
    )
    assert locked_worker == "codebuddy"
    assert locked_override is False

    # Engine npm mirror protection: skips isolated track and matching path_rules automatically.
    assert _resolve_npm_registry_env("legacy_locked", [str(locked_repo)], legacy_cfg) == {}
    assert _resolve_npm_registry_env("open_home", [str(locked_repo)], legacy_cfg) == {}
    assert _resolve_npm_registry_env("open_home", [str(open_repo)], legacy_cfg) == {
        "npm_config_registry": "https://registry.npmmirror.com"
    }
    assert _resolve_npm_registry_env("explicit_open", [str(open_repo)], legacy_cfg) == {
        "npm_config_registry": "https://registry.npmmirror.com"
    }


def test_repository_sanitization_guard() -> None:
    pattern = _build_forbidden_pattern()
    files = _iter_guard_files()
    assert files, "Expected at least one file to scan"

    offenders: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(REPO_ROOT)
        for lineno, line in enumerate(text.splitlines(), 1):
            match = pattern.search(line)
            if match:
                offenders.append(f"{rel}:{lineno}: [{match.group(0)}] {line.strip()[:120]}")

    assert not offenders, "Forbidden private/personal terms found:\n" + "\n".join(offenders)


def _iter_all_repo_text_files() -> list[Path]:
    """Collect all tracked and unignored text files across the repository."""
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "-co", "--exclude-standard"],
            cwd=REPO_ROOT,
            text=True,
            encoding="utf-8",
            stderr=subprocess.DEVNULL,
        )
        candidates = [REPO_ROOT / line for line in out.splitlines() if line.strip()]
    except (OSError, subprocess.CalledProcessError):
        candidates = sorted(REPO_ROOT.rglob("*"))

    files: list[Path] = []
    for path in candidates:
        if not path.is_file():
            continue
        if any(part in {".git", "node_modules", "__pycache__", "dist"} for part in path.parts):
            continue
        if path.suffix.lower() in _TEXT_SUFFIXES or path.name in _GUARD_FILES:
            files.append(path)
    return files


def test_repository_no_personal_home_paths() -> None:
    """Prevent leaking real OS usernames inside absolute home directory paths."""
    files = _iter_all_repo_text_files()
    assert files, "Expected repository text files to scan"

    offenders: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(REPO_ROOT)
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in _HOME_PATH_RE.finditer(line):
                user = match.group(1)
                if user.lower() not in _ALLOWED_PLACEHOLDER_USERS:
                    offenders.append(f"{rel}:{lineno}: [{match.group(0)}] {line.strip()[:120]}")

    assert not offenders, (
        "Non-placeholder absolute home paths found (use /Users/demo or tmp_path instead):\n"
        + "\n".join(offenders)
    )
