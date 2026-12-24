"""Cursor (`agent`) CLI runner."""

from __future__ import annotations

import re
from typing import Any

from ..executor_rules import ensure_rule_dir, with_rule_dir
from .base import BaseRunner, ParsedEvent, RunContext, safe_json_loads

_CURSOR_MODEL_PARAMS_RE = re.compile(r"^([^\[]+)\[([^\]]*)\]$")
_CURSOR_EFFORT_SUFFIXES = (
    "-minimal",
    "-low",
    "-medium",
    "-high",
    "-xhigh",
    "-max",
    "-extra-high",
    "-low-fast",
    "-medium-fast",
    "-high-fast",
    "-xhigh-fast",
    "-max-fast",
    "-extra-high-fast",
)

CURSOR_STRIP_ENV_VARS: frozenset[str] = frozenset(
    {
        "CURSOR_CONVERSATION_ID",
        "CURSOR_REQUEST_ID",
    }
)


def _format_cursor_model(
    model: str,
    context_window: str | None = None,
    effort: str | None = None,
) -> str:
    """Apply optional Cursor bracket overrides (context/effort) without overriding explicit args."""
    match = _CURSOR_MODEL_PARAMS_RE.match(model.strip())
    if match:
        base = match.group(1)
        params: list[tuple[str, str]] = []
        for item in match.group(2).split(","):
            item = item.strip()
            if "=" in item:
                k, v = item.split("=", 1)
                params.append((k.strip(), v.strip()))
    else:
        base = model.strip()
        params = []

    existing_keys = {k.lower() for k, _ in params}
    ctx_val = (context_window or "").strip()
    if ctx_val and ctx_val.lower() != "auto" and "context" not in existing_keys:
        params.append(("context", ctx_val))

    eff_val = (effort or "").strip().lower()
    if eff_val and "effort" not in existing_keys and not base.lower().endswith(_CURSOR_EFFORT_SUFFIXES):
        params.append(("effort", eff_val))

    if not params:
        return model
    rendered = ",".join(f"{k}={v}" for k, v in params)
    return f"{base}[{rendered}]"


def _extract_cursor_usage(obj: dict[str, Any]) -> dict[str, Any]:
    """Normalize Cursor `result` usage fields to common dispatcher keys."""
    usage = obj.get("usage") or {}
    out: dict[str, Any] = {}
    if isinstance(usage, dict):
        mapping = {
            "inputTokens": "input_tokens",
            "outputTokens": "output_tokens",
            "cacheReadTokens": "cache_read_input_tokens",
            "cacheWriteTokens": "cache_creation_input_tokens",
            "reasoningTokens": "reasoning_tokens",
        }
        for src_k, dst_k in mapping.items():
            val = usage.get(src_k)
            if isinstance(val, (int, float)):
                out[dst_k] = val
    if isinstance(obj.get("duration_ms"), (int, float)):
        out["duration_ms"] = obj["duration_ms"]
    return out


class CursorRunner(BaseRunner):
    """Adapter for Cursor `agent` CLI headless stream-json execution."""

    worker_name = "cursor"

    def prepare_env(self, base_env: dict[str, str], ctx: RunContext) -> dict[str, str]:
        """Strip Cursor session vars before spawning a headless worker subprocess."""
        return {k: v for k, v in base_env.items() if k not in CURSOR_STRIP_ENV_VARS}

    def build_command(
        self,
        ctx: RunContext,
        resume_session_id: str | None = None,
    ) -> list[str]:
        cmd: list[str] = ["agent", "-p", "--output-format", "stream-json", "--trust"]
        if ctx.read_only:
            cmd.extend(["--mode", "plan"])
        else:
            cmd.append("--force")

        if ctx.model:
            cmd.extend(["--model", _format_cursor_model(ctx.model, ctx.context_window, ctx.effort)])

        cmd.extend(["--workspace", ctx.primary_dir])
        for extra_dir in with_rule_dir(ctx.add_dirs, str(ensure_rule_dir("cursor"))):
            cmd.extend(["--add-dir", extra_dir])

        if resume_session_id:
            cmd.extend(["--resume", resume_session_id])

        prompt = ctx.prompt if not ctx.prompt.startswith("-") else f"Task:\n{ctx.prompt}"
        cmd.append(prompt)
        return cmd

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        obj = safe_json_loads(raw_line)
        if obj is None:
            return None

        ev_type = obj.get("type")
        sess_id = obj.get("session_id")

        if ev_type == "system":
            return ParsedEvent(session_id=sess_id)

        if ev_type == "assistant":
            msg = obj.get("message") or {}
            content = msg.get("content") or []
            texts = [
                str(block.get("text", ""))
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            return ParsedEvent(session_id=sess_id, text_delta="".join(texts) or None)

        if ev_type == "result":
            is_err = bool(obj.get("is_error", False)) or obj.get("subtype") == "error"
            res_text = obj.get("result")
            err_msg = obj.get("error") or (str(res_text) if is_err and res_text else None)
            return ParsedEvent(
                session_id=sess_id,
                final_response=str(res_text) if res_text is not None else None,
                is_error=is_err,
                error_message=str(err_msg) if err_msg else None,
                usage=_extract_cursor_usage(obj),
            )

        if ev_type == "error":
            err = obj.get("error") or obj.get("message") or str(obj)
            return ParsedEvent(session_id=sess_id, is_error=True, error_message=str(err))

        return None
