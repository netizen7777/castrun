"""Session-scoped executor rules for dispatched workers.

The text lives in this package. Each CLI loads it only for that process:
Cursor and Antigravity via an extra workspace root, Claude via
--append-system-prompt, and ACP runners on the first-turn prompt. Nothing is
written into the target repo or the user's global rules.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .config import get_home_dir

_RULE_KINDS = {
    "cursor": ("cursor", ".cursor/rules/dispatch-executor.mdc"),
    "antigravity": ("antigravity", "AGENTS.md"),
}


def get_local_executor_rule_path(home_override: Path | str | None = None) -> Path:
    """Return the optional local executor rule append file path."""
    return get_home_dir(home_override) / "rules" / "executor.local.md"


def load_executor_rule(home_override: Path | str | None = None) -> str:
    """Return the shared executor rule body, plus optional local overrides."""
    path = Path(__file__).resolve().parent / "rules" / "executor.md"
    body = path.read_text(encoding="utf-8").strip()
    local_path = get_local_executor_rule_path(home_override)
    if local_path.is_file():
        local_text = local_path.read_text(encoding="utf-8").strip()
        if local_text:
            body = f"{body}\n\n{local_text}"
    return body + "\n"


def executor_rule_for_cursor(home_override: Path | str | None = None) -> str:
    """Cursor project rule, always applied across the multi-root workspace."""
    body = load_executor_rule(home_override=home_override)
    return (
        "---\n"
        "description: castrun 派发任务的执行纪律\n"
        "alwaysApply: true\n"
        "---\n\n"
        f"{body}"
    )


def with_rule_dir(dirs: list[str], rule_dir: str) -> list[str]:
    """Put the rule root first and drop a duplicate if the caller already added it."""
    rest = [d for d in dirs if d != rule_dir]
    return [rule_dir, *rest]


def ensure_rule_dir(worker: str, home_override: Path | str | None = None) -> Path:
    """Materialize the worker's rule root under the dispatcher home and return it."""
    if worker not in _RULE_KINDS:
        raise ValueError(f"no rule directory for worker {worker}")
    kind, rel = _RULE_KINDS[worker]
    root = get_home_dir(home_override) / "worker-rules" / kind
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = (
        executor_rule_for_cursor(home_override=home_override)
        if worker == "cursor"
        else load_executor_rule(home_override=home_override)
    )
    if not dest.exists() or dest.read_text(encoding="utf-8") != text:
        dest.write_text(text, encoding="utf-8")
    _cap_walk(root)
    return root


def _cap_walk(root: Path) -> None:
    """Stop parent-directory rule walks at this root."""
    if (root / ".git").exists():
        return
    subprocess.run(
        ["git", "init", "-q"],
        cwd=root,
        check=False,
        capture_output=True,
    )
