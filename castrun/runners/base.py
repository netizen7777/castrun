"""Base worker runner protocol, NDJSON streaming execution, and rate-limit detection."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..runtime_env import sanitize_child_python_env
from ..security import protect_runtime_env
from ..usage import merge_usage


RATE_LIMIT_PATTERNS = [
    re.compile(r"\brate[\s_-]?limit", re.IGNORECASE),
    re.compile(r"\bquota[\s_-]?exceeded", re.IGNORECASE),
    re.compile(r"\busage[\s_-]?limit", re.IGNORECASE),
    re.compile(r"\btoo many requests\b", re.IGNORECASE),
    re.compile(r"\bhttp\s*429\b|\bstatus\s*429\b|\b429\s+too many", re.IGNORECASE),
    re.compile(r"\binsufficient[\s_-]?quota\b", re.IGNORECASE),
    re.compile(r"\bcapacity\s+exhausted\b|\bout of capacity\b", re.IGNORECASE),
    re.compile(r"\bquota\s+reached\b", re.IGNORECASE),
    re.compile(r"\blimit\s+reached\b", re.IGNORECASE),
]


@dataclass
class RunContext:
    """Normalized execution context passed to a concrete CLI runner."""

    task_id: str
    prompt: str
    primary_dir: str
    add_dirs: list[str] = field(default_factory=list)
    model: str | None = None
    timeout_seconds: int = 2400
    max_turns: int | None = None
    read_only: bool = False
    enable_mcp: bool = False
    extra_env: dict[str, str] = field(default_factory=dict)
    context_window: str | None = None
    effort: str | None = None
    # Watchdog: abort quickly when a worker hangs (None/0 disables).
    first_activity_timeout: int | None = None
    idle_timeout: int | None = None
    # Optional rule/scenario prefix for runners that inject system instructions into prompt
    # (None = default executor.md, "" = disable injection, non-empty = custom prefix).
    system_prefix: str | None = None
    # Optional short human-readable task title (e.g., original user prompt or scene+task)
    # used by runners that label sessions/conversations.
    title: str | None = None


@dataclass
class ParsedEvent:
    """Normalized information extracted from a single NDJSON stdout line."""

    session_id: str | None = None
    text_delta: str | None = None
    final_response: str | None = None
    is_error: bool = False
    error_message: str | None = None
    # Whether this line proves the worker is making progress (init/system lines should set False).
    activity: bool = True
    # Optional token/cost usage reported by the worker (usually on the final result event).
    usage: dict[str, Any] | None = None
    # When True, accumulate usage across multiple events (e.g. Codex multi-turn)
    # instead of overwriting previous usage values.
    usage_accumulate: bool = False


@dataclass
class ProcessResult:
    """Low-level execution result from running a worker CLI subprocess."""

    exit_code: int
    duration_seconds: float
    session_id: str | None
    response_text: str
    filtered_stderr: str
    rate_limited: bool
    is_error: bool
    error_message: str | None = None
    stalled: bool = False
    stall_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    # Local environment / precondition failure (e.g. missing OS permission or
    # unavailable external session slot) that should not trigger worker/model cooldown.
    skip_cooldown: bool = False


def detect_rate_limit(text: str) -> bool:
    """Detect quota / rate-limit errors in stderr or response payloads."""
    if not text:
        return False
    return any(pat.search(text) for pat in RATE_LIMIT_PATTERNS)


class BaseRunner(ABC):
    """Abstract adapter for headless coding agent CLIs."""

    worker_name: str

    @abstractmethod
    def build_command(
        self,
        ctx: RunContext,
        resume_session_id: str | None = None,
    ) -> list[str]:
        """Build argv list for asyncio.create_subprocess_exec."""

    @abstractmethod
    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        """Parse one NDJSON stdout line into normalized fields."""

    def filter_stderr_noise(self, stderr_text: str) -> str:
        """Remove known harmless warnings/noise from stderr."""
        return stderr_text.strip()

    def prepare_env(self, base_env: dict[str, str], ctx: RunContext) -> dict[str, str]:
        """Prepare subprocess environment variables before applying ctx.extra_env."""
        return dict(base_env)

    async def execute(
        self,
        ctx: RunContext,
        events_path: Path,
        stderr_path: Path,
        resume_session_id: str | None = None,
    ) -> ProcessResult | None:
        """Optional custom execution hook (e.g. stateful JSON-RPC / ACP runners).

        Return a ProcessResult to handle execution directly, or None to use the
        default NDJSON subprocess runner in execute_process().
        """
        return None


def _parse_depth(raw: Any) -> int:
    try:
        depth = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return max(0, depth)


def build_worker_env(
    runner: BaseRunner,
    ctx: RunContext,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build subprocess environment with runner preparation, proxy/TLS protection, and anti-recursion guards."""
    from ..runtime_env import augment_toolchain_path

    source_env = sanitize_child_python_env(base_env if base_env is not None else os.environ)
    prev_depth = _parse_depth(source_env.get("CASTRUN_DEPTH"))
    env = runner.prepare_env(source_env, ctx)
    env.update(ctx.extra_env)
    env = protect_runtime_env(env, source_env)
    env["PATH"] = augment_toolchain_path(env.get("PATH"), home=env.get("HOME") or None)
    env["CASTRUN_SUBAGENT"] = "1"
    env["CASTRUN_DEPTH"] = str(prev_depth + 1)
    env["CASTRUN_WORKER"] = "1"
    env["CASTRUN_WORKER_TASK_ID"] = ctx.task_id
    return env


def resolve_worker_argv(
    argv: list[str],
    base_env: Mapping[str, str] | None = None,
) -> list[str]:
    """Resolve a bare worker executable against clean system PATH (ignoring repo .venv overrides)."""
    if not argv or not argv[0]:
        return argv
    exe = argv[0]
    if os.path.sep in exe or (os.path.altsep and os.path.altsep in exe) or Path(exe).is_absolute():
        return argv
    from ..runtime_env import augment_toolchain_path

    src_env = base_env if base_env is not None else os.environ
    clean_path = augment_toolchain_path(src_env.get("PATH"), home=src_env.get("HOME") or None)
    resolved = shutil.which(exe, path=clean_path)
    if resolved:
        return [resolved, *argv[1:]]
    return argv


async def execute_process(
    runner: BaseRunner,
    ctx: RunContext,
    events_path: Path,
    stderr_path: Path,
    resume_session_id: str | None = None,
) -> ProcessResult:
    """Run a worker subprocess asynchronously, capturing NDJSON stdout and stderr separately."""
    events_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)

    custom = await runner.execute(
        ctx,
        events_path,
        stderr_path,
        resume_session_id=resume_session_id,
    )
    if custom is not None:
        return custom

    argv = resolve_worker_argv(runner.build_command(ctx, resume_session_id=resume_session_id))
    env = build_worker_env(runner, ctx)

    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=ctx.primary_dir,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=10 * 1024 * 1024,
    )

    session_id: str | None = resume_session_id
    deltas: list[str] = []
    final_response: str | None = None
    event_error: str | None = None
    event_is_error = False
    raw_stdout_fallback: list[str] = []
    usage_info: dict[str, Any] = {}
    last_activity = time.monotonic()
    got_activity = False

    async def _read_stdout() -> None:
        nonlocal session_id, final_response, event_error, event_is_error
        nonlocal last_activity, got_activity, usage_info
        assert proc.stdout is not None
        with events_path.open("w", encoding="utf-8") as ev_file:
            while True:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace")
                ev_file.write(line)
                ev_file.flush()
                stripped = line.strip()
                if not stripped:
                    continue
                parsed = runner.parse_event(stripped)
                if parsed is None:
                    raw_stdout_fallback.append(stripped)
                    last_activity = time.monotonic()
                    got_activity = True
                    continue
                if parsed.activity:
                    last_activity = time.monotonic()
                    got_activity = True
                if parsed.usage:
                    usage_info = merge_usage(
                        usage_info,
                        parsed.usage,
                        accumulate=parsed.usage_accumulate,
                    )
                if parsed.session_id:
                    session_id = parsed.session_id
                if parsed.text_delta:
                    deltas.append(parsed.text_delta)
                if parsed.final_response is not None:
                    final_response = parsed.final_response
                if parsed.is_error:
                    event_is_error = True
                    if parsed.error_message:
                        event_error = parsed.error_message

    async def _read_stderr() -> str:
        assert proc.stderr is not None
        data = await proc.stderr.read()
        text = data.decode("utf-8", errors="replace")
        stderr_path.write_text(text, encoding="utf-8")
        return text

    timed_out = False
    stall_reason: str | None = None
    total_timeout = max(10, ctx.timeout_seconds)
    first_to = ctx.first_activity_timeout or 0
    idle_to = ctx.idle_timeout or 0
    raw_stderr = ""
    stdout_task = asyncio.create_task(_read_stdout())
    stderr_task = asyncio.create_task(_read_stderr())
    all_done = asyncio.ensure_future(asyncio.gather(stdout_task, stderr_task, proc.wait()))
    try:
        while True:
            done, _ = await asyncio.wait({all_done}, timeout=1.0)
            if done:
                all_done.result()
                raw_stderr = stderr_task.result()
                break
            now = time.monotonic()
            if now - start > total_timeout:
                timed_out = True
                break
            if first_to and not got_activity and now - start > first_to:
                stall_reason = f"No worker activity within first {first_to}s (init only)"
                break
            if idle_to and got_activity and now - last_activity > idle_to:
                stall_reason = f"Worker idle for more than {idle_to}s"
                break
    finally:
        if timed_out or stall_reason:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3)
            except Exception:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            for t in (stdout_task, stderr_task):
                t.cancel()
            all_done.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            raw_stderr = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.exists() else ""

    duration = round(time.monotonic() - start, 2)
    exit_code = proc.returncode if proc.returncode is not None else -1
    filtered_stderr = runner.filter_stderr_noise(raw_stderr)

    response_text = (
        final_response
        if final_response is not None
        else ("".join(deltas) if deltas else "\n".join(raw_stdout_fallback))
    ).strip()

    if timed_out:
        event_is_error = True
        event_error = f"Timed out after {ctx.timeout_seconds}s"

    if stall_reason:
        event_is_error = True
        event_error = f"Stalled: {stall_reason}"

    combined_err_text = "\n".join(p for p in [filtered_stderr, event_error or "", response_text] if p)
    rate_limited = detect_rate_limit(combined_err_text)

    if exit_code != 0 and not event_error:
        event_is_error = True
        event_error = filtered_stderr or f"{runner.worker_name} exited with code {exit_code}"

    return ProcessResult(
        exit_code=exit_code,
        duration_seconds=duration,
        session_id=session_id,
        response_text=response_text,
        filtered_stderr=filtered_stderr,
        rate_limited=rate_limited,
        is_error=event_is_error or (exit_code != 0),
        error_message=event_error,
        stalled=bool(stall_reason),
        stall_reason=stall_reason,
        usage=usage_info,
    )


def safe_json_loads(line: str) -> dict[str, Any] | None:
    """Safely parse a JSON object line, returning None for non-JSON lines."""
    try:
        obj = json.loads(line)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None
