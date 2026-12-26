"""OpenAI Codex (`codex`) CLI runner."""

from __future__ import annotations

from typing import Any

from .base import BaseRunner, ParsedEvent, RunContext, safe_json_loads

CODEX_STRIP_ENV_VARS: frozenset[str] = frozenset({"CODEX_THREAD_ID"})

_SKIP_MODELS: frozenset[str] = frozenset({"", "auto", "default"})


def _extract_codex_usage(obj: dict[str, Any]) -> dict[str, Any]:
    """Normalize Codex `turn.completed` usage payload to common dispatcher keys."""
    usage = obj.get("usage")
    if not isinstance(usage, dict):
        return {}
    mapping = {
        "input_tokens": ("input_tokens",),
        "output_tokens": ("output_tokens",),
        "cache_read_input_tokens": ("cached_input_tokens", "cache_read_input_tokens"),
        "reasoning_tokens": ("reasoning_output_tokens", "reasoning_tokens"),
        "total_tokens": ("total_tokens",),
    }
    out: dict[str, Any] = {}
    for dst, src_keys in mapping.items():
        for src in src_keys:
            val = usage.get(src)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out[dst] = val
                break
    return out


def _extract_item_text(item: dict[str, Any]) -> str:
    text = item.get("text")
    if isinstance(text, str):
        return text
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("text") is not None
        ]
        return "".join(parts)
    return ""


class CodexRunner(BaseRunner):
    """Adapter for OpenAI Codex CLI headless JSONL execution."""

    worker_name = "codex"

    def prepare_env(self, base_env: dict[str, str], ctx: RunContext) -> dict[str, str]:
        """Strip CODEX_THREAD_ID to avoid nested thread association."""
        return {k: v for k, v in base_env.items() if k not in CODEX_STRIP_ENV_VARS}

    def build_command(
        self,
        ctx: RunContext,
        resume_session_id: str | None = None,
    ) -> list[str]:
        if resume_session_id:
            cmd: list[str] = ["codex", "exec", "resume", resume_session_id, "--json"]
        else:
            cmd = ["codex", "exec", "--json"]

        if ctx.read_only:
            cmd.extend(["--sandbox", "read-only"])
        else:
            cmd.append("--full-auto")

        model = (ctx.model or "").strip()
        if model.lower() not in _SKIP_MODELS:
            cmd.extend(["-m", model])

        effort = (ctx.effort or "").strip().lower()
        if effort:
            cmd.extend(["-c", f"model_reasoning_effort={effort}"])

        prompt = ctx.prompt if not ctx.prompt.startswith("-") else f"Task:\n{ctx.prompt}"
        cmd.append(prompt)
        return cmd

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        obj = safe_json_loads(raw_line)
        if obj is None:
            return None

        ev_type = obj.get("type")

        if ev_type == "thread.started":
            sess_id = obj.get("thread_id") or obj.get("session_id")
            return ParsedEvent(session_id=str(sess_id) if sess_id else None, activity=False)

        if ev_type == "turn.started":
            return ParsedEvent(activity=False)

        if ev_type == "item.completed":
            item = obj.get("item")
            if not isinstance(item, dict):
                return ParsedEvent(activity=True)
            item_type = item.get("type")
            if item_type == "agent_message":
                text = _extract_item_text(item)
                return ParsedEvent(text_delta=text or None, activity=True)
            return ParsedEvent(activity=True)

        if ev_type == "turn.completed":
            usage = _extract_codex_usage(obj)
            return ParsedEvent(usage=usage or None, usage_accumulate=True, activity=True)

        if ev_type in ("error", "turn.failed"):
            err = obj.get("message") or obj.get("error") or str(obj)
            if isinstance(err, dict):
                err = err.get("message") or str(err)
            return ParsedEvent(is_error=True, error_message=str(err))

        return None
