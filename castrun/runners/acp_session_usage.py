"""Pure-stdlib local session log token usage collector for ACP workers.

Recovers per-turn token usage from local session logs (currently CodeBuddy and
Gemini CLI) when an ACP server does not report usage over JSON-RPC. Supports
cursor snapshotting before ``session/prompt`` so ``session/resume`` and
``session/load`` count only newly appended steps without double-counting.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..usage import has_token_usage, merge_usage

_CODEBUDDY_SOURCE = "codebuddy_session_jsonl"
_GEMINI_SOURCE = "gemini_session_log"

_CODEBUDDY_WORKERS: frozenset[str] = frozenset({"codebuddy"})
_GEMINI_WORKERS: frozenset[str] = frozenset({"gemini-cli", "gemini"})

_USAGE_KEY_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "input_tokens",
        (
            "input_tokens",
            "inputTokens",
            "prompt_tokens",
            "promptTokens",
            "promptTokenCount",
            "prompt_token_count",
            "input",
        ),
    ),
    (
        "output_tokens",
        (
            "output_tokens",
            "outputTokens",
            "completion_tokens",
            "completionTokens",
            "candidatesTokenCount",
            "candidates_token_count",
            "output",
        ),
    ),
    (
        "cache_read_input_tokens",
        (
            "cache_read_input_tokens",
            "cacheReadInputTokens",
            "cachedContentTokenCount",
            "cached_content_token_count",
            "cached_tokens",
            "cachedTokens",
            "cacheReadTokens",
            "cachedReadTokens",
            "cached",
        ),
    ),
    (
        "cache_creation_input_tokens",
        (
            "cache_creation_input_tokens",
            "cacheCreationInputTokens",
            "cacheWriteTokens",
            "cachedWriteTokens",
            "cache_write_input_tokens",
        ),
    ),
    (
        "thinking_tokens",
        (
            "thinking_tokens",
            "thinkingTokens",
            "thoughtsTokenCount",
            "thoughts_token_count",
            "thoughtTokens",
            "thought_tokens",
            "thoughts",
        ),
    ),
    (
        "reasoning_tokens",
        (
            "reasoning_tokens",
            "reasoningTokens",
        ),
    ),
    (
        "total_tokens",
        (
            "total_tokens",
            "totalTokens",
            "totalTokenCount",
            "total_token_count",
            "total",
        ),
    ),
    (
        "total_cost_usd",
        (
            "total_cost_usd",
            "totalCostUsd",
            "cost_usd",
            "costUsd",
        ),
    ),
)


def _is_valid_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_safe_session_id(session_id: str) -> bool:
    if not session_id:
        return False
    if "/" in session_id or "\\" in session_id or ".." in session_id:
        return False
    return True


def _get_env_value(key: str, env: Mapping[str, str] | None) -> str:
    if env is not None:
        raw = env.get(key)
        if raw is not None and str(raw).strip():
            return str(raw).strip()
    raw_os = os.environ.get(key)
    return raw_os.strip() if raw_os else ""


def _resolve_codebuddy_home(env: Mapping[str, str] | None = None) -> Path:
    override = _get_env_value("CASTRUN_CODEBUDDY_HOME", env)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".codebuddy"


def _resolve_gemini_home(env: Mapping[str, str] | None = None) -> Path:
    override = _get_env_value("CASTRUN_GEMINI_HOME", env)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".gemini"


def _encode_codebuddy_cwd_candidates(cwd: str | Path | None) -> list[str]:
    """Generate candidate CodeBuddy project directory names for a working directory."""
    if cwd is None:
        return []
    raw_str = str(cwd).strip()
    if not raw_str:
        return []

    path_variants: list[str] = [raw_str]
    try:
        resolved = str(Path(raw_str).expanduser().resolve())
        if resolved not in path_variants:
            path_variants.append(resolved)
    except OSError:
        pass

    candidates: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        if val and val not in seen:
            seen.add(val)
            candidates.append(val)

    for variant in path_variants:
        norm = variant.replace("\\", "/")
        stripped = norm.lstrip("/")
        _add(stripped.replace("/", "-"))
        _add(norm.replace("/", "-"))
        _add(re.sub(r"[^A-Za-z0-9._-]", "-", stripped).strip("-"))
        _add(re.sub(r"[^A-Za-z0-9-]", "-", stripped).strip("-"))
    return candidates


def _find_codebuddy_session_file(
    session_id: str,
    cwd: str | Path | None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    if not _is_safe_session_id(session_id):
        return None
    projects_dir = _resolve_codebuddy_home(env) / "projects"
    if not projects_dir.is_dir():
        return None

    filename = f"{session_id}.jsonl"
    for encoded in _encode_codebuddy_cwd_candidates(cwd):
        candidate = projects_dir / encoded / filename
        if candidate.is_file():
            return candidate

    matches: list[Path] = []
    try:
        for child in projects_dir.iterdir():
            if not child.is_dir():
                continue
            candidate = child / filename
            if candidate.is_file():
                matches.append(candidate)
    except OSError:
        return None

    if not matches:
        return None
    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0]


def _extract_gemini_session_id_from_file(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if path.suffix.lower() == ".json":
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return ""
        if isinstance(obj, dict):
            return str(obj.get("sessionId") or obj.get("session_id") or "")
        return ""
    for line in text.splitlines()[:10]:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            sid = obj.get("sessionId") or obj.get("session_id")
            if sid:
                return str(sid)
    return ""


def _find_gemini_session_file(
    session_id: str,
    *,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    if not _is_safe_session_id(session_id):
        return None
    tmp_dir = _resolve_gemini_home(env) / "tmp"
    if not tmp_dir.is_dir():
        return None

    direct_matches: list[Path] = []
    short_matches: list[Path] = []
    short_id = session_id[:8] if len(session_id) >= 8 else ""

    try:
        for proj_dir in tmp_dir.iterdir():
            if not proj_dir.is_dir():
                continue
            chats_dir = proj_dir / "chats"
            if not chats_dir.is_dir():
                continue
            for entry in chats_dir.iterdir():
                if not entry.is_file():
                    continue
                suffix = entry.suffix.lower()
                if suffix not in (".json", ".jsonl"):
                    continue
                name = entry.name
                if session_id in name:
                    direct_matches.append(entry)
                elif short_id and short_id in name:
                    short_matches.append(entry)
    except OSError:
        return None

    if direct_matches:
        direct_matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return direct_matches[0]

    if short_matches:
        short_matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for candidate in short_matches:
            file_sid = _extract_gemini_session_id_from_file(candidate)
            if file_sid == session_id:
                return candidate
        return short_matches[0]

    return None


def _normalize_usage_mapping(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    for dst, aliases in _USAGE_KEY_MAP:
        for key in aliases:
            val = raw.get(key)
            if _is_valid_number(val):
                out[dst] = val
                break
    return out


def _sum_detail_field(details: Any, field_names: tuple[str, ...]) -> int | float | None:
    if isinstance(details, Mapping):
        for fname in field_names:
            val = details.get(fname)
            if _is_valid_number(val):
                return val
        return None
    if isinstance(details, list):
        total: int | float = 0
        found = False
        for item in details:
            if not isinstance(item, Mapping):
                continue
            for fname in field_names:
                val = item.get(fname)
                if _is_valid_number(val):
                    total += val
                    found = True
                    break
        return total if found else None
    return None


def _extract_provider_detail_tokens(provider_usage: Mapping[str, Any]) -> dict[str, Any]:
    extra: dict[str, Any] = {}

    reasoning = _sum_detail_field(
        provider_usage.get("outputTokensDetails")
        or provider_usage.get("output_tokens_details")
        or provider_usage.get("completion_tokens_details"),
        ("reasoning_tokens", "reasoningTokens", "thinking_tokens", "thinkingTokens"),
    )
    if reasoning is None:
        val = provider_usage.get("completion_thinking_tokens")
        if _is_valid_number(val):
            reasoning = val
    if _is_valid_number(reasoning) and reasoning > 0:
        extra["reasoning_tokens"] = reasoning

    cached = _sum_detail_field(
        provider_usage.get("inputTokensDetails")
        or provider_usage.get("input_tokens_details")
        or provider_usage.get("prompt_tokens_details"),
        ("cached_tokens", "cachedTokens", "cache_read_input_tokens"),
    )
    if cached is None:
        val = provider_usage.get("prompt_cache_hit_tokens")
        if _is_valid_number(val):
            cached = val
    if _is_valid_number(cached) and cached > 0:
        extra["cache_read_input_tokens"] = cached

    cache_write = provider_usage.get("prompt_cache_write_tokens")
    if _is_valid_number(cache_write) and cache_write > 0:
        extra["cache_creation_input_tokens"] = cache_write

    return extra


def _extract_codebuddy_line_usage(obj: Mapping[str, Any]) -> dict[str, Any]:
    """Extract normalized token usage from a single CodeBuddy JSONL object."""
    usage: dict[str, Any] = {}

    # 1. Primary sources: top-level usage or message.usage
    top_usage = _normalize_usage_mapping(obj.get("usage"))
    msg = obj.get("message")
    msg_usage = _normalize_usage_mapping(msg.get("usage")) if isinstance(msg, Mapping) else {}

    if has_token_usage(top_usage):
        usage.update(top_usage)
    if has_token_usage(msg_usage):
        for k, v in msg_usage.items():
            usage.setdefault(k, v)

    # 2. Secondary / detail sources inside providerData
    prov = obj.get("providerData")
    if isinstance(prov, Mapping):
        for sub_key in ("usage", "rawUsage"):
            sub = prov.get(sub_key)
            if not isinstance(sub, Mapping):
                continue
            if not has_token_usage(usage):
                sub_norm = _normalize_usage_mapping(sub)
                if has_token_usage(sub_norm):
                    usage.update(sub_norm)
            if has_token_usage(usage):
                detail_extra = _extract_provider_detail_tokens(sub)
                for k, v in detail_extra.items():
                    if k not in usage:
                        usage[k] = v

    return usage if has_token_usage(usage) else {}


def _extract_codebuddy_call_key(
    obj: Mapping[str, Any],
    usage: Mapping[str, Any],
    line_index: int,
) -> tuple[Any, ...]:
    """Return a stable per-LLM-call deduplication key for a CodeBuddy JSONL line."""
    prov = obj.get("providerData")
    if isinstance(prov, Mapping):
        prov_msg_id = prov.get("messageId") or prov.get("message_id")
        if isinstance(prov_msg_id, str) and prov_msg_id.strip():
            return ("prov_msg", prov_msg_id.strip())
        step_seq = prov.get("stepSeq")
        if step_seq is not None and not isinstance(step_seq, bool):
            conv_req = prov.get("conversationRequestId") or prov.get("traceId")
            if isinstance(conv_req, str) and conv_req.strip():
                return ("prov_step", conv_req.strip(), str(step_seq))
        for k in ("responseId", "response_id", "requestId", "request_id"):
            val = prov.get(k)
            if isinstance(val, str) and val.strip():
                return ("prov_req", val.strip())

    msg = obj.get("message")
    if isinstance(msg, Mapping):
        msg_id = msg.get("id")
        if isinstance(msg_id, str) and msg_id.strip():
            return ("msg_id", msg_id.strip())

    for k in ("requestId", "request_id", "responseId", "response_id", "messageId", "message_id"):
        val = obj.get(k)
        if isinstance(val, str) and val.strip():
            return ("top_req", val.strip())

    # Fallback: consecutive function_call entries emitted at the exact same timestamp
    # with identical usage belong to the same LLM call.
    if str(obj.get("type") or "").strip().lower() == "function_call":
        ts = obj.get("timestamp")
        if ts is not None and str(ts).strip():
            sig = tuple(sorted((k, usage[k]) for k in usage))
            return ("fc_ts", str(ts).strip(), sig)

    return ("line", line_index)


def _extract_gemini_entry_usage(obj: Mapping[str, Any]) -> dict[str, Any]:
    """Extract normalized token usage from a Gemini CLI message or JSONL line."""
    containers: list[Any] = [
        obj.get("tokens"),
        obj.get("usageMetadata"),
        obj.get("usage_metadata"),
        obj.get("usage"),
    ]
    msg = obj.get("message")
    if isinstance(msg, Mapping):
        containers.extend(
            [
                msg.get("tokens"),
                msg.get("usageMetadata"),
                msg.get("usage_metadata"),
                msg.get("usage"),
            ]
        )

    out: dict[str, Any] = {}
    for container in containers:
        norm = _normalize_usage_mapping(container)
        if not norm:
            continue
        for k, v in norm.items():
            out.setdefault(k, v)
    return out if has_token_usage(out) else {}


def _extract_gemini_call_key(obj: Mapping[str, Any], index: int) -> tuple[Any, ...]:
    for k in ("id", "messageId", "message_id", "responseId", "response_id", "requestId", "request_id"):
        val = obj.get(k)
        if isinstance(val, str) and val.strip():
            return ("gemini_id", val.strip())
    msg = obj.get("message")
    if isinstance(msg, Mapping):
        mid = msg.get("id")
        if isinstance(mid, str) and mid.strip():
            return ("gemini_msg_id", mid.strip())
    return ("gemini_idx", index)


def snapshot_session_cursor(
    worker_name: str,
    session_id: str | None,
    cwd: str | Path | None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Snapshot the current local session log offset before sending ``session/prompt``.

    Returns an opaque cursor dict suitable for passing into
    :func:`collect_local_session_usage`. Never raises on missing or malformed files.
    """
    worker = (worker_name or "").strip().lower()
    sid = (session_id or "").strip()
    if not sid:
        return {}

    try:
        if worker in _CODEBUDDY_WORKERS:
            path = _find_codebuddy_session_file(sid, cwd, env=env)
            if path is None:
                return {"worker": "codebuddy", "path": None, "offset": 0}
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            return {"worker": "codebuddy", "path": str(path), "offset": len(lines)}

        if worker in _GEMINI_WORKERS:
            path = _find_gemini_session_file(sid, env=env)
            if path is None:
                return {"worker": "gemini-cli", "path": None, "format": None, "offset": 0}
            text = path.read_text(encoding="utf-8", errors="replace")
            if path.suffix.lower() == ".jsonl":
                return {
                    "worker": "gemini-cli",
                    "path": str(path),
                    "format": "jsonl",
                    "offset": len(text.splitlines()),
                }
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("messages"), list):
                count = len(data["messages"])
            elif isinstance(data, list):
                count = len(data)
            else:
                count = 0
            return {
                "worker": "gemini-cli",
                "path": str(path),
                "format": "json",
                "offset": count,
            }
    except Exception:
        return {}

    return {}


def _collect_codebuddy_usage(
    session_id: str,
    cwd: str | Path | None,
    cursor: Mapping[str, Any] | None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    cursor_path_str = cursor.get("path") if isinstance(cursor, Mapping) else None
    path: Path | None = None
    if isinstance(cursor_path_str, str) and cursor_path_str:
        candidate = Path(cursor_path_str)
        if candidate.is_file():
            path = candidate
    if path is None:
        path = _find_codebuddy_session_file(session_id, cwd, env=env)
    if path is None or not path.is_file():
        return {}

    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start_offset = 0
    if isinstance(cursor, Mapping):
        raw_off = cursor.get("offset")
        if isinstance(raw_off, int) and not isinstance(raw_off, bool) and raw_off >= 0:
            if cursor_path_str is None or cursor_path_str == str(path):
                start_offset = raw_off if raw_off <= len(lines) else 0

    per_call_usage: dict[tuple[Any, ...], dict[str, Any]] = {}
    for idx, raw_line in enumerate(lines[start_offset:], start=start_offset):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, Mapping):
            continue
        line_usage = _extract_codebuddy_line_usage(obj)
        if not line_usage:
            continue
        call_key = _extract_codebuddy_call_key(obj, line_usage, idx)
        # Later lines in the same LLM call overwrite earlier ones so multi-function_call
        # outputs from a single request are never double-counted.
        per_call_usage[call_key] = line_usage

    if not per_call_usage:
        return {}

    accumulated: dict[str, Any] = {}
    for call_usage in per_call_usage.values():
        accumulated = merge_usage(accumulated, call_usage, accumulate=True)

    if not has_token_usage(accumulated):
        return {}
    accumulated["usage_source"] = _CODEBUDDY_SOURCE
    accumulated["llm_calls"] = len(per_call_usage)
    return accumulated


def _collect_gemini_usage(
    session_id: str,
    cursor: Mapping[str, Any] | None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    cursor_path_str = cursor.get("path") if isinstance(cursor, Mapping) else None
    path: Path | None = None
    if isinstance(cursor_path_str, str) and cursor_path_str:
        candidate = Path(cursor_path_str)
        if candidate.is_file():
            path = candidate
    if path is None:
        path = _find_gemini_session_file(session_id, env=env)
    if path is None or not path.is_file():
        return {}

    text = path.read_text(encoding="utf-8", errors="replace")
    raw_offset = cursor.get("offset") if isinstance(cursor, Mapping) else 0
    cursor_offset = (
        raw_offset
        if isinstance(raw_offset, int) and not isinstance(raw_offset, bool) and raw_offset >= 0
        else 0
    )
    same_file = cursor_path_str is None or cursor_path_str == str(path)

    entries: list[Mapping[str, Any]] = []
    if path.suffix.lower() == ".jsonl":
        lines = text.splitlines()
        start = cursor_offset if (same_file and cursor_offset <= len(lines)) else 0
        for raw_line in lines[start:]:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, Mapping):
                entries.append(obj)
    else:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            messages = data["messages"]
        elif isinstance(data, list):
            messages = data
        else:
            messages = []
        start = cursor_offset if (same_file and cursor_offset <= len(messages)) else 0
        for item in messages[start:]:
            if isinstance(item, Mapping):
                entries.append(item)

    per_call_usage: dict[tuple[Any, ...], dict[str, Any]] = {}
    for idx, entry in enumerate(entries):
        entry_usage = _extract_gemini_entry_usage(entry)
        if not entry_usage:
            continue
        call_key = _extract_gemini_call_key(entry, idx)
        per_call_usage[call_key] = entry_usage

    if not per_call_usage:
        return {}

    accumulated: dict[str, Any] = {}
    for call_usage in per_call_usage.values():
        accumulated = merge_usage(accumulated, call_usage, accumulate=True)

    if not has_token_usage(accumulated):
        return {}
    accumulated["usage_source"] = _GEMINI_SOURCE
    accumulated["llm_calls"] = len(per_call_usage)
    return accumulated


def collect_local_session_usage(
    worker_name: str,
    session_id: str | None,
    cwd: str | Path | None,
    cursor: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Collect incremental token usage appended after ``cursor`` from local ACP logs.

    Returns an empty dict when unsupported, unavailable, or on any IO/parse error.
    """
    worker = (worker_name or "").strip().lower()
    sid = (session_id or "").strip()
    if not sid:
        return {}

    try:
        if worker in _CODEBUDDY_WORKERS:
            return _collect_codebuddy_usage(sid, cwd, cursor, env=env)
        if worker in _GEMINI_WORKERS:
            return _collect_gemini_usage(sid, cursor, env=env)
    except Exception:
        return {}

    return {}
