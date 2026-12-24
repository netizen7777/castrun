"""Tool registry and zero-launch binary discovery for castrun."""

from __future__ import annotations

import glob
import math
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from . import platform_utils
from .config import get_home_dir, load_config, parse_jsonc
from .models import QuotaSnapshot

BUILTIN_AGENTS_PATH = Path(__file__).resolve().parent / "agents.json"

_UNIX_COMMON_BINARY_DIRS: tuple[str, ...] = (
    "~/.local/bin",
    "~/.npm_prefix/bin",
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "~/.cargo/bin",
    "~/.bun/bin",
    "~/.nvm/versions/node/*/bin",
)

_WINDOWS_COMMON_BINARY_DIRS: tuple[str, ...] = (
    "~/.local/bin",
    "~/.cargo/bin",
    "~/.bun/bin",
    "%APPDATA%/npm",
    "%LOCALAPPDATA%/Programs/*",
    "%LOCALAPPDATA%/castrun/bin",
)

COMMON_BINARY_DIRS: tuple[str, ...] = (
    _WINDOWS_COMMON_BINARY_DIRS if platform_utils.is_windows() else _UNIX_COMMON_BINARY_DIRS
)

_DEFAULT_WINDOWS_PATHEXT: tuple[str, ...] = (".exe", ".cmd", ".bat", ".com")
_WIN_ENV_VAR_RE = re.compile(r"%([^%]+)%")


@dataclass
class AgentEntry:
    """Registered worker/agent CLI or ACP adapter definition."""

    id: str
    name: str
    transport: str
    command: list[str]
    binary: str
    login: str = ""
    default_tracks: list[str] = field(default_factory=list)
    strip_env: list[str] = field(default_factory=list)
    extra_paths: list[str] = field(default_factory=list)
    runner: str = ""

    @classmethod
    def from_dict(cls, agent_id: str, data: dict[str, Any]) -> AgentEntry:
        raw_cmd = data.get("command") or []
        command = [str(item) for item in raw_cmd if str(item)]
        binary = str(data.get("binary") or (command[0] if command else agent_id))
        if not command and binary:
            command = [binary]
        return cls(
            id=agent_id,
            name=str(data.get("name") or agent_id),
            transport=str(data.get("transport") or "acp"),
            command=command,
            binary=binary,
            login=str(data.get("login") or ""),
            default_tracks=[str(t) for t in (data.get("default_tracks") or []) if str(t)],
            strip_env=[str(k) for k in (data.get("strip_env") or []) if str(k)],
            extra_paths=[str(p) for p in (data.get("extra_paths") or []) if str(p)],
            runner=str(data.get("runner") or "").strip(),
        )


def _read_agents_file(path: Path) -> dict[str, dict[str, Any]]:
    raw = parse_jsonc(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid agents registry object in {path}")
    # Support optional {"agents": {...}} wrapper if a user file provides one.
    source = raw.get("agents") if set(raw.keys()) == {"agents"} and isinstance(raw.get("agents"), dict) else raw
    entries: dict[str, dict[str, Any]] = {}
    for key, val in source.items():
        if isinstance(val, dict):
            entries[str(key)] = dict(val)
    return entries


def load_agents_registry(home_override: Path | str | None = None) -> dict[str, AgentEntry]:
    """Load built-in agents.json and shallow-merge optional <home>/agents.json overrides."""
    merged: dict[str, dict[str, Any]] = _read_agents_file(BUILTIN_AGENTS_PATH)
    user_path = get_home_dir(home_override) / "agents.json"
    if user_path.is_file():
        overrides = _read_agents_file(user_path)
        for agent_id, patch_data in overrides.items():
            if agent_id in merged:
                merged[agent_id] = {**merged[agent_id], **patch_data}
            else:
                merged[agent_id] = dict(patch_data)
    return {
        agent_id: AgentEntry.from_dict(agent_id, payload)
        for agent_id, payload in merged.items()
    }


def _common_binary_dirs() -> Sequence[str]:
    if platform_utils.is_windows() and COMMON_BINARY_DIRS is _UNIX_COMMON_BINARY_DIRS:
        return _WINDOWS_COMMON_BINARY_DIRS
    return COMMON_BINARY_DIRS


def _expand_search_pattern(raw_pattern: str, *, win: bool) -> str:
    text = str(raw_pattern)
    if win:
        env_ci = {k.upper(): v for k, v in os.environ.items()}

        def _replace(match: re.Match[str]) -> str:
            var = match.group(1)
            return env_ci.get(var.upper(), match.group(0))

        text = _WIN_ENV_VAR_RE.sub(_replace, text)
    expanded = os.path.expanduser(os.path.expandvars(text))
    return os.path.normpath(expanded) if expanded else expanded


def _windows_pathext() -> tuple[str, ...]:
    raw = os.environ.get("PATHEXT", "")
    parts = [item.strip() for item in raw.split(";") if item.strip()]
    if not parts:
        return _DEFAULT_WINDOWS_PATHEXT
    normalized: list[str] = []
    seen: set[str] = set()
    for ext in parts:
        prefixed = ext if ext.startswith(".") else f".{ext}"
        lowered = prefixed.lower()
        if lowered not in seen:
            seen.add(lowered)
            normalized.append(lowered)
            if prefixed != lowered:
                normalized.append(prefixed)
    return tuple(normalized)


def _candidate_paths_for_item(path_item: str, target: str, *, win: bool) -> list[str]:
    if os.path.isfile(path_item):
        return [os.path.normpath(path_item)]
    if not win:
        return [os.path.normpath(os.path.join(path_item, target))]
    exts = _windows_pathext()
    target_lower = target.lower()
    if any(target_lower.endswith(ext.lower()) for ext in exts):
        return [os.path.normpath(os.path.join(path_item, target))]
    return [os.path.normpath(os.path.join(path_item, f"{target}{ext}")) for ext in exts]


def resolve_binary(
    binary: str,
    extra_paths: Sequence[str] = (),
    env_path: str | None = None,
) -> str | None:
    """Resolve an executable via PATH first, then common install dirs and extra_paths."""
    target = (binary or "").strip()
    if not target:
        return None

    which_hit = shutil.which(target, path=env_path)
    if which_hit:
        return which_hit

    win = platform_utils.is_windows()
    search_patterns: list[str] = []
    if win and env_path:
        search_patterns.extend(p for p in env_path.split(os.pathsep) if p)
    search_patterns.extend(_common_binary_dirs())
    search_patterns.extend(p for p in extra_paths if p)

    seen_candidates: set[str] = set()
    for raw_pattern in search_patterns:
        expanded = _expand_search_pattern(raw_pattern, win=win)
        matched_paths = sorted(glob.glob(expanded))
        if not matched_paths and not glob.has_magic(expanded):
            matched_paths = [expanded]
        for path_item in matched_paths:
            for candidate in _candidate_paths_for_item(path_item, target, win=win):
                if candidate in seen_candidates:
                    continue
                seen_candidates.add(candidate)
                if win:
                    if os.path.isfile(candidate):
                        return candidate
                elif os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    return candidate
    return None


def is_agent_installed(
    worker: str,
    *,
    home_override: Path | str | None = None,
    env_path: str | None = None,
) -> bool:
    """Return True if `worker` is registered and its binary can be resolved locally."""
    registry = load_agents_registry(home_override=home_override)
    entry = registry.get(worker)
    if entry is None:
        return False
    return resolve_binary(entry.binary, entry.extra_paths, env_path=env_path) is not None


def _resolve_tracks_for_agent(entry: AgentEntry, config: dict[str, Any]) -> list[str]:
    tracks_cfg = config.get("tracks") or {}
    configured: list[str] = []
    if isinstance(tracks_cfg, dict):
        for track_name, track_obj in tracks_cfg.items():
            if not isinstance(track_obj, dict):
                continue
            preferred = track_obj.get("preferred_workers") or []
            if entry.id in preferred:
                configured.append(str(track_name))
    return configured if configured else list(entry.default_tracks)


def _resolve_cooldown_for_agent(
    agent_id: str,
    quota: QuotaSnapshot,
    now: float,
) -> tuple[int, str | None]:
    best_remaining = 0.0
    best_reason: str | None = None
    best_is_worker_level = False

    for key, info in (quota.cooldowns or {}).items():
        if not isinstance(info, dict):
            continue
        is_worker_key = key == agent_id
        is_scoped_key = key.startswith(f"{agent_id}:") or info.get("worker") == agent_id
        if not (is_worker_key or is_scoped_key):
            continue
        try:
            remaining = float(info.get("until", 0.0)) - now
        except (TypeError, ValueError):
            continue
        if remaining <= 0:
            continue

        raw_reason = str(info.get("reason") or "").strip()
        if not is_worker_key and ":" in key:
            scope = key.split(":", 1)[1]
            formatted_reason = f"{scope}: {raw_reason}" if raw_reason else scope
        else:
            formatted_reason = raw_reason or None

        # Prefer worker-level cooldown if present, otherwise pick longest active remaining window.
        if (is_worker_key and not best_is_worker_level) or (
            is_worker_key == best_is_worker_level and remaining > best_remaining
        ):
            best_remaining = remaining
            best_reason = formatted_reason
            best_is_worker_level = is_worker_key

    if best_remaining <= 0:
        return 0, None
    return int(math.ceil(best_remaining)), best_reason


def discover_agents(
    home_override: Path | str | None = None,
    config: dict[str, Any] | None = None,
    quota: QuotaSnapshot | None = None,
    env_path: str | None = None,
) -> list[dict[str, Any]]:
    """Probe local tool availability and cached cooldown state without spawning models."""
    registry = load_agents_registry(home_override=home_override)
    cfg = config if config is not None else load_config(home_override=home_override)
    if quota is None:
        from .quota import load_quota_state

        snap = load_quota_state(home_override=home_override)
    else:
        snap = quota

    now = time.time()
    results: list[dict[str, Any]] = []
    for entry in registry.values():
        binary_path = resolve_binary(entry.binary, entry.extra_paths, env_path=env_path)
        cooldown_secs, cooldown_reason = _resolve_cooldown_for_agent(entry.id, snap, now)
        results.append(
            {
                "id": entry.id,
                "name": entry.name,
                "transport": entry.transport,
                "installed": binary_path is not None,
                "binary_path": binary_path,
                "tracks": _resolve_tracks_for_agent(entry, cfg),
                "cooldown_remaining_seconds": cooldown_secs,
                "cooldown_reason": cooldown_reason,
                "login": entry.login,
            }
        )
    return results
