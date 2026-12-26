"""Generic pure-stdlib ACP (Agent Client Protocol) JSON-RPC 2.0 over stdio runner."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .. import __version__, platform_utils
from ..executor_rules import load_executor_rule
from ..registry import AgentEntry
from ..usage import has_token_usage, merge_usage
from .acp_session_usage import collect_local_session_usage, snapshot_session_cursor
from .base import (
    BaseRunner,
    ParsedEvent,
    ProcessResult,
    RunContext,
    build_worker_env,
    detect_rate_limit,
    resolve_worker_argv,
    safe_json_loads,
)

WRITE_TOOL_KINDS: frozenset[str] = frozenset(
    {"edit", "write", "delete", "execute", "move", "modify", "shell", "command"}
)

READ_ONLY_ALLOWED_TOOL_KINDS: frozenset[str] = frozenset(
    {"read", "search", "think", "list", "grep", "glob"}
)

_SKIP_MODELS: frozenset[str] = frozenset({"", "auto", "default"})

_READ_ONLY_MODE_CANDIDATES: tuple[str, ...] = (
    "plan",
    "read-only",
    "read_only",
    "readonly",
    "architect",
    "review",
    "ask",
)

_EFFORT_OPTION_IDS: frozenset[str] = frozenset({"thought_level", "effort", "reasoning_effort"})

_CONTEXT_WINDOW_OPTION_IDS: frozenset[str] = frozenset(
    {"context_window", "contextwindow", "autocompact"}
)

_AUTH_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bunauthenticated\b", re.IGNORECASE),
    re.compile(r"\bunauthorized\b", re.IGNORECASE),
    re.compile(r"\bnot\s+(?:logged\s+in|authenticated|signed\s+in)\b", re.IGNORECASE),
    re.compile(r"\b(?:auth|authentication|login)\s+(?:required|failed|error|expired)\b", re.IGNORECASE),
    re.compile(r"\b(?:invalid|missing|expired)\s+(?:api[\s_-]?key|token|credentials?)\b", re.IGNORECASE),
    re.compile(r"\bplease\s+(?:log\s*in|login|sign\s*in|authenticate)\b", re.IGNORECASE),
    re.compile(r"\bhttp\s*401\b|\bstatus\s*401\b", re.IGNORECASE),
)

_ACP_CLIENT_INFO: dict[str, str] = {
    "name": "castrun",
    "version": __version__,
}

_ACP_CLIENT_CAPABILITIES: dict[str, Any] = {
    "fs": {"readTextFile": False, "writeTextFile": False},
    "terminal": False,
}

_SESSION_CLOSE_TIMEOUT_SECONDS: float = 1.5


class _AcpTimeoutError(Exception):
    """Raised when total execution timeout is exceeded."""


class _AcpStallError(Exception):
    """Raised when Watchdog detects first-activity or idle stall."""


class _AcpRpcError(Exception):
    """Raised on JSON-RPC error responses from the ACP server."""

    def __init__(self, code: int | None, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class _AcpEofError(Exception):
    """Raised when the ACP server closes stdout unexpectedly."""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _is_auth_error(code: int | None, message: str, stderr_text: str = "") -> bool:
    if code == -32000:
        return True
    combined = f"{message}\n{stderr_text}"
    return any(pat.search(combined) for pat in _AUTH_ERROR_PATTERNS)


def _with_login_hint(
    message: str,
    login_hint: str,
    *,
    code: int | None = None,
    stderr_text: str = "",
) -> str:
    hint = (login_hint or "").strip()
    if not hint:
        return message
    if not _is_auth_error(code, message, stderr_text):
        return message
    if hint in message:
        return message
    base = message.strip() or "Authentication required"
    return f"{base} (请先登录: {hint})"


def _supports_session_resume(caps: dict[str, Any]) -> bool:
    if not isinstance(caps, dict):
        return False
    sess_caps = caps.get("sessionCapabilities")
    if isinstance(sess_caps, dict) and "resume" in sess_caps:
        val = sess_caps.get("resume")
        return val is not None and val is not False
    sess = caps.get("session")
    if isinstance(sess, dict) and "resume" in sess:
        val = sess.get("resume")
        return val is not None and val is not False
    if "resumeSession" in caps:
        return bool(caps.get("resumeSession"))
    return False


def _supports_session_load(caps: dict[str, Any]) -> bool:
    if not isinstance(caps, dict):
        return False
    if caps.get("loadSession") is True:
        return True
    sess_caps = caps.get("sessionCapabilities")
    if isinstance(sess_caps, dict) and "load" in sess_caps:
        val = sess_caps.get("load")
        return val is not None and val is not False
    sess = caps.get("session")
    if isinstance(sess, dict) and "load" in sess:
        val = sess.get("load")
        return val is not None and val is not False
    return False


def _flatten_config_option_choices(opt: dict[str, Any]) -> list[tuple[str, str]]:
    """Return list of (value, name) tuples from flat or grouped ACP config option choices."""
    raw_options = opt.get("options")
    if not isinstance(raw_options, list):
        return []
    choices: list[tuple[str, str]] = []
    for item in raw_options:
        if isinstance(item, str):
            choices.append((item, item))
        elif isinstance(item, dict):
            if "options" in item and isinstance(item["options"], list):
                for sub in item["options"]:
                    if isinstance(sub, dict) and sub.get("value") is not None:
                        val = str(sub["value"])
                        choices.append((val, str(sub.get("name") or val)))
                    elif isinstance(sub, str):
                        choices.append((sub, sub))
            elif item.get("value") is not None:
                val = str(item["value"])
                choices.append((val, str(item.get("name") or val)))
            elif item.get("id") is not None:
                val = str(item["id"])
                choices.append((val, str(item.get("name") or val)))
    return choices


def _match_choice_value(choices: list[tuple[str, str]], desired: str) -> str:
    if not choices:
        return desired
    for val, _ in choices:
        if val == desired:
            return val
    low = desired.lower()
    for val, name in choices:
        if val.lower() == low or name.lower() == low:
            return val
    return desired


def _parse_token_budget(raw: str) -> int | None:
    """Parse shorthand token counts like '600k', '1m', '300000' into integer tokens."""
    s = (raw or "").strip().lower().replace(",", "").replace("_", "")
    if not s:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([km])?", s)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2)
    if unit == "k":
        num *= 1_000
    elif unit == "m":
        num *= 1_000_000
    return int(round(num))


def _match_context_window_value(choices: list[tuple[str, str]], desired: str) -> str | None:
    """Match a desired context_window (e.g. '600k', '1m', '600000') against ACP option choices."""
    if not choices:
        return desired
    for val, _ in choices:
        if val == desired:
            return val
    low = desired.lower()
    for val, name in choices:
        if val.lower() == low or name.lower() == low:
            return val
    desired_tokens = _parse_token_budget(desired)
    if desired_tokens is not None:
        for val, name in choices:
            if _parse_token_budget(val) == desired_tokens or _parse_token_budget(name) == desired_tokens:
                return val
    return None


def _find_read_only_choice(choices: list[tuple[str, str]]) -> str | None:
    if not choices:
        return None
    for candidate in _READ_ONLY_MODE_CANDIDATES:
        for val, _ in choices:
            if val.lower() == candidate:
                return val
    for candidate in _READ_ONLY_MODE_CANDIDATES:
        for val, name in choices:
            if candidate in val.lower() or candidate in name.lower():
                return val
    return None


def _extract_update_text(update: dict[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if "text" in content and content["text"] is not None:
            return str(content["text"])
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text") is not None:
                parts.append(str(item["text"]))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    for key in ("text", "delta"):
        if update.get(key) is not None:
            return str(update[key])
    return ""


def _extract_acp_usage(obj: dict[str, Any]) -> dict[str, Any]:
    """Normalize optional usage payload from ACP prompt result or update."""
    raw = obj.get("usage") if isinstance(obj.get("usage"), dict) else obj
    if not isinstance(raw, dict):
        return {}
    mapping: dict[str, tuple[str, ...]] = {
        "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens"),
        "output_tokens": ("output_tokens", "outputTokens", "completion_tokens", "completionTokens"),
        "cache_read_input_tokens": (
            "cache_read_input_tokens",
            "cachedReadTokens",
            "cacheReadTokens",
            "cached_tokens",
        ),
        "cache_creation_input_tokens": (
            "cache_creation_input_tokens",
            "cachedWriteTokens",
            "cacheWriteTokens",
        ),
        "thinking_tokens": ("thinking_tokens", "thoughtTokens", "reasoningTokens"),
        "total_tokens": ("total_tokens", "totalTokens"),
        "total_cost_usd": ("total_cost_usd", "totalCostUsd"),
    }
    out: dict[str, Any] = {}
    for dst, keys in mapping.items():
        for key in keys:
            val = raw.get(key)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            out[dst] = val
            break
    return out


def _compose_first_turn_prompt(ctx: RunContext) -> str:
    """Prepend system_prefix (or executor.md) and add_dirs listing for the first turn."""
    parts: list[str] = []
    if ctx.system_prefix is None:
        rule_text = load_executor_rule().strip()
        if rule_text:
            parts.append(rule_text)
    elif ctx.system_prefix.strip():
        parts.append(ctx.system_prefix.strip())

    extra_dirs: list[str] = []
    seen: set[str] = set()
    for raw_dir in ctx.add_dirs:
        cleaned = str(raw_dir).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            extra_dirs.append(cleaned)
    if extra_dirs:
        dir_lines = "\n".join(f"- {d}" for d in extra_dirs)
        parts.append(f"## 附加工作目录\n{dir_lines}")

    parts.append(ctx.prompt)
    return "\n\n".join(parts)


def _select_permission_option(options: list[Any]) -> str | None:
    """Pick allow_once (preferred) or allow_always optionId from ACP permission options."""
    if not isinstance(options, list):
        return None
    for preferred_kind in ("allow_once", "allow_always"):
        for opt in options:
            if not isinstance(opt, dict):
                continue
            if str(opt.get("kind") or "").lower() == preferred_kind:
                oid = opt.get("optionId") or opt.get("id")
                if oid is not None:
                    return str(oid)
    for opt in options:
        if not isinstance(opt, dict):
            continue
        oid = opt.get("optionId") or opt.get("id")
        if oid is not None and "allow" in str(oid).lower():
            return str(oid)
    return None


def _terminate_process_group(
    proc: subprocess.Popen[str],
    *,
    grace_seconds: float = 3.0,
) -> None:
    """Cleanly terminate the subprocess and its entire process group/tree via platform_utils."""
    platform_utils.terminate_popen_group(proc, grace_seconds=grace_seconds)


class AcpRunner(BaseRunner):
    """Generic ACP (JSON-RPC 2.0 over stdio) runner driven by an AgentEntry."""

    def __init__(self, entry: AgentEntry) -> None:
        self.entry = entry
        self.worker_name = entry.id
        self._strip_env = frozenset(entry.strip_env)

    def prepare_env(self, base_env: dict[str, str], ctx: RunContext) -> dict[str, str]:
        """Strip entry-specific internal environment variables before spawning ACP server."""
        if not self._strip_env:
            return dict(base_env)
        return {k: v for k, v in base_env.items() if k not in self._strip_env}

    def build_command(
        self,
        ctx: RunContext,
        resume_session_id: str | None = None,
    ) -> list[str]:
        return list(self.entry.command)

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        """Parse normalized ACP JSONL lines emitted by this runner."""
        obj = safe_json_loads(raw_line)
        if obj is None:
            return None
        ev_type = obj.get("type")
        sess_id = obj.get("session_id")
        if ev_type == "acp_init":
            return ParsedEvent(session_id=sess_id, activity=False)
        if ev_type == "acp_update":
            upd = obj.get("update") if isinstance(obj.get("update"), dict) else {}
            utype = str(obj.get("update_type") or upd.get("sessionUpdate") or "")
            if utype == "agent_message_chunk":
                text = obj.get("text") if isinstance(obj.get("text"), str) else _extract_update_text(upd)
                return ParsedEvent(session_id=sess_id, text_delta=text or None, activity=True)
            if utype in ("agent_thought_chunk", "tool_call", "tool_call_update", "plan"):
                return ParsedEvent(session_id=sess_id, activity=True)
            return ParsedEvent(session_id=sess_id, activity=False)
        if ev_type == "permission_denied":
            return ParsedEvent(session_id=sess_id, activity=True)
        if ev_type == "result":
            is_err = bool(obj.get("is_error", False))
            res_text = obj.get("result")
            err_msg = obj.get("error")
            return ParsedEvent(
                session_id=sess_id,
                final_response=str(res_text) if res_text is not None else None,
                is_error=is_err,
                error_message=str(err_msg) if err_msg else None,
            )
        if ev_type == "error":
            err = obj.get("error") or obj.get("message") or str(obj)
            return ParsedEvent(session_id=sess_id, is_error=True, error_message=str(err))
        return None

    async def execute(
        self,
        ctx: RunContext,
        events_path: Path,
        stderr_path: Path,
        resume_session_id: str | None = None,
    ) -> ProcessResult:
        """Run the synchronous ACP JSON-RPC state machine in a background worker thread."""
        return await asyncio.to_thread(
            self._execute_sync,
            ctx,
            events_path,
            stderr_path,
            resume_session_id,
        )

    def _execute_sync(
        self,
        ctx: RunContext,
        events_path: Path,
        stderr_path: Path,
        resume_session_id: str | None = None,
    ) -> ProcessResult:
        events_path.parent.mkdir(parents=True, exist_ok=True)
        stderr_path.parent.mkdir(parents=True, exist_ok=True)

        argv = resolve_worker_argv(self.build_command(ctx, resume_session_id=resume_session_id))
        env = build_worker_env(self, ctx)
        start = time.monotonic()

        try:
            proc = subprocess.Popen(
                argv,
                cwd=ctx.primary_dir,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **platform_utils.subprocess_group_kwargs(),
            )
        except OSError as exc:
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text(f"{exc}\n", encoding="utf-8")
            duration = round(time.monotonic() - start, 2)
            return ProcessResult(
                exit_code=127 if isinstance(exc, FileNotFoundError) else -1,
                duration_seconds=duration,
                session_id=resume_session_id,
                response_text="",
                filtered_stderr=str(exc),
                rate_limited=False,
                is_error=True,
                error_message=f"Failed to start ACP worker '{self.worker_name}': {exc}",
                usage={"acp_unavailable": True, "duration_ms": int(round(duration * 1000)), "num_turns": 0},
            )

        stdout_queue: queue.Queue[str | None] = queue.Queue()
        stderr_lines: list[str] = []
        stderr_lock = threading.Lock()

        def _stdout_reader() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    stdout_queue.put(line)
            finally:
                stdout_queue.put(None)

        def _stderr_reader() -> None:
            assert proc.stderr is not None
            with stderr_path.open("w", encoding="utf-8") as err_file:
                for line in proc.stderr:
                    err_file.write(line)
                    err_file.flush()
                    with stderr_lock:
                        stderr_lines.append(line)

        stdout_thread = threading.Thread(
            target=_stdout_reader,
            name=f"acp-stdout-{self.worker_name}-{proc.pid}",
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=_stderr_reader,
            name=f"acp-stderr-{self.worker_name}-{proc.pid}",
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()

        next_req_id = 0
        session_id: str | None = resume_session_id
        session_established = False
        effective_model: str = (ctx.model or "").strip() or "-"
        effective_mode: str = "read_only" if ctx.read_only else "default"
        response_chunks: list[str] = []
        usage_info: dict[str, Any] = {}
        session_usage_cursor: dict[str, Any] = {}
        replaying = False
        prompt_sent = False
        prompt_completed_ok = False
        num_turns = 0

        got_activity = False
        last_activity = start
        total_timeout = max(1, ctx.timeout_seconds) if ctx.timeout_seconds else 2400
        first_to = ctx.first_activity_timeout or 0
        idle_to = ctx.idle_timeout or 0

        timed_out = False
        stall_reason: str | None = None
        is_error = False
        error_code: int | None = None
        error_message: str | None = None

        with events_path.open("w", encoding="utf-8") as ev_file:

            def _emit_event(payload: dict[str, Any]) -> None:
                ev_file.write(json.dumps(payload, ensure_ascii=False) + "\n")
                ev_file.flush()

            def _send_json(payload: dict[str, Any]) -> None:
                assert proc.stdin is not None
                try:
                    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
                except (BrokenPipeError, OSError) as exc:
                    raise _AcpEofError(f"Broken pipe writing to ACP server: {exc}") from exc

            def _check_watchdog() -> None:
                now = time.monotonic()
                if now - start > total_timeout:
                    raise _AcpTimeoutError(f"Timed out after {ctx.timeout_seconds}s")
                if first_to and not got_activity and now - start > first_to:
                    raise _AcpStallError(
                        f"No worker activity within first {first_to}s"
                    )
                if idle_to and got_activity and now - last_activity > idle_to:
                    raise _AcpStallError(
                        f"Worker idle for more than {idle_to}s"
                    )

            def _handle_server_request(msg: dict[str, Any]) -> None:
                nonlocal got_activity, last_activity
                req_id = msg.get("id")
                method = str(msg.get("method") or "")
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

                if method == "session/request_permission":
                    if not replaying and prompt_sent:
                        got_activity = True
                        last_activity = time.monotonic()
                    tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
                    tc_kind = str(tool_call.get("kind") or "").strip().lower()
                    tc_title = str(tool_call.get("title") or tool_call.get("name") or tc_kind or "tool")
                    tc_id = tool_call.get("toolCallId") or tool_call.get("id")

                    if ctx.read_only and tc_kind not in READ_ONLY_ALLOWED_TOOL_KINDS:
                        _emit_event(
                            {
                                "type": "permission_denied",
                                "timestamp_ms": _now_ms(),
                                "session_id": session_id,
                                "tool_call_id": tc_id,
                                "kind": tc_kind,
                                "title": tc_title,
                                "reason": "read_only",
                            }
                        )
                        _send_json(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {"outcome": {"outcome": "cancelled"}},
                            }
                        )
                        return

                    option_id = _select_permission_option(params.get("options") or [])
                    if option_id is not None:
                        _send_json(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {
                                    "outcome": {
                                        "outcome": "selected",
                                        "optionId": option_id,
                                    }
                                },
                            }
                        )
                    else:
                        _send_json(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {"outcome": {"outcome": "cancelled"}},
                            }
                        )
                    return

                _send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32601,
                            "message": f"Unsupported client method: {method}",
                        },
                    }
                )

            def _handle_notification(msg: dict[str, Any]) -> None:
                nonlocal got_activity, last_activity
                method = str(msg.get("method") or "")
                if method != "session/update":
                    return
                if replaying:
                    # Review Focus #1: completely mute history replay during session/load.
                    return

                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                update = params.get("update") if isinstance(params.get("update"), dict) else params
                if not isinstance(update, dict):
                    return
                utype = str(update.get("sessionUpdate") or update.get("type") or "")
                if not utype:
                    return

                if utype == "agent_message_chunk":
                    text = _extract_update_text(update)
                    if prompt_sent:
                        if text:
                            response_chunks.append(text)
                        got_activity = True
                        last_activity = time.monotonic()
                        _emit_event(
                            {
                                "type": "acp_update",
                                "timestamp_ms": _now_ms(),
                                "session_id": session_id,
                                "update_type": utype,
                                "text": text,
                                "update": update,
                            }
                        )
                    return

                if utype == "agent_thought_chunk":
                    text = _extract_update_text(update)
                    if prompt_sent:
                        got_activity = True
                        last_activity = time.monotonic()
                        _emit_event(
                            {
                                "type": "acp_update",
                                "timestamp_ms": _now_ms(),
                                "session_id": session_id,
                                "update_type": utype,
                                "text": text,
                                "update": update,
                            }
                        )
                    return

                if utype in ("tool_call", "tool_call_update"):
                    if prompt_sent:
                        got_activity = True
                        last_activity = time.monotonic()
                        ev_payload: dict[str, Any] = {
                            "type": "acp_update",
                            "timestamp_ms": _now_ms(),
                            "session_id": session_id,
                            "update_type": utype,
                            "tool_call_id": update.get("toolCallId") or update.get("id"),
                            "title": update.get("title") or update.get("name") or "",
                            "kind": update.get("kind") or "",
                            "status": update.get("status") or "",
                            "update": update,
                        }
                        if "rawInput" in update:
                            ev_payload["raw_input"] = update["rawInput"]
                        elif "input" in update:
                            ev_payload["raw_input"] = update["input"]
                        _emit_event(ev_payload)
                    return

                if utype == "usage_update" or "usage" in update:
                    extracted = _extract_acp_usage(update)
                    if extracted:
                        usage_info.update(extracted)
                    return

                if utype == "plan" and prompt_sent:
                    got_activity = True
                    last_activity = time.monotonic()
                    _emit_event(
                        {
                            "type": "acp_update",
                            "timestamp_ms": _now_ms(),
                            "session_id": session_id,
                            "update_type": utype,
                            "update": update,
                        }
                    )

            def _rpc_call(method: str, params: dict[str, Any]) -> Any:
                nonlocal next_req_id
                next_req_id += 1
                req_id = next_req_id
                _send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": method,
                        "params": params,
                    }
                )
                while True:
                    _check_watchdog()
                    try:
                        raw_line = stdout_queue.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if raw_line is None:
                        raise _AcpEofError(
                            f"ACP server closed stdout while waiting for '{method}' response"
                        )
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    msg = safe_json_loads(stripped)
                    if msg is None:
                        continue

                    has_method = "method" in msg and msg["method"] is not None
                    has_id = "id" in msg and msg["id"] is not None

                    if has_method and has_id:
                        _handle_server_request(msg)
                        continue
                    if has_method and not has_id:
                        _handle_notification(msg)
                        continue
                    if has_id and msg["id"] == req_id:
                        if "error" in msg and msg["error"] is not None:
                            err_obj = msg["error"]
                            if isinstance(err_obj, dict):
                                code = err_obj.get("code")
                                err_code_int = int(code) if isinstance(code, int) else None
                                msg_text = str(err_obj.get("message") or "ACP JSON-RPC error")
                                data = err_obj.get("data")
                                if isinstance(data, str) and data and data not in msg_text:
                                    msg_text = f"{msg_text}: {data}"
                                raise _AcpRpcError(err_code_int, msg_text, data=data)
                            raise _AcpRpcError(None, str(err_obj))
                        return msg.get("result")

            def _close_session_best_effort(
                timeout_seconds: float = _SESSION_CLOSE_TIMEOUT_SECONDS,
            ) -> bool:
                """Send best-effort session/close and wait briefly; return False only on timeout."""
                nonlocal next_req_id
                if not (session_established and session_id and proc.poll() is None):
                    return True
                next_req_id += 1
                close_req_id = next_req_id
                try:
                    _send_json(
                        {
                            "jsonrpc": "2.0",
                            "id": close_req_id,
                            "method": "session/close",
                            "params": {"sessionId": session_id},
                        }
                    )
                except Exception:
                    return True

                deadline = time.monotonic() + timeout_seconds
                while True:
                    if proc.poll() is not None:
                        return True
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    try:
                        raw_line = stdout_queue.get(timeout=min(0.1, remaining))
                    except queue.Empty:
                        continue
                    if raw_line is None:
                        return True
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    msg = safe_json_loads(stripped)
                    if msg is None:
                        continue
                    has_method = "method" in msg and msg["method"] is not None
                    has_id = "id" in msg and msg["id"] is not None
                    if has_method and has_id:
                        try:
                            _send_json(
                                {
                                    "jsonrpc": "2.0",
                                    "id": msg["id"],
                                    "error": {
                                        "code": -32601,
                                        "message": "Session is closing",
                                    },
                                }
                            )
                        except Exception:
                            return True
                        continue
                    if has_method and not has_id:
                        continue
                    if has_id and msg["id"] == close_req_id:
                        # Ignore both normal results and RPC errors (e.g. -32601 Method not found).
                        return True

            def _negotiate_config(sess_result: Any) -> None:
                nonlocal effective_model, effective_mode
                if not isinstance(sess_result, dict) or not session_id:
                    return

                config_options = sess_result.get("configOptions")
                opt_list = [o for o in config_options if isinstance(o, dict)] if isinstance(config_options, list) else []

                def _find_opt(categories: tuple[str, ...], ids: tuple[str, ...]) -> dict[str, Any] | None:
                    for opt in opt_list:
                        if str(opt.get("category") or "").lower() in categories:
                            return opt
                    for opt in opt_list:
                        if str(opt.get("id") or "").lower() in ids:
                            return opt
                    return None

                def _set_config_option(config_id: str, value: str) -> bool:
                    try:
                        res = _rpc_call(
                            "session/set_config_option",
                            {
                                "sessionId": session_id,
                                "configId": config_id,
                                "value": value,
                            },
                        )
                        if isinstance(res, dict) and isinstance(res.get("configOptions"), list):
                            opt_list[:] = [o for o in res["configOptions"] if isinstance(o, dict)]
                        return True
                    except _AcpRpcError as exc:
                        if _is_auth_error(exc.code, exc.message):
                            raise
                        return False

                # 1. Model negotiation (skip auto/default)
                desired_model = (ctx.model or "").strip()
                model_opt = _find_opt(("model",), ("model", "models"))
                if model_opt is not None:
                    cur_val = str(model_opt.get("currentValue") or "").strip()
                    if cur_val:
                        effective_model = cur_val
                    if desired_model.lower() not in _SKIP_MODELS:
                        choices = _flatten_config_option_choices(model_opt)
                        target_val = _match_choice_value(choices, desired_model)
                        if target_val != cur_val:
                            if _set_config_option(str(model_opt.get("id") or "model"), target_val):
                                effective_model = target_val
                else:
                    legacy_models = sess_result.get("models")
                    if isinstance(legacy_models, dict):
                        cur_model_id = str(legacy_models.get("currentModelId") or "").strip()
                        if cur_model_id:
                            effective_model = cur_model_id
                        if desired_model.lower() not in _SKIP_MODELS and desired_model != cur_model_id:
                            try:
                                _rpc_call(
                                    "session/set_model",
                                    {"sessionId": session_id, "modelId": desired_model},
                                )
                                effective_model = desired_model
                            except _AcpRpcError as exc:
                                if _is_auth_error(exc.code, exc.message):
                                    raise

                # 2. Read-only mode negotiation
                mode_opt = _find_opt(("mode",), ("mode", "approval_mode", "permission_mode"))
                if mode_opt is not None:
                    cur_mode = str(mode_opt.get("currentValue") or "").strip()
                    if cur_mode:
                        effective_mode = cur_mode
                    if ctx.read_only:
                        choices = _flatten_config_option_choices(mode_opt)
                        ro_val = _find_read_only_choice(choices)
                        if ro_val and ro_val != cur_mode:
                            if _set_config_option(str(mode_opt.get("id") or "mode"), ro_val):
                                effective_mode = ro_val
                else:
                    legacy_modes = sess_result.get("modes")
                    if isinstance(legacy_modes, dict):
                        cur_mode_id = str(legacy_modes.get("currentModeId") or "").strip()
                        if cur_mode_id:
                            effective_mode = cur_mode_id
                        if ctx.read_only:
                            avail = legacy_modes.get("availableModes") or []
                            choices: list[tuple[str, str]] = []
                            for m in avail:
                                if isinstance(m, dict) and m.get("id") is not None:
                                    mid = str(m["id"])
                                    choices.append((mid, str(m.get("name") or mid)))
                            ro_val = _find_read_only_choice(choices)
                            if ro_val and ro_val != cur_mode_id:
                                try:
                                    _rpc_call(
                                        "session/set_mode",
                                        {"sessionId": session_id, "modeId": ro_val},
                                    )
                                    effective_mode = ro_val
                                except _AcpRpcError as exc:
                                    if _is_auth_error(exc.code, exc.message):
                                        raise

                # 3. Effort / thought_level / reasoning_effort negotiation
                desired_effort = (ctx.effort or "").strip()
                if desired_effort:
                    effort_opt = _find_opt(
                        tuple(_EFFORT_OPTION_IDS),
                        tuple(_EFFORT_OPTION_IDS),
                    )
                    if effort_opt is not None:
                        cur_effort = str(effort_opt.get("currentValue") or "").strip()
                        choices = _flatten_config_option_choices(effort_opt)
                        target_effort = _match_choice_value(choices, desired_effort)
                        if target_effort != cur_effort:
                            _set_config_option(str(effort_opt.get("id") or "thought_level"), target_effort)

                # 4. Context window negotiation (e.g. '600k' -> '600000', '1m' -> '1000000')
                desired_cw = (ctx.context_window or "").strip()
                if desired_cw and desired_cw.lower() not in _SKIP_MODELS:
                    cw_opt = _find_opt(
                        tuple(_CONTEXT_WINDOW_OPTION_IDS),
                        tuple(_CONTEXT_WINDOW_OPTION_IDS),
                    )
                    if cw_opt is not None:
                        cur_cw = str(cw_opt.get("currentValue") or "").strip()
                        choices = _flatten_config_option_choices(cw_opt)
                        target_cw = _match_context_window_value(choices, desired_cw)
                        if target_cw and target_cw != cur_cw:
                            _set_config_option(str(cw_opt.get("id") or "context_window"), target_cw)

            try:
                # 1. initialize
                init_result = _rpc_call(
                    "initialize",
                    {
                        "protocolVersion": 1,
                        "clientCapabilities": _ACP_CLIENT_CAPABILITIES,
                        "clientInfo": _ACP_CLIENT_INFO,
                    },
                )
                init_dict = init_result if isinstance(init_result, dict) else {}
                agent_caps = init_dict.get("agentCapabilities")
                if not isinstance(agent_caps, dict):
                    agent_caps = {}
                agent_info = init_dict.get("agentInfo") if isinstance(init_dict.get("agentInfo"), dict) else {}

                # 2. session/new OR session/resume / session/load
                session_params: dict[str, Any] = {
                    "cwd": ctx.primary_dir,
                    "mcpServers": [],
                }
                if resume_session_id:
                    session_params["sessionId"] = resume_session_id
                    can_resume = _supports_session_resume(agent_caps)
                    can_load = _supports_session_load(agent_caps)
                    if can_resume:
                        try:
                            sess_result = _rpc_call("session/resume", session_params)
                        except _AcpRpcError as exc:
                            if exc.code == -32601 and can_load:
                                replaying = True
                                try:
                                    sess_result = _rpc_call("session/load", session_params)
                                finally:
                                    replaying = False
                            else:
                                raise
                    elif can_load:
                        replaying = True
                        try:
                            sess_result = _rpc_call("session/load", session_params)
                        finally:
                            replaying = False
                    else:
                        raise _AcpRpcError(
                            -32601,
                            f"ACP agent '{self.worker_name}' does not support session/resume or session/load",
                        )
                    if isinstance(sess_result, dict) and sess_result.get("sessionId"):
                        session_id = str(sess_result["sessionId"])
                    else:
                        session_id = resume_session_id
                    session_established = True
                else:
                    sess_result = _rpc_call("session/new", session_params)
                    if isinstance(sess_result, dict) and sess_result.get("sessionId"):
                        session_id = str(sess_result["sessionId"])
                    else:
                        raise _AcpRpcError(None, "ACP session/new response missing sessionId")
                    session_established = True

                # 3. Negotiate configOptions / legacy models & modes
                _negotiate_config(sess_result)

                _emit_event(
                    {
                        "type": "acp_init",
                        "timestamp_ms": _now_ms(),
                        "worker": self.worker_name,
                        "session_id": session_id,
                        "model": effective_model,
                        "cwd": ctx.primary_dir,
                        "mode": effective_mode,
                        "resumed": bool(resume_session_id),
                        "agent_info": agent_info,
                    }
                )

                # 4. Compose prompt & run session/prompt
                if session_id:
                    try:
                        session_usage_cursor = snapshot_session_cursor(
                            self.worker_name,
                            session_id,
                            ctx.primary_dir,
                        )
                    except Exception:
                        session_usage_cursor = {}
                prompt_text = ctx.prompt if resume_session_id else _compose_first_turn_prompt(ctx)
                prompt_sent = True
                prompt_result = _rpc_call(
                    "session/prompt",
                    {
                        "sessionId": session_id,
                        "prompt": [{"type": "text", "text": prompt_text}],
                    },
                )
                prompt_completed_ok = True
                num_turns = 1

                if isinstance(prompt_result, dict):
                    extracted = _extract_acp_usage(prompt_result)
                    if extracted:
                        usage_info.update(extracted)
                    if not response_chunks:
                        fallback_text = prompt_result.get("text") or prompt_result.get("response")
                        if isinstance(fallback_text, str) and fallback_text:
                            response_chunks.append(fallback_text)

                final_text = "".join(response_chunks).strip()
                stop_reason = (
                    str(prompt_result.get("stopReason") or "end_turn")
                    if isinstance(prompt_result, dict)
                    else "end_turn"
                )
                _emit_event(
                    {
                        "type": "result",
                        "subtype": stop_reason,
                        "is_error": False,
                        "session_id": session_id,
                        "result": final_text,
                        "timestamp_ms": _now_ms(),
                    }
                )
            except _AcpTimeoutError as exc:
                timed_out = True
                is_error = True
                error_message = str(exc)
                _emit_event(
                    {
                        "type": "error",
                        "error": error_message,
                        "session_id": session_id,
                        "timestamp_ms": _now_ms(),
                    }
                )
            except _AcpStallError as exc:
                stall_reason = str(exc)
                is_error = True
                error_message = f"Stalled: {stall_reason}"
                _emit_event(
                    {
                        "type": "error",
                        "error": error_message,
                        "session_id": session_id,
                        "timestamp_ms": _now_ms(),
                    }
                )
            except _AcpRpcError as exc:
                is_error = True
                error_code = exc.code
                error_message = (
                    f"ACP error ({exc.code}): {exc.message}"
                    if exc.code is not None
                    else exc.message
                )
                _emit_event(
                    {
                        "type": "error",
                        "code": exc.code,
                        "error": error_message,
                        "session_id": session_id,
                        "timestamp_ms": _now_ms(),
                    }
                )
            except _AcpEofError as exc:
                is_error = True
                error_message = str(exc)
                _emit_event(
                    {
                        "type": "error",
                        "error": error_message,
                        "session_id": session_id,
                        "timestamp_ms": _now_ms(),
                    }
                )
            finally:
                close_ok = _close_session_best_effort(_SESSION_CLOSE_TIMEOUT_SECONDS)
                # Close stdin so well-behaved ACP servers exit gracefully after session/close.
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
                if close_ok and not timed_out and not stall_reason:
                    if proc.poll() is None:
                        try:
                            proc.wait(timeout=1.5)
                        except subprocess.TimeoutExpired:
                            _terminate_process_group(proc, grace_seconds=3.0)
                        else:
                            _terminate_process_group(proc, grace_seconds=1.0)
                    else:
                        _terminate_process_group(proc, grace_seconds=1.0)
                else:
                    _terminate_process_group(proc, grace_seconds=3.0)

        stderr_thread.join(timeout=1.5)
        stdout_thread.join(timeout=0.5)

        with stderr_lock:
            raw_stderr = "".join(stderr_lines)
        if not raw_stderr and stderr_path.is_file():
            raw_stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
        filtered_stderr = self.filter_stderr_noise(raw_stderr)

        duration = round(time.monotonic() - start, 2)
        duration_ms = int(round(duration * 1000))
        response_text = "".join(response_chunks).strip()

        if prompt_completed_ok and not is_error:
            exit_code = 0
        else:
            rc = proc.returncode
            exit_code = rc if (rc is not None and rc != 0) else 1

        if error_message:
            error_message = _with_login_hint(
                error_message,
                self.entry.login,
                code=error_code,
                stderr_text=filtered_stderr,
            )
        elif exit_code != 0:
            base_err = filtered_stderr or f"{self.worker_name} exited with code {exit_code}"
            error_message = _with_login_hint(
                base_err,
                self.entry.login,
                code=error_code,
                stderr_text=filtered_stderr,
            )

        combined_err_text = "\n".join(
            p for p in [filtered_stderr, error_message or "", response_text] if p
        )
        rate_limited = detect_rate_limit(combined_err_text)

        if prompt_sent and session_id and not has_token_usage(usage_info):
            try:
                local_usage = collect_local_session_usage(
                    self.worker_name,
                    session_id,
                    ctx.primary_dir,
                    session_usage_cursor,
                )
                if has_token_usage(local_usage):
                    usage_info = merge_usage(usage_info, local_usage, accumulate=True)
            except Exception:
                pass

        if not has_token_usage(usage_info):
            usage_info = {
                **usage_info,
                "acp_unavailable": True,
                "duration_ms": usage_info.get("duration_ms", duration_ms),
                "num_turns": usage_info.get("num_turns", num_turns),
            }
        else:
            usage_info.pop("acp_unavailable", None)
            usage_info.setdefault("duration_ms", duration_ms)
            usage_info.setdefault("num_turns", num_turns)

        return ProcessResult(
            exit_code=exit_code,
            duration_seconds=duration,
            session_id=session_id,
            response_text=response_text,
            filtered_stderr=filtered_stderr,
            rate_limited=rate_limited,
            is_error=is_error or (exit_code != 0),
            error_message=error_message,
            stalled=bool(stall_reason),
            stall_reason=stall_reason,
            usage=usage_info,
        )
