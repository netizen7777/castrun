"""Dispatch origin normalization and client environment detection.

This module intentionally has zero internal `castrun` dependencies so
that `config`, `notify`, `store`, and `cli` can all import it without cycles.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

KNOWN_ORIGINS = (
    "antigravity",
    "cursor",
    "codebuddy",
    "claude",
    "codex",
    "gemini-cli",
    "unknown",
)

CODEBUDDY_ORIGIN_ENV_VARS = (
    "CODEBUDDY_SESSION_ID",
    "CODEBUDDY_RUNTIME_INSTANCE_ID",
    "CODEBUDDY_SERVICE_PROXY_URL",
    "CODEBUDDY_SESSION_KIND",
    "CODEBUDDY_JOB_ID",
    "CODEBUDDY_HOST_CAPABILITIES",
    "CODEBUDDY_ENTRYPOINT",
)

_ORIGIN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def normalize_origin(raw: str | None, *, strict: bool = False) -> str:
    """Normalize an origin identifier and guard against path traversal characters."""
    cleaned = (raw or "").strip().lower()
    if not cleaned:
        return "unknown"
    if not _ORIGIN_RE.match(cleaned):
        if strict:
            raise ValueError(f"Invalid origin identifier: {raw!r}")
        return "unknown"
    return cleaned


_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_ANTIGRAVITY_IDE_PATH_ENV_VARS = (
    "VSCODE_IPC_HOOK",
    "VSCODE_IPC_HOOK_CLI",
    "VSCODE_NLS_CONFIG",
    "VSCODE_CODE_CACHE_PATH",
    "AGY_BROWSER_ACTIVE_PORT_FILE",
    "ANTIGRAVITY_AGENTAPI_EXE",
)


def is_antigravity_ide(env: Mapping[str, str] | None = None) -> bool:
    """Return True when running inside Antigravity IDE (VS Code-based editor host) rather than Antigravity Desktop."""
    current = env if env is not None else os.environ

    vscode_host = (current.get("ANTIGRAVITY_VSCODE_HOST") or "").strip().lower()
    if vscode_host in _TRUTHY_ENV_VALUES:
        return True

    bundle_id = (current.get("__CFBundleIdentifier") or "").strip().lower()
    if bundle_id == "com.google.antigravity-ide":
        return True

    term_program = (current.get("TERM_PROGRAM") or "").strip().lower()
    if term_program in ("antigravity-ide", "antigravity ide"):
        return True

    for var in _ANTIGRAVITY_IDE_PATH_ENV_VARS:
        val = (current.get(var) or "").strip().lower()
        if val and ("antigravity ide" in val or "antigravity-ide" in val):
            return True

    return False


def resolve_origin(
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the dispatching client origin from explicit argument or environment."""
    if explicit is not None and explicit.strip():
        return normalize_origin(explicit, strict=True)

    current = env if env is not None else os.environ
    env_origin = (current.get("CASTRUN_ORIGIN") or "").strip()
    if env_origin:
        return normalize_origin(env_origin, strict=True)

    if (current.get("ANTIGRAVITY_LS_ADDRESS") or "").strip() and (
        current.get("ANTIGRAVITY_CSRF_TOKEN") or ""
    ).strip():
        return "antigravity"

    if is_antigravity_ide(current):
        return "antigravity"

    bundle_id = (current.get("__CFBundleIdentifier") or "").strip().lower()
    plugin_data = (current.get("PLUGIN_DATA") or "").strip().lower()
    if bundle_id in ("com.google.antigravity", "com.google.antigravity-ide") or (
        plugin_data and ("/.gemini/antigravity/" in plugin_data or "\\.gemini\\antigravity\\" in plugin_data)
    ):
        return "antigravity"

    if (current.get("CURSOR_AGENT") or "").strip() or (
        current.get("CURSOR_CONVERSATION_ID") or ""
    ).strip():
        return "cursor"

    if any((current.get(var) or "").strip() for var in CODEBUDDY_ORIGIN_ENV_VARS):
        return "codebuddy"

    if (current.get("CLAUDECODE") or "").strip() or any(
        key.startswith("CLAUDE_CODE_") and (val or "").strip() for key, val in current.items()
    ):
        return "claude"

    if any(key.startswith("CODEX_") and (val or "").strip() for key, val in current.items()):
        return "codex"

    if any(key.startswith("GEMINI_CLI") and (val or "").strip() for key, val in current.items()):
        return "gemini-cli"

    return "unknown"


def detect_me(
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Detect the calling client origin (alias of ``resolve_origin``)."""
    return resolve_origin(explicit, env)
