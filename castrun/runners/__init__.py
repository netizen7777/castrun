"""Runner registry for built-in worker CLIs, generic ACP adapters, and local runner plugins."""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import re
from pathlib import Path
from typing import Any

from ..config import get_home_dir
from ..registry import AgentEntry, load_agents_registry
from .acp import AcpRunner
from .antigravity import AntigravityRunner
from .base import BaseRunner
from .claude import ClaudeRunner
from .codex import CodexRunner
from .cursor import CursorRunner

_NATIVE_RUNNERS: dict[str, BaseRunner] = {
    "antigravity": AntigravityRunner(),
    "cursor": CursorRunner(),
    "claude": ClaudeRunner(),
    "codex": CodexRunner(),
}

_SAFE_WORKER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def _split_runner_spec(spec: str) -> tuple[str, str | None]:
    """Split optional `path/to/file.py:AttrName` without breaking Windows drive letters."""
    text = spec.strip()
    if ":" in text:
        head, tail = text.rsplit(":", 1)
        if head.lower().endswith(".py") and tail.isidentifier():
            return head, tail
    return text, None


def _resolve_plugin_file(
    worker: str,
    entry: AgentEntry | None,
    runners_dir: Path,
) -> tuple[Path | None, str | None]:
    if entry is not None and entry.runner:
        raw_path, attr_name = _split_runner_spec(entry.runner)
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = runners_dir / candidate
        resolved = candidate.resolve()
        if resolved.suffix.lower() != ".py" or not resolved.is_file():
            raise ValueError(
                f"Configured runner plugin for '{worker}' does not exist or is not a .py file: {resolved}"
            )
        return resolved, attr_name

    if not _SAFE_WORKER_ID_RE.match(worker):
        return None, None

    if not runners_dir.is_dir():
        return None, None

    base = runners_dir.resolve()
    candidate = (base / f"{worker}.py").resolve()
    if candidate.parent != base or not candidate.is_file():
        return None, None
    return candidate, None


def _instantiate_runner_target(target: Any, entry: AgentEntry | None) -> BaseRunner:
    if isinstance(target, BaseRunner):
        return target
    if inspect.isclass(target) and issubclass(target, BaseRunner) and target is not BaseRunner:
        sig = inspect.signature(target.__init__)
        params = [
            p
            for name, p in sig.parameters.items()
            if name != "self"
            and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        ]
        if params and entry is not None:
            return target(entry)
        return target()
    if callable(target):
        sig = inspect.signature(target)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        ]
        obj = target(entry) if params else target()
        if isinstance(obj, BaseRunner):
            return obj
    raise ValueError(f"Runner plugin target did not yield a BaseRunner instance: {target!r}")


def _load_plugin_runner(
    worker: str,
    entry: AgentEntry | None,
    home_override: Path | str | None,
) -> BaseRunner | None:
    runners_dir = get_home_dir(home_override) / "runners"
    plugin_path, attr_name = _resolve_plugin_file(worker, entry, runners_dir)
    if plugin_path is None:
        return None

    digest = hashlib.sha256(str(plugin_path).encode("utf-8")).hexdigest()[:12]
    module_name = f"castrun_user_runner_{re.sub(r'[^A-Za-z0-9_]', '_', worker)}_{digest}"
    spec = importlib.util.spec_from_file_location(module_name, str(plugin_path))
    if spec is None or spec.loader is None:
        raise ValueError(f"Failed to load runner plugin module from {plugin_path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    if attr_name:
        if not hasattr(module, attr_name):
            raise ValueError(f"Runner plugin '{plugin_path}' has no attribute '{attr_name}'")
        return _instantiate_runner_target(getattr(module, attr_name), entry)

    for factory_name in ("create_runner", "RUNNER"):
        if hasattr(module, factory_name):
            return _instantiate_runner_target(getattr(module, factory_name), entry)

    subclasses = [
        obj
        for obj in vars(module).values()
        if inspect.isclass(obj)
        and issubclass(obj, BaseRunner)
        and obj is not BaseRunner
        and obj.__module__ == module.__name__
    ]
    if subclasses:
        return _instantiate_runner_target(subclasses[0], entry)

    raise ValueError(
        f"Runner plugin '{plugin_path}' must define a BaseRunner subclass, RUNNER, or create_runner()"
    )


def _list_local_plugin_names(home_override: Path | str | None) -> list[str]:
    runners_dir = get_home_dir(home_override) / "runners"
    if not runners_dir.is_dir():
        return []
    names: list[str] = []
    for item in sorted(runners_dir.iterdir()):
        if item.is_file() and item.suffix == ".py" and not item.name.startswith("_"):
            stem = item.stem
            if _SAFE_WORKER_ID_RE.match(stem):
                names.append(stem)
    return names


def get_runner(worker: str, *, home_override: Path | str | None = None) -> BaseRunner:
    """Return concrete runner instance by built-in name, local plugin, or ACP registry entry."""
    native = _NATIVE_RUNNERS.get(worker)
    if native is not None:
        return native

    registry = load_agents_registry(home_override=home_override)
    entry = registry.get(worker)

    plugin_runner = _load_plugin_runner(worker, entry, home_override=home_override)
    if plugin_runner is not None:
        return plugin_runner

    if entry is not None and entry.transport == "acp":
        return AcpRunner(entry)

    known = list(_NATIVE_RUNNERS)
    for name in _list_local_plugin_names(home_override):
        if name not in known:
            known.append(name)
    for agent_id, agent_entry in registry.items():
        if agent_id not in known and (agent_entry.transport == "acp" or agent_entry.runner):
            known.append(agent_id)
    raise ValueError(f"Unknown worker '{worker}'. Expected one of: {known}")
