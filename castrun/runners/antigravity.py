"""Antigravity (`agy`) CLI runner."""

from __future__ import annotations

from typing import Any

from ..executor_rules import ensure_rule_dir, with_rule_dir
from .base import BaseRunner, ParsedEvent, RunContext, safe_json_loads

_AGY_EFFORT_SUFFIXES = ("-none", "-low", "-medium", "-high", "-xhigh", "-max")


def _extract_agy_usage(res: dict[str, Any]) -> dict[str, Any]:
    """Normalize Antigravity `result` usage fields to common dispatcher keys."""
    usage = res.get("usage") or {}
    out: dict[str, Any] = {}
    if isinstance(usage, dict):
        mapping = {
            "input_tokens": "input_tokens",
            "output_tokens": "output_tokens",
            "cache_read_tokens": "cache_read_input_tokens",
            "thinking_tokens": "thinking_tokens",
            "total_tokens": "total_tokens",
        }
        for src_k, dst_k in mapping.items():
            val = usage.get(src_k)
            if isinstance(val, (int, float)):
                out[dst_k] = val
    for key in ("num_turns", "duration_seconds"):
        val = res.get(key)
        if isinstance(val, (int, float)):
            out[key] = val
    return out


class AntigravityRunner(BaseRunner):
    """Adapter for `agy` headless stream-json execution."""

    worker_name = "antigravity"

    def build_command(
        self,
        ctx: RunContext,
        resume_session_id: str | None = None,
    ) -> list[str]:
        cmd: list[str] = ["agy", "--output-format", "stream-json"]
        if ctx.read_only:
            cmd.extend(["--mode", "plan"])
        else:
            cmd.extend(["--mode", "auto", "--dangerously-skip-permissions"])

        if ctx.model:
            cmd.extend(["--model", ctx.model])

        eff = ctx.effort.strip().lower() if isinstance(ctx.effort, str) else ""
        if eff and not (ctx.model or "").strip().lower().endswith(_AGY_EFFORT_SUFFIXES):
            cmd.extend(["--effort", eff])

        for extra_dir in with_rule_dir(ctx.add_dirs, str(ensure_rule_dir("antigravity"))):
            cmd.extend(["--add-dir", extra_dir])

        if ctx.timeout_seconds and ctx.timeout_seconds > 0:
            cmd.extend(["--print-timeout", f"{ctx.timeout_seconds}s"])

        if resume_session_id:
            cmd.extend(["--resume", resume_session_id])

        # CRITICAL: `--print=<prompt>` MUST be the last option so flags before it are parsed properly
        # and prompts starting with '-' are never misinterpreted as flags.
        cmd.append(f"--print={ctx.prompt}")
        return cmd

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        obj = safe_json_loads(raw_line)
        if obj is None:
            return None

        event = obj.get("event")
        if event == "init":
            return ParsedEvent(session_id=obj.get("conversation_id"))

        if event == "step_update":
            su = obj.get("step_update") or {}
            conv_id = su.get("conversation_id")
            step_type = su.get("step_type")
            delta = su.get("text_delta") if step_type == "agent_response" else None
            return ParsedEvent(session_id=conv_id, text_delta=delta)

        if event == "result":
            res = obj.get("result") or {}
            conv_id = res.get("conversation_id")
            status = str(res.get("status", "")).upper()
            is_err = status not in ("", "SUCCESS", "OK")
            err_msg = res.get("error") or (res.get("response") if is_err else None)
            return ParsedEvent(
                session_id=conv_id,
                final_response=res.get("response"),
                is_error=is_err,
                error_message=str(err_msg) if err_msg else None,
                usage=_extract_agy_usage(res),
            )

        if event == "error":
            err = obj.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or obj)
            return ParsedEvent(is_error=True, error_message=msg)

        return None
