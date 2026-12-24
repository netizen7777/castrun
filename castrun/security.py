"""Security guardrails: secret redaction, sensitive-path traversal guard, pause switch, and env protection."""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import shutil
import tempfile
import threading
import unicodedata
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import atomic_write_json, get_home_dir


class UnsafePathError(PermissionError, ValueError):
    """Raised when a path resolves into a protected sensitive directory or sidecar."""


_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TRUSTED_HOOKS_LOCK = threading.Lock()


def validate_safe_id(value: str, *, label: str = "id") -> str:
    """Validate an identifier (run_id, task_id, conv_id) against path traversal."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label}: expected string")
    cleaned = value.strip()
    if (
        not cleaned
        or cleaned != value
        or ".." in cleaned
        or not _SAFE_ID_RE.match(cleaned)
    ):
        raise ValueError(
            f"Invalid {label} {value!r}: must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}$ without '..'"
        )
    return cleaned


def validate_safe_repo_name(value: str, *, label: str = "repo_name") -> str:
    """Validate a single-segment repository name (no separators, traversal, or NUL)."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label}: expected string")
    cleaned = value.strip()
    if (
        not cleaned
        or cleaned in (".", "..")
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or ".." in cleaned
        or len(cleaned) > 128
    ):
        raise ValueError(f"Invalid {label} {value!r}: must be a single safe path segment")
    return cleaned


def ensure_within_dir(
    base: Path | str,
    target: Path | str,
    *,
    label: str = "path",
    allow_same: bool = False,
) -> Path:
    """Resolve *target* and assert it stays strictly within *base*."""
    base_resolved = Path(base).expanduser().resolve()
    target_resolved = Path(target).expanduser().resolve()
    if target_resolved == base_resolved:
        if allow_same:
            return target_resolved
        raise UnsafePathError(f"Invalid {label}: resolves to base directory '{base_resolved}'")
    if not target_resolved.is_relative_to(base_resolved):
        raise UnsafePathError(
            f"Path traversal blocked for {label}: '{target_resolved}' escapes '{base_resolved}'"
        )
    return target_resolved


PROTECTED_RUNTIME_ENV_VARS: tuple[str, ...] = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "NODE_TLS_REJECT_UNAUTHORIZED",
    "SSL_CERT_FILE",
)
_PROTECTED_RUNTIME_ENV_UPPER: frozenset[str] = frozenset(PROTECTED_RUNTIME_ENV_VARS)

_PAUSE_WRITES_LOCK = threading.Lock()

_SENSITIVE_ANCHORS_REL: tuple[tuple[str, ...], ...] = (
    (".ssh",),
    (".aws",),
    (".gnupg",),
    (".kube",),
    (".docker",),
    (".netrc",),
    (".npmrc",),
    (".pypirc",),
    (".git-credentials",),
    (".claude",),
    (".claude.json",),
    (".codex",),
    (".cursor",),
    (".codebuddy",),
    (".gemini",),
    (".anthropic",),
    (".openai",),
    (".copilot",),
    (".castrun", "config.json"),
    (".castrun", "runners"),
    (".castrun", "state"),
    (".castrun", "quota.json"),
    (".castrun", "monitor.json"),
    (".castrun", "overlay"),
    (".config", "gh"),
    (".config", "gcloud"),
    (".config", "opencode"),
    (".config", "github-copilot"),
    (".config", "claude"),
    (".config", "codebuddy"),
    (".config", "cursor"),
    (".config", "codex"),
    ("Library", "Application Support", "Claude"),
    ("Library", "Application Support", "Cursor"),
    ("Library", "Application Support", "Antigravity"),
    ("Library", "Application Support", "CodeBuddy"),
    ("AppData", "Roaming", "Claude"),
    ("AppData", "Roaming", "Cursor"),
    ("AppData", "Roaming", "Antigravity"),
    ("AppData", "Roaming", "CodeBuddy"),
    ("AppData", "Roaming", "GitHub CLI"),
    ("AppData", "Local", "Claude"),
    ("AppData", "Local", "Cursor"),
    ("AppData", "Local", "Antigravity"),
    ("AppData", "Local", "CodeBuddy"),
)

_SIDECAR_SUFFIX_RE = re.compile(
    r"^(?:\.[^/]+)*\.(?:tmp|bak|backup|old|orig|swp|swo)$|^~$",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Runtime env & .env sanitization
# ---------------------------------------------------------------------------

_ENV_ASSIGN_LINE_RE = re.compile(
    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*="
)


def is_protected_env_var(name: str) -> bool:
    """Return True if *name* is a protected proxy or TLS runtime env var."""
    return name.strip().upper() in _PROTECTED_RUNTIME_ENV_UPPER


def protect_runtime_env(
    candidate_env: Mapping[str, str],
    runtime_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Ensure protected proxy/TLS vars in *runtime_env* cannot be overwritten or injected."""
    base = runtime_env if runtime_env is not None else os.environ
    preserved = {k: v for k, v in base.items() if is_protected_env_var(k)}
    cleaned = {k: v for k, v in candidate_env.items() if not is_protected_env_var(k)}
    cleaned.update(preserved)
    return cleaned


def _starts_unclosed_quote(rhs: str) -> str | None:
    stripped = rhs.lstrip()
    if not stripped or stripped[0] not in ('"', "'"):
        return None
    quote = stripped[0]
    escaped = False
    for ch in stripped[1:]:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote == '"':
            escaped = True
            continue
        if ch == quote:
            return None
    return quote


def _closes_quote(line: str, quote: str) -> bool:
    escaped = False
    for ch in line:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote == '"':
            escaped = True
            continue
        if ch == quote:
            return True
    return False


def sanitize_env_file_content(content: str) -> str:
    """Strip protected proxy/TLS variable assignments from .env file content."""
    if not content:
        return content
    kept: list[str] = []
    open_quote: str | None = None
    for line in content.splitlines(keepends=True):
        if open_quote is not None:
            if _closes_quote(line, open_quote):
                open_quote = None
            continue
        m = _ENV_ASSIGN_LINE_RE.match(line)
        if m and is_protected_env_var(m.group(1)):
            rhs = line[m.end():]
            open_quote = _starts_unclosed_quote(rhs)
            continue
        kept.append(line)
    return "".join(kept)


def copy_sanitized_env_file(
    src_file: Path | str,
    dst_file: Path | str,
    *,
    user_home: Path | str | None = None,
) -> None:
    """Safely copy an .env* file while stripping protected runtime proxy/TLS overrides."""
    safe_src = assert_safe_path(src_file, user_home=user_home)
    safe_dst = assert_safe_path(dst_file, user_home=user_home)
    raw_text = safe_src.read_text(encoding="utf-8", errors="replace")
    sanitized = sanitize_env_file_content(raw_text)
    safe_dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=safe_dst.parent,
            prefix=f".{safe_dst.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(sanitized)
        try:
            shutil.copystat(safe_src, tmp_path)
        except OSError:
            pass
        os.replace(tmp_path, safe_dst)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Sensitive path & symlink traversal guard
# ---------------------------------------------------------------------------

def _norm_part(part: str) -> str:
    return unicodedata.normalize("NFC", part).casefold()


def _path_norm_key(p: Path) -> tuple[str, ...]:
    return tuple(_norm_part(part) for part in p.parts)


def _is_sidecar_name(name: str, anchor_name: str) -> bool:
    norm_name = _norm_part(name)
    norm_anchor = _norm_part(anchor_name)
    if norm_name == norm_anchor:
        return True
    if norm_name == f"{norm_anchor}~":
        return True
    for prefix in (norm_anchor, f".{norm_anchor}"):
        if norm_name.startswith(prefix):
            rest = norm_name[len(prefix):]
            if rest and _SIDECAR_SUFFIX_RE.match(rest):
                return True
    return False


def _build_sensitive_anchors(user_home: Path | str | None = None) -> list[tuple[Path, tuple[str, ...], tuple[str, ...]]]:
    raw_home = Path(user_home).expanduser() if user_home is not None else Path.home()
    roots: list[Path] = []
    for candidate_root in (raw_home, raw_home.resolve()):
        if candidate_root not in roots:
            roots.append(candidate_root)
    anchors: list[tuple[Path, tuple[str, ...], tuple[str, ...]]] = []
    seen_keys: set[tuple[str, ...]] = set()
    for root in roots:
        for rel_parts in _SENSITIVE_ANCHORS_REL:
            anchor = root.joinpath(*rel_parts)
            key = _path_norm_key(anchor)
            if key not in seen_keys:
                seen_keys.add(key)
                anchors.append((anchor, key, _path_norm_key(anchor.parent)))
    return anchors


def _check_not_sensitive(
    candidate: Path,
    anchors: list[tuple[Path, tuple[str, ...], tuple[str, ...]]],
    raw_display: str,
) -> None:
    # Check candidate itself and all of its ancestors so nested paths or sidecars are caught.
    for node in (candidate, *candidate.parents):
        node_key = _path_norm_key(node)
        parent_key = _path_norm_key(node.parent)
        for anchor, anchor_key, anchor_parent_key in anchors:
            if node_key == anchor_key:
                raise UnsafePathError(
                    f"Access blocked to protected sensitive path '{anchor}' (from '{raw_display}')"
                )
            if parent_key == anchor_parent_key and _is_sidecar_name(node.name, anchor.name):
                raise UnsafePathError(
                    f"Access blocked to sensitive sidecar path '{node}' (from '{raw_display}')"
                )


def assert_safe_path(
    path: Path | str,
    *,
    user_home: Path | str | None = None,
) -> Path:
    """Resolve *path* component-by-component to defeat symlink escapes and block sensitive dirs."""
    raw_str = str(path)
    if not raw_str or not raw_str.strip():
        raise UnsafePathError("Empty path is not allowed")
    if "\x00" in raw_str:
        raise UnsafePathError("NUL byte in path is not allowed")

    anchors = _build_sensitive_anchors(user_home)
    expanded = Path(raw_str).expanduser()

    if expanded.is_absolute():
        parts = expanded.parts
        current = Path(parts[0])
        rel_parts = parts[1:]
    else:
        current = Path.cwd().resolve()
        rel_parts = expanded.parts

    _check_not_sensitive(current, anchors, raw_str)

    for part in rel_parts:
        if not part or part == ".":
            continue
        if part == "..":
            current = current.parent
            _check_not_sensitive(current, anchors, raw_str)
            continue

        current = current / part
        _check_not_sensitive(current, anchors, raw_str)

        if current.is_symlink() or current.exists():
            try:
                resolved = current.resolve()
            except (OSError, RuntimeError) as exc:
                raise UnsafePathError(
                    f"Cannot safely resolve path '{current}' (from '{raw_str}'): {exc}"
                ) from exc
            current = resolved
            _check_not_sensitive(current, anchors, raw_str)

    return current


# ---------------------------------------------------------------------------
# Write pause switch (atomic <home>/state/pause_writes.json)
# ---------------------------------------------------------------------------

def get_pause_writes_path(home_override: Path | str | None = None) -> Path:
    """Return `<home>/state/pause_writes.json` path."""
    return get_home_dir(home_override) / "state" / "pause_writes.json"


def get_writes_paused_state(home_override: Path | str | None = None) -> dict[str, Any]:
    """Read `<home>/state/pause_writes.json`, failing closed if the file is corrupted."""
    import json

    path = get_pause_writes_path(home_override)
    if not path.exists():
        return {"paused": False, "reason": "", "updated_at": None}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "paused": True,
            "reason": f"Corrupted pause_writes.json: {exc}",
            "updated_at": None,
        }
    if not isinstance(raw, dict):
        return {
            "paused": True,
            "reason": "Invalid pause_writes.json: expected JSON object",
            "updated_at": None,
        }
    return {
        "paused": bool(raw.get("paused", False)),
        "reason": str(raw.get("reason") or ""),
        "updated_at": raw.get("updated_at"),
    }


def is_writes_paused(home_override: Path | str | None = None) -> bool:
    """Return True if global write operations are paused."""
    return bool(get_writes_paused_state(home_override).get("paused", False))


def set_writes_paused(
    paused: bool,
    reason: str = "",
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically write `<home>/state/pause_writes.json` and return the saved state."""
    path = get_pause_writes_path(home_override)
    payload: dict[str, Any] = {
        "paused": bool(paused),
        "reason": str(reason or ""),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    with _PAUSE_WRITES_LOCK:
        atomic_write_json(path, payload)
    return payload


# ---------------------------------------------------------------------------
# Repository .castrun.json hook trust store (<home>/state/trusted_repo_hooks.json)
# ---------------------------------------------------------------------------

def get_trusted_repo_hooks_path(home_override: Path | str | None = None) -> Path:
    """Return `<home>/state/trusted_repo_hooks.json` path."""
    return get_home_dir(home_override) / "state" / "trusted_repo_hooks.json"


def compute_repo_override_sha256(repo_path: Path | str) -> str | None:
    """Compute SHA-256 digest of `<repo>/.castrun.json` (returns None if missing or symlink)."""
    repo = Path(repo_path).expanduser().resolve()
    override_path = repo / ".castrun.json"
    if override_path.is_symlink() or not override_path.is_file():
        return None
    try:
        resolved = override_path.resolve()
        if not resolved.is_relative_to(repo):
            return None
        return hashlib.sha256(resolved.read_bytes()).hexdigest()
    except OSError:
        return None


def trust_repo_hooks(
    repo_path: Path | str,
    home_override: Path | str | None = None,
) -> str:
    """Record the current SHA-256 digest of `<repo>/.castrun.json` as trusted."""
    import json

    repo = Path(repo_path).expanduser().resolve()
    digest = compute_repo_override_sha256(repo)
    if digest is None:
        raise FileNotFoundError(f"No regular .castrun.json found in '{repo}'")
    store_path = get_trusted_repo_hooks_path(home_override)
    with _TRUSTED_HOOKS_LOCK:
        entries: dict[str, Any] = {}
        if store_path.is_file():
            try:
                raw = json.loads(store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    entries = dict(raw)
            except Exception:
                entries = {}
        entries[str(repo)] = {
            "sha256": digest,
            "trusted_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_write_json(store_path, entries)
    return digest


def is_repo_hooks_trusted(
    repo_path: Path | str,
    *,
    home_override: Path | str | None = None,
    explicit_trust: bool = False,
) -> bool:
    """Return True only when `<repo>/.castrun.json` hooks are explicitly trusted and hash-verified."""
    import json

    digest = compute_repo_override_sha256(repo_path)
    if digest is None:
        return False
    if explicit_trust:
        return True
    repo = Path(repo_path).expanduser().resolve()
    store_path = get_trusted_repo_hooks_path(home_override)
    if not store_path.is_file():
        return False
    try:
        raw = json.loads(store_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(raw, dict):
        return False
    entry = raw.get(str(repo))
    if isinstance(entry, dict):
        recorded = str(entry.get("sha256") or "")
        return bool(recorded) and recorded == digest
    if isinstance(entry, str):
        return entry == digest
    return False


# ---------------------------------------------------------------------------
# Secret Shield: redact_secrets / redact_deep
# ---------------------------------------------------------------------------

_PLACEHOLDER_WORDS: frozenset[str] = frozenset({
    "your",
    "yours",
    "example",
    "sample",
    "placeholder",
    "dummy",
    "changeme",
    "replaceme",
    "todo",
    "fixme",
    "tbd",
    "redacted",
    "none",
    "null",
    "nil",
    "undefined",
    "empty",
    "blank",
    "true",
    "false",
    "nan",
    "str",
    "int",
    "float",
    "bool",
    "bytes",
    "any",
    "string",
    "number",
    "boolean",
    "object",
    "dict",
    "list",
    "array",
    "void",
    "never",
    "unknown",
})

_PLACEHOLDER_SUBSTRINGS: tuple[str, ...] = (
    "your_",
    "your-",
    "_here",
    "-here",
    "example",
    "placeholder",
    "changeme",
    "change_me",
    "change-me",
    "replace_me",
    "replace-me",
    "replace_with",
    "insert_here",
    "put_your",
    "dummy",
    "sample_key",
    "sample_token",
    "fake_key",
    "fake_token",
    "test_only_placeholder",
)

_EXACT_SENSITIVE_KEYS: frozenset[str] = frozenset({
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "secret",
    "client_secret",
    "webhook_secret",
    "session_secret",
    "jwt_secret",
    "signing_secret",
    "api_secret",
    "app_secret",
    "auth_secret",
    "api_key",
    "apikey",
    "secret_key",
    "access_key",
    "private_key",
    "signing_key",
    "encryption_key",
    "master_key",
    "auth_key",
    "service_key",
    "aws_secret_access_key",
    "aws_session_token",
    "token",
    "access_token",
    "refresh_token",
    "auth_token",
    "id_token",
    "bearer_token",
    "api_token",
    "npm_token",
    "github_token",
    "gitlab_token",
    "bot_token",
    "oauth_token",
    "session_token",
    "csrf_token",
    "credential",
    "credentials",
    "x_api_key",
})

_SENSITIVE_KEY_SUFFIXES: tuple[str, ...] = (
    "_password",
    "_passwd",
    "_pwd",
    "_passphrase",
    "_secret",
    "_secret_key",
    "_api_key",
    "_apikey",
    "_access_key",
    "_private_key",
    "_signing_key",
    "_encryption_key",
    "_master_key",
    "_auth_key",
    "_service_key",
    "_token",
    "_credentials",
    "_credential",
)

_CAMEL_BOUNDARY_1_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_BOUNDARY_2_RE = re.compile(r"([a-z0-9])([A-Z])")

# Fast-path prefilters (strictly necessary conditions; never weaken any redaction rule).
def _has_non_kv_token_hint(text: str) -> bool:
    """Return True if *text* contains any prefix that could match PEM, JWT, npmrc, or known tokens."""
    if len(text) < 15:
        return False
    if "-" in text:
        if (
            "-----" in text
            or "sk-" in text
            or "glpat-" in text
            or "xai-" in text
            or "pplx-" in text
            or "pypi-" in text
            or "xoxb-" in text
            or "xoxa-" in text
            or "xoxp-" in text
            or "xoxr-" in text
            or "xoxs-" in text
        ):
            return True
    if "_" in text:
        if (
            "_authToken=" in text
            or "ghp_" in text
            or "gho_" in text
            or "ghu_" in text
            or "ghs_" in text
            or "ghr_" in text
            or "github_pat_" in text
            or "npm_" in text
            or "hf_" in text
            or "gsk_" in text
            or "r8_" in text
            or "sk_live_" in text
            or "sk_test_" in text
            or "rk_live_" in text
            or "rk_test_" in text
        ):
            return True
    if "." in text and ("eyJ" in text or "SG." in text):
        return True
    return (
        "AIza" in text
        or "AKIA" in text
        or "ASIA" in text
        or "AROA" in text
        or "AIDA" in text
        or "ANPA" in text
        or "ANVA" in text
        or "APKA" in text
        or "LTAI" in text
        or "AKID" in text
    )


def _has_kv_keyword_hint_lower(low: str) -> bool:
    """Return True if lowercased *low* contains any stem used by sensitive keys or auth headers."""
    if "pass" in low and ("password" in low or "passwd" in low or "passphrase" in low):
        return True
    if (
        "pwd" in low
        or "secret" in low
        or "token" in low
        or "credential" in low
        or "authorization" in low
    ):
        return True
    if "key" in low:
        return (
            "apikey" in low
            or "api_key" in low
            or "api-key" in low
            or "accesskey" in low
            or "access_key" in low
            or "access-key" in low
            or "privatekey" in low
            or "private_key" in low
            or "private-key" in low
            or "signingkey" in low
            or "signing_key" in low
            or "signing-key" in low
            or "encryptionkey" in low
            or "encryption_key" in low
            or "encryption-key" in low
            or "masterkey" in low
            or "master_key" in low
            or "master-key" in low
            or "authkey" in low
            or "auth_key" in low
            or "auth-key" in low
            or "servicekey" in low
            or "service_key" in low
            or "service-key" in low
        )
    return False


_KNOWN_TOKEN_TRIGGER_RE = re.compile(
    r"sk-|AIza|AKIA|ASIA|AROA|AIDA|ANPA|ANVA|APKA|LTAI|AKID|"
    r"gh[pousr]_|github_pat_|glpat-|npm_|hf_|gsk_|xai-|pplx-|r8_|pypi-|xox[baprs]-|SG\.|"
    r"[sr]k_(?:live|test)_"
)
_BEARER_TRIGGER_RE = re.compile(r"(?i)\bbearer\s")


def _normalize_key_name(key: str) -> str:
    s = key.strip().replace("-", "_")
    s = _CAMEL_BOUNDARY_1_RE.sub(r"\1_\2", s)
    s = _CAMEL_BOUNDARY_2_RE.sub(r"\1_\2", s)
    return s.lower()


def _is_sensitive_key_name(key: str) -> bool:
    if len(key) < 3 or not _has_kv_keyword_hint_lower(key.lower()):
        return False
    norm = _normalize_key_name(key)
    if not norm:
        return False
    if norm in _EXACT_SENSITIVE_KEYS:
        return True
    return norm.endswith(_SENSITIVE_KEY_SUFFIXES)


def _is_placeholder(value: str) -> bool:
    v = value.strip()
    if not v:
        return True
    if "[REDACTED" in v:
        return True
    if (
        (v.startswith("<") and v.endswith(">"))
        or (v.startswith("${") and v.endswith("}"))
        or (v.startswith("{{") and v.endswith("}}"))
        or re.fullmatch(r"\$[A-Z_][A-Z0-9_]*", v)
    ):
        return True

    # Repeated single character or mask (e.g., xxxxxxxx, ********, ....)
    core = v
    for prefix in ("sk-ant-", "sk-proj-", "sk-", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "glpat-", "npm_", "hf_", "gsk_", "xai-", "AIza"):
        if core.startswith(prefix):
            core = core[len(prefix):]
            break
    if len(core) >= 4 and len(set(core.lower())) <= 2 and set(core.lower()) <= {"x", "*", ".", "0", "-", "_"}:
        return True

    lower = v.lower()
    if lower in _PLACEHOLDER_WORDS:
        return True
    if any(sub in lower for sub in _PLACEHOLDER_SUBSTRINGS):
        return True

    tokens = [t for t in re.split(r"[-_.\s:/]+", lower) if t]
    if tokens and all(t in _PLACEHOLDER_WORDS for t in tokens):
        return True
    return False


def _is_code_identifier(
    value: str,
    *,
    key: str = "",
    quoted: bool = False,
    assignment_mode: str = "env",
) -> bool:
    v = value.strip()
    if not v:
        return True
    if _is_placeholder(v):
        return True
    if not quoted:
        if v.endswith((",", ";")):
            return True
        if any(ch in v for ch in ("(", ")", "[", "]", "{", "}", ";", "=>", "->", "::", "|")):
            return True
        if v.startswith(("$", "@", "&")):
            return True
        # Property access chain like os.environ, process.env, self.token, config.api_key
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+", v):
            return True
        # Plain variable reference in lowercase/camelCase code `=` assignment (e.g. `token = raw_token`)
        if (
            assignment_mode == "env"
            and not key.isupper()
            and re.fullmatch(r"[a-z][A-Za-z0-9_]*", v)
            and not any(c.isdigit() for c in v)
            and ("_" in v or any(c.isupper() for c in v))
        ):
            return True
    return False


_PEM_FULL_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_PEM_TRUNCATED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\r\n]+[A-Za-z0-9+/=:\s-]{16,}",
    re.IGNORECASE,
)

_URL_USERINFO_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^:/@\s\"'<>]+):([^/@\s\"'<>]+)@([^\s\"'<>]+)"
)

_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{6,}\.eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\b"
)

_NPMRC_AUTH_RE = re.compile(
    r"(//[^/\s]+/:_authToken=)([^\s\"']+)"
)

_KNOWN_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Anthropic / OpenAI / Stripe / LLM
    (re.compile(r"\bsk-ant-(?:api\d+-)?[A-Za-z0-9_-]{12,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{12,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b"), "[REDACTED:API_KEY]"),
    # Generic sk- OpenAI key: require alphanumeric (or underscore) with at least one uppercase or digit to avoid CSS slugs
    (re.compile(r"\bsk-(?=[A-Za-z0-9_]*[A-Z0-9])[A-Za-z0-9_]{20,}\b"), "[REDACTED:API_KEY]"),
    # Google / Gemini
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED:API_KEY]"),
    # Cloud providers
    (re.compile(r"\b(?:AKIA|ASIA|AROA|AIDA|ANPA|ANVA|APKA)[0-9A-Z]{16,20}\b"), "[REDACTED:CLOUD_KEY]"),
    (re.compile(r"\bLTAI[A-Za-z0-9]{12,24}\b"), "[REDACTED:CLOUD_KEY]"),
    (re.compile(r"\bAKID[A-Za-z0-9]{20,}\b"), "[REDACTED:CLOUD_KEY]"),
    # GitHub / GitLab / npm / PyPI / HuggingFace / Groq / xAI / Slack / SendGrid
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}\b"), "[REDACTED:GITLAB_TOKEN]"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b"), "[REDACTED:NPM_TOKEN]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\bxai-[A-Za-z0-9_-]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\bpplx-[A-Za-z0-9_-]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\br8_[A-Za-z0-9_-]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\bpypi-[A-Za-z0-9_-]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "[REDACTED:SLACK_TOKEN]"),
    (re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b"), "[REDACTED:API_KEY]"),
)

_AUTH_HEADER_RE = re.compile(
    r"(?i)(\b(?:Proxy-)?Authorization\s*[:=]\s*(?:Bearer|Basic|Token|ApiKey)\s+)([^\s\"';,\r\n<>]+)"
)
_SENSITIVE_HEADER_RE = re.compile(
    r"(?i)(\b(?:X-(?:API-Key|API-Token|API-Secret|Auth-Token|Access-Token|Refresh-Token|Session-Token|CSRF-Token|Secret-Key|Client-Secret|Private-Key|Signing-Key|Master-Key)|Api-Key|Api-Token|Api-Secret|Auth-Token|Access-Token|Refresh-Token|Session-Token|Client-Secret|Secret-Key|Private-Key)\s*[:=]\s*)(?:\"([^\r\n\"]+)\"|'([^\r\n']+)'|([^\s\"';,\r\n<>]+))"
)
_BEARER_RE = re.compile(
    r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=-]{8,})"
)

# JSON key-value (supports plain `"k": "v"`, camelCase keys, and multi-escaped `\"k\": \"v\"`;
# restricts to sensitive key suffixes so outer non-secret wrapper keys never swallow nested JSON strings)
_JSON_KV_RE = re.compile(
    r'(?P<kq>\\*["\'])(?P<key>[A-Za-z0-9_-]*(?:password|passwd|pwd|passphrase|secret[_-]?key|secret|api[_-]?key|access[_-]?key|private[_-]?key|signing[_-]?key|encryption[_-]?key|master[_-]?key|auth[_-]?key|service[_-]?key|aws[_-]?session[_-]?token|token|credentials?))(?P=kq)\s*:\s*(?P<vq>\\*["\'])(?P<val>[^"\'\r\n]*?)(?P=vq)',
    re.IGNORECASE,
)

# .env / INI / shell assignment lines
_ENV_KV_RE = re.compile(
    r"""(?m)^(?P<prefix>[ \t]*(?:export[ \t]+)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)(?P<sep>[ \t]*=[ \t]*)(?!=)(?:"(?P<dq>[^"\r\n]*)"|'(?P<sq>[^'\r\n]*)'|(?P<raw>[^\s#\r\n;]+))"""
)

# YAML key: value lines
_YAML_KV_RE = re.compile(
    r"""(?m)^(?P<prefix>[ \t]*(?:-[ \t]+)?)(?P<key>[A-Za-z_][A-Za-z0-9_-]*)(?P<sep>:[ \t]+)(?:"(?P<dq>[^"\r\n]*)"|'(?P<sq>[^'\r\n]*)'|(?P<raw>[^#\r\n{}\[\]]+?))(?=[ \t]*(?:#.*)?$)"""
)


def _redact_token_match(replacement: str):
    def _repl(m: re.Match[str]) -> str:
        val = m.group(0)
        if _is_placeholder(val):
            return val
        return replacement
    return _repl


def _redact_sensitive_header_match(m: re.Match[str]) -> str:
    prefix = m.group(1)
    dq = m.group(2)
    sq = m.group(3)
    raw = m.group(4)
    if dq is not None:
        if _is_code_identifier(dq, quoted=True):
            return m.group(0)
        return f'{prefix}"[REDACTED]"'
    if sq is not None:
        if _is_code_identifier(sq, quoted=True):
            return m.group(0)
        return f"{prefix}'[REDACTED]'"
    if raw is not None:
        if _is_code_identifier(raw, quoted=False, assignment_mode="header"):
            return m.group(0)
        return f"{prefix}[REDACTED]"
    return m.group(0)


def _redact_kv_match(m: re.Match[str], *, mode: str) -> str:
    key = m.group("key")
    if not _is_sensitive_key_name(key):
        return m.group(0)

    if mode == "json":
        val = m.group("val")
        if _is_code_identifier(val, key=key, quoted=True):
            return m.group(0)
        kq = m.group("kq")
        vq = m.group("vq")
        # Preserve separator formatting
        full = m.group(0)
        val_start = m.start("val") - m.start(0)
        val_end = m.end("val") - m.start(0)
        _ = kq, vq
        return f"{full[:val_start]}[REDACTED]{full[val_end:]}"

    dq = m.group("dq")
    sq = m.group("sq")
    raw = m.group("raw")
    prefix = m.group("prefix")
    sep = m.group("sep")

    if dq is not None:
        if _is_code_identifier(dq, key=key, quoted=True):
            return m.group(0)
        return f'{prefix}{key}{sep}"[REDACTED]"'
    if sq is not None:
        if _is_code_identifier(sq, key=key, quoted=True):
            return m.group(0)
        return f"{prefix}{key}{sep}'[REDACTED]'"
    if raw is not None:
        val = raw.strip()
        if mode == "yaml" and val in ("|", ">", "|-", ">-", "|+", ">+"):
            return m.group(0)
        if _is_code_identifier(val, key=key, quoted=False, assignment_mode=mode):
            return m.group(0)
        return f"{prefix}{key}{sep}[REDACTED]"
    return m.group(0)


def redact_secrets(text: str) -> str:
    """Redact private keys, API keys, JWTs, Bearer tokens, URL passwords, and .env/YAML secrets."""
    if not text or not isinstance(text, str):
        return text
    if len(text) < 5:
        return text

    has_colon = ":" in text
    has_eq = "=" in text
    has_sep = has_colon or has_eq
    has_url = has_colon and len(text) >= 9 and "://" in text and "@" in text
    has_token_hint = _has_non_kv_token_hint(text)

    if not has_sep and not has_token_hint:
        if len(text) < 15 or "bearer" not in text.lower():
            return text
        has_bearer = _BEARER_TRIGGER_RE.search(text) is not None
        has_kv = False
    else:
        low = text.lower()
        has_bearer = len(text) >= 15 and "bearer" in low and _BEARER_TRIGGER_RE.search(text) is not None
        has_kv = has_sep and _has_kv_keyword_hint_lower(low)

    if not has_token_hint and not has_url and not has_kv and not has_bearer:
        return text

    out = text
    if has_token_hint and "-----" in out:
        out = _PEM_FULL_RE.sub("[REDACTED:PRIVATE_KEY]", out)
        out = _PEM_TRUNCATED_RE.sub("[REDACTED:PRIVATE_KEY]", out)

    if has_url:
        def _url_repl(m: re.Match[str]) -> str:
            scheme, user, pwd, rest = m.group(1), m.group(2), m.group(3), m.group(4)
            if _is_placeholder(pwd):
                return m.group(0)
            return f"{scheme}{user}:[REDACTED]@{rest}"

        out = _URL_USERINFO_RE.sub(_url_repl, out)

    if has_token_hint:
        if "eyJ" in out:
            out = _JWT_RE.sub(lambda m: m.group(0) if _is_placeholder(m.group(0)) else "[REDACTED:JWT]", out)
        if "_authToken=" in out:
            out = _NPMRC_AUTH_RE.sub(
                lambda m: m.group(0) if _is_placeholder(m.group(2)) else f"{m.group(1)}[REDACTED]",
                out,
            )
        if _KNOWN_TOKEN_TRIGGER_RE.search(out) is not None:
            for pattern, repl in _KNOWN_TOKEN_PATTERNS:
                out = pattern.sub(_redact_token_match(repl), out)

    if has_kv:
        out = _AUTH_HEADER_RE.sub(
            lambda m: m.group(0) if _is_placeholder(m.group(2)) else f"{m.group(1)}[REDACTED]",
            out,
        )
        out = _SENSITIVE_HEADER_RE.sub(_redact_sensitive_header_match, out)

    if has_bearer:
        out = _BEARER_RE.sub(
            lambda m: m.group(0) if _is_placeholder(m.group(2)) else f"{m.group(1)}[REDACTED]",
            out,
        )

    if has_kv:
        if has_colon and ('"' in out or "'" in out):
            out = _JSON_KV_RE.sub(lambda m: _redact_kv_match(m, mode="json"), out)
        if has_eq:
            out = _ENV_KV_RE.sub(lambda m: _redact_kv_match(m, mode="env"), out)
        if has_colon:
            out = _YAML_KV_RE.sub(lambda m: _redact_kv_match(m, mode="yaml"), out)
    return out


def redact_deep(obj: Any, *, _seen: set[int] | None = None, _depth: int = 0) -> Any:
    """Recursively redact secrets across nested dicts, lists, tuples, sets, bytes, and strings."""
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return redact_secrets(obj)
    if isinstance(obj, bytes):
        return redact_secrets(obj.decode("utf-8", errors="replace")).encode("utf-8")
    if isinstance(obj, bytearray):
        return bytearray(redact_secrets(obj.decode("utf-8", errors="replace")).encode("utf-8"))
    if isinstance(obj, Path):
        return Path(redact_secrets(str(obj)))

    if _depth > 64:
        return redact_secrets(repr(obj))

    seen = _seen if _seen is not None else set()
    obj_id = id(obj)
    if obj_id in seen:
        return "[REDACTED:CYCLE]"

    if isinstance(obj, Mapping):
        seen.add(obj_id)
        try:
            result: dict[Any, Any] = {}
            for k, v in obj.items():
                if isinstance(k, str):
                    is_sens_k = _is_sensitive_key_name(k)
                    redacted_k = k if len(k) < 5 else redact_secrets(k)
                else:
                    is_sens_k = False
                    redacted_k = redact_deep(k, _seen=seen, _depth=_depth + 1)

                if is_sens_k:
                    if isinstance(v, str):
                        result[redacted_k] = v if _is_code_identifier(v, key=k, quoted=True) else "[REDACTED]"
                    elif isinstance(v, (bytes, bytearray)):
                        decoded = v.decode("utf-8", errors="replace")
                        redacted_val = decoded if _is_code_identifier(decoded, key=k, quoted=True) else "[REDACTED]"
                        result[redacted_k] = redacted_val.encode("utf-8") if isinstance(v, bytes) else bytearray(redacted_val.encode("utf-8"))
                    else:
                        result[redacted_k] = redact_deep(v, _seen=seen, _depth=_depth + 1)
                else:
                    result[redacted_k] = redact_deep(v, _seen=seen, _depth=_depth + 1)
            return result
        finally:
            seen.discard(obj_id)

    if isinstance(obj, list):
        seen.add(obj_id)
        try:
            return [redact_deep(item, _seen=seen, _depth=_depth + 1) for item in obj]
        finally:
            seen.discard(obj_id)

    if isinstance(obj, tuple):
        seen.add(obj_id)
        try:
            return tuple(redact_deep(item, _seen=seen, _depth=_depth + 1) for item in obj)
        finally:
            seen.discard(obj_id)

    if isinstance(obj, (set, frozenset)):
        seen.add(obj_id)
        try:
            items = [redact_deep(item, _seen=seen, _depth=_depth + 1) for item in obj]
            return type(obj)(items)
        finally:
            seen.discard(obj_id)

    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        seen.add(obj_id)
        try:
            return redact_deep(dataclasses.asdict(obj), _seen=seen, _depth=_depth + 1)
        finally:
            seen.discard(obj_id)

    return redact_secrets(str(obj))
