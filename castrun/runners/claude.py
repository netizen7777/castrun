"""Claude Code (`claude`) CLI runner."""

from __future__ import annotations

from typing import Any

from ..executor_rules import load_executor_rule
from .base import BaseRunner, ParsedEvent, RunContext, safe_json_loads

CLAUDE_STRIP_ENV_VARS: frozenset[str] = frozenset({"CLAUDECODE"})

_SKIP_MODELS: frozenset[str] = frozenset({"", "auto", "default"})


def _extract_claude_usage(obj: dict[str, Any]) -> dict[str, Any]:
    """Normalize Claude Code `result` usage fields to common dispatcher keys."""
    usage = obj.get("usage")
    out: dict[str, Any] = {}
    if isinstance(usage, dict):
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        ):
            val = usage.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out[key] = val
    for key in ("total_cost_usd", "num_turns", "duration_ms"):
        val = obj.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out[key] = val
    return out


def _extract_assistant_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return "".join(parts)
    return ""


class ClaudeRunner(BaseRunner):
    """Adapter for Anthropic Claude Code CLI headless stream-json execution."""

    worker_name = "claude"

    def prepare_env(self, base_env: dict[str, str], ctx: RunContext) -> dict[str, str]:
        """Strip CLAUDECODE so Claude CLI does not reject nested invocations."""
        return {k: v for k, v in base_env.items() if k not in CLAUDE_STRIP_ENV_VARS}

    def build_command(
        self,
        ctx: RunContext,
        resume_session_id: str | None = None,
    ) -> list[str]:
        cmd: list[str] = ["claude", "-p", "--output-format", "stream-json", "--verbose"]

        if ctx.read_only:
            cmd.extend(["--permission-mode", "plan"])
        else:
            cmd.append("--dangerously-skip-permissions")

        model = (ctx.model or "").strip()
        if model.lower() not in _SKIP_MODELS:
            cmd.extend(["--model", model])

        effort = (ctx.effort or "").strip().lower()
        if effort:
            cmd.extend(["--effort", effort])

        if ctx.max_turns is not None and ctx.max_turns > 0:
            cmd.extend(["--max-turns", str(ctx.max_turns)])

        if resume_session_id:
            cmd.extend(["--resume", resume_session_id])

        for extra_dir in ctx.add_dirs:
            cleaned = str(extra_dir).strip()
            if cleaned:
                cmd.extend(["--add-dir", cleaned])

        if ctx.system_prefix is None:
            rule_text = load_executor_rule()
            if rule_text.strip():
                cmd.extend(["--append-system-prompt", rule_text])
        elif ctx.system_prefix.strip():
            cmd.extend(["--append-system-prompt", ctx.system_prefix.strip()])

        cmd.extend(["--", ctx.prompt])
        return cmd

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        obj = safe_json_loads(raw_line)
        if obj is None:
            return None

        ev_type = obj.get("type")
        sess_id = obj.get("session_id")

        if ev_type == "system":
            return ParsedEvent(session_id=sess_id, activity=False)

        if ev_type == "assistant":
            text = _extract_assistant_text(obj.get("message"))
            return ParsedEvent(session_id=sess_id, text_delta=text or None)

        if ev_type == "result":
            is_err = bool(obj.get("is_error", False)) or obj.get("subtype") == "error"
            res_text = obj.get("result")
            err_msg = obj.get("error") or (str(res_text) if is_err and res_text else None)
            if isinstance(err_msg, dict):
                err_msg = err_msg.get("message") or str(err_msg)
            return ParsedEvent(
                session_id=sess_id,
                final_response=str(res_text) if res_text is not None else None,
                is_error=is_err,
                error_message=str(err_msg) if err_msg else None,
                usage=_extract_claude_usage(obj),
            )

        if ev_type == "error":
            err = obj.get("error") or obj.get("message") or str(obj)
            if isinstance(err, dict):
                err = err.get("message") or str(err)
            return ParsedEvent(session_id=sess_id, is_error=True, error_message=str(err))

        return None
