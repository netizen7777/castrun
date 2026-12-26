"""Pure-stdlib token usage normalization, accumulation, and run-level aggregation."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

TOKEN_COUNTER_KEYS: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "thinking_tokens",
    "reasoning_tokens",
    "total_tokens",
)

ADDITIVE_NUMERIC_KEYS: tuple[str, ...] = TOKEN_COUNTER_KEYS + (
    "total_cost_usd",
    "num_turns",
    "duration_ms",
    "duration_seconds",
)

_ADDITIVE_KEY_SET: frozenset[str] = frozenset(ADDITIVE_NUMERIC_KEYS)

_SUMMARY_TOKEN_KEYS: tuple[str, ...] = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "output_tokens",
    "thinking_tokens",
    "reasoning_tokens",
)


def _is_valid_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _normalize_numeric(key: str, value: int | float) -> int | float:
    if key == "total_cost_usd":
        return round(float(value), 6)
    if isinstance(value, float):
        return round(value, 6)
    return value


def has_token_usage(usage: Any) -> bool:
    """Return True when usage contains at least one valid numeric token counter (excluding bool)."""
    if not isinstance(usage, Mapping):
        return False
    return any(_is_valid_number(usage.get(k)) for k in TOKEN_COUNTER_KEYS)


def merge_usage(
    base: Mapping[str, Any] | None,
    delta: Mapping[str, Any] | None,
    *,
    accumulate: bool = True,
) -> dict[str, Any]:
    """Merge two usage dicts via numeric accumulation or terminal overwrite.

    - When ``accumulate=True``, numeric fields in ``ADDITIVE_NUMERIC_KEYS`` are summed
      (``total_cost_usd`` rounded to 6 decimals), and non-numeric metadata fields are preserved/updated.
    - When ``accumulate=False``, ``delta`` overwrites matching fields from ``base``.
    - Whenever the merged result contains real token counts, ``acp_unavailable`` is removed.
    """
    out: dict[str, Any] = dict(base) if isinstance(base, Mapping) else {}
    if isinstance(delta, Mapping):
        for key, val in delta.items():
            if key in _ADDITIVE_KEY_SET:
                if not _is_valid_number(val):
                    continue
                if accumulate and _is_valid_number(out.get(key)):
                    out[key] = _normalize_numeric(key, out[key] + val)
                else:
                    out[key] = _normalize_numeric(key, val)
            else:
                if val is not None:
                    out[key] = val

    if has_token_usage(out):
        out.pop("acp_unavailable", None)
    return out


def _extract_task_usage_fields(item: Any) -> tuple[str, str, Mapping[str, Any]]:
    if isinstance(item, Mapping):
        src: Mapping[str, Any] = item
        if "usage" not in item and isinstance(item.get("result"), Mapping):
            src = item["result"]
        worker = str(src.get("worker") or "")
        model = str(src.get("model") or "")
        raw_usage = src.get("usage")
    else:
        worker = str(getattr(item, "worker", "") or "")
        model = str(getattr(item, "model", "") or "")
        raw_usage = getattr(item, "usage", None)
    usage: Mapping[str, Any] = raw_usage if isinstance(raw_usage, Mapping) else {}
    return worker, model, usage


def _effective_task_total_tokens(usage: Mapping[str, Any], worker: str) -> int | float:
    explicit = usage.get("total_tokens")
    if _is_valid_number(explicit):
        return explicit

    inp = usage.get("input_tokens")
    out = usage.get("output_tokens")
    cache_read = usage.get("cache_read_input_tokens")
    cache_write = usage.get("cache_creation_input_tokens")
    thinking = usage.get("thinking_tokens")
    reasoning = usage.get("reasoning_tokens")

    inp_n = inp if _is_valid_number(inp) else 0
    out_n = out if _is_valid_number(out) else 0
    cache_read_n = cache_read if _is_valid_number(cache_read) else 0
    cache_write_n = cache_write if _is_valid_number(cache_write) else 0
    thinking_n = thinking if _is_valid_number(thinking) else 0
    reasoning_n = reasoning if _is_valid_number(reasoning) else 0

    # OpenAI/Codex input_tokens already includes cached_input_tokens and output_tokens
    # already includes reasoning_output_tokens when reported without total_tokens.
    if worker.strip().lower() == "codex" and cache_read_n <= inp_n:
        return inp_n + out_n

    return inp_n + cache_read_n + cache_write_n + out_n + thinking_n + reasoning_n


def summarize_run_usage(results: Iterable[Any]) -> dict[str, Any]:
    """Aggregate task-level usage into run-level totals and (worker, model) breakdowns."""
    tasks_total = 0
    tasks_with_usage = 0
    tasks_unavailable = 0

    totals: dict[str, Any] = {
        "input_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "total_cost_usd": 0.0,
        "num_turns": 0,
    }
    groups: dict[tuple[str, str], dict[str, Any]] = {}

    for item in results:
        tasks_total += 1
        worker, model, usage = _extract_task_usage_fields(item)
        group_key = (worker, model)
        bucket = groups.get(group_key)
        if bucket is None:
            bucket = {
                "worker": worker,
                "model": model,
                "tasks": 0,
                "input_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "reasoning_tokens": 0,
                "total_tokens": 0,
                "total_cost_usd": 0.0,
            }
            groups[group_key] = bucket
        bucket["tasks"] += 1

        if has_token_usage(usage):
            tasks_with_usage += 1
            for key in _SUMMARY_TOKEN_KEYS:
                val = usage.get(key)
                if _is_valid_number(val):
                    totals[key] = _normalize_numeric(key, totals[key] + val)
                    bucket[key] = _normalize_numeric(key, bucket[key] + val)

            eff_total = _effective_task_total_tokens(usage, worker)
            if _is_valid_number(eff_total):
                totals["total_tokens"] = _normalize_numeric("total_tokens", totals["total_tokens"] + eff_total)
                bucket["total_tokens"] = _normalize_numeric("total_tokens", bucket["total_tokens"] + eff_total)

            cost = usage.get("total_cost_usd")
            if _is_valid_number(cost):
                totals["total_cost_usd"] = _normalize_numeric("total_cost_usd", totals["total_cost_usd"] + cost)
                bucket["total_cost_usd"] = _normalize_numeric("total_cost_usd", bucket["total_cost_usd"] + cost)

            turns = usage.get("num_turns")
            if _is_valid_number(turns):
                totals["num_turns"] = _normalize_numeric("num_turns", totals["num_turns"] + turns)
        elif bool(usage.get("acp_unavailable")):
            tasks_unavailable += 1

    by_worker = sorted(
        groups.values(),
        key=lambda g: (-float(g["total_tokens"]), -float(g["total_cost_usd"]), g["worker"], g["model"]),
    )

    return {
        "has_usage": tasks_with_usage > 0,
        "tasks_total": tasks_total,
        "tasks_with_usage": tasks_with_usage,
        "tasks_unavailable": tasks_unavailable,
        "totals": totals,
        "by_worker": by_worker,
    }
