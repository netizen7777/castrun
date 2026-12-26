"""Unit tests for pure-stdlib usage helpers and multi-turn runner usage accumulation."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from castrun.models import TaskResult
from castrun.runners.base import BaseRunner, ParsedEvent, RunContext, execute_process
from castrun.runners.codex import CodexRunner
from castrun.usage import (
    ADDITIVE_NUMERIC_KEYS,
    TOKEN_COUNTER_KEYS,
    has_token_usage,
    merge_usage,
    summarize_run_usage,
)


class _ScriptedCodexRunner(CodexRunner):
    """CodexRunner subclass that emits scripted NDJSON lines via Python subprocess."""

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def build_command(self, ctx: RunContext, resume_session_id: str | None = None) -> list[str]:
        payload = json.dumps(self._lines)
        code = (
            "import json, sys\n"
            f"for line in json.loads({payload!r}):\n"
            "    sys.stdout.write(line + '\\n')\n"
            "    sys.stdout.flush()\n"
        )
        return [sys.executable, "-c", code]


class _OverwriteUsageRunner(BaseRunner):
    """Runner emitting multiple terminal-style usage events (usage_accumulate=False)."""

    worker_name = "claude"

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = events

    def build_command(self, ctx: RunContext, resume_session_id: str | None = None) -> list[str]:
        payload = json.dumps([json.dumps(ev) for ev in self._events])
        code = (
            "import json, sys\n"
            f"for line in json.loads({payload!r}):\n"
            "    sys.stdout.write(line + '\\n')\n"
            "    sys.stdout.flush()\n"
        )
        return [sys.executable, "-c", code]

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        obj = json.loads(raw_line)
        return ParsedEvent(
            final_response=obj.get("result"),
            usage=obj.get("usage"),
            usage_accumulate=False,
        )


def test_constants_and_has_token_usage() -> None:
    expected_tokens = {
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "thinking_tokens",
        "reasoning_tokens",
        "total_tokens",
    }
    assert set(TOKEN_COUNTER_KEYS) == expected_tokens
    for key in expected_tokens | {"total_cost_usd", "num_turns", "duration_ms", "duration_seconds"}:
        assert key in ADDITIVE_NUMERIC_KEYS

    assert has_token_usage({"input_tokens": 120}) is True
    assert has_token_usage({"output_tokens": 0}) is True
    assert has_token_usage({"thinking_tokens": 50}) is True
    assert has_token_usage({"reasoning_tokens": 30}) is True
    assert has_token_usage({"cache_creation_input_tokens": 10}) is True

    assert has_token_usage(None) is False
    assert has_token_usage({}) is False
    assert has_token_usage({"acp_unavailable": True, "duration_ms": 1000, "num_turns": 2}) is False
    assert has_token_usage({"total_cost_usd": 0.12}) is False
    assert has_token_usage({"input_tokens": True}) is False
    assert has_token_usage({"output_tokens": False}) is False
    assert has_token_usage({"input_tokens": "100"}) is False
    assert has_token_usage({"input_tokens": float("nan")}) is False
    assert has_token_usage({"input_tokens": float("inf")}) is False


def test_merge_usage_accumulate_and_overwrite() -> None:
    base = {
        "input_tokens": 1000,
        "output_tokens": 200,
        "cache_read_input_tokens": 500,
        "total_cost_usd": 0.1,
        "num_turns": 1,
        "duration_ms": 1200,
        "usage_source": "stream_json",
    }
    delta = {
        "input_tokens": 400,
        "output_tokens": 80,
        "cache_read_input_tokens": 250,
        "total_cost_usd": 0.2,
        "num_turns": 2,
        "duration_ms": 800,
    }
    merged = merge_usage(base, delta, accumulate=True)
    # Must not mutate inputs
    assert base["input_tokens"] == 1000
    assert delta["input_tokens"] == 400

    assert merged == {
        "input_tokens": 1400,
        "output_tokens": 280,
        "cache_read_input_tokens": 750,
        "total_cost_usd": 0.3,
        "num_turns": 3,
        "duration_ms": 2000,
        "usage_source": "stream_json",
    }

    overwritten = merge_usage(base, delta, accumulate=False)
    assert overwritten["input_tokens"] == 400
    assert overwritten["output_tokens"] == 80
    assert overwritten["total_cost_usd"] == 0.2
    assert overwritten["usage_source"] == "stream_json"


def test_merge_usage_clears_acp_unavailable_once_real_tokens_present() -> None:
    unavail = {"acp_unavailable": True, "duration_ms": 900, "num_turns": 1}
    recovered = {
        "input_tokens": 300,
        "output_tokens": 50,
        "usage_source": "local_session_jsonl",
    }
    merged = merge_usage(unavail, recovered, accumulate=True)
    assert "acp_unavailable" not in merged
    assert merged["input_tokens"] == 300
    assert merged["output_tokens"] == 50
    assert merged["duration_ms"] == 900
    assert merged["usage_source"] == "local_session_jsonl"

    # Reverse order: real tokens first, then acp_unavailable attempt
    merged_rev = merge_usage(recovered, unavail, accumulate=True)
    assert "acp_unavailable" not in merged_rev
    assert merged_rev["input_tokens"] == 300

    # Both unavailable keeps flag and sums duration
    both_unavail = merge_usage(
        {"acp_unavailable": True, "duration_ms": 400},
        {"acp_unavailable": True, "duration_ms": 600},
        accumulate=True,
    )
    assert both_unavail == {"acp_unavailable": True, "duration_ms": 1000}


def test_codex_multi_turn_accumulation_via_execute_process(tmp_path: Path) -> None:
    runner = _ScriptedCodexRunner(
        [
            json.dumps({"type": "thread.started", "thread_id": "thr-multi-1"}),
            json.dumps({"type": "turn.started"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "Part 1. "},
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 1200,
                        "cached_input_tokens": 800,
                        "output_tokens": 150,
                        "reasoning_output_tokens": 40,
                        "total_tokens": 1350,
                    },
                }
            ),
            json.dumps({"type": "turn.started"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "Part 2."},
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 2500,
                        "cached_input_tokens": 2000,
                        "output_tokens": 300,
                        "reasoning_output_tokens": 60,
                        "total_tokens": 2800,
                    },
                }
            ),
        ]
    )

    parsed_turn = runner.parse_event(
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}})
    )
    assert parsed_turn is not None
    assert parsed_turn.usage_accumulate is True

    ctx = RunContext(task_id="t-codex", prompt="demo", primary_dir=str(tmp_path))
    res = asyncio.run(
        execute_process(
            runner,
            ctx,
            tmp_path / "events.jsonl",
            tmp_path / "stderr.log",
        )
    )
    assert res.is_error is False
    assert res.session_id == "thr-multi-1"
    assert res.response_text == "Part 1. Part 2."
    assert res.usage == {
        "input_tokens": 3700,
        "cache_read_input_tokens": 2800,
        "output_tokens": 450,
        "reasoning_tokens": 100,
        "total_tokens": 4150,
    }


def test_non_accumulating_runner_preserves_overwrite_semantics(tmp_path: Path) -> None:
    runner = _OverwriteUsageRunner(
        [
            {"usage": {"input_tokens": 500, "output_tokens": 50, "total_cost_usd": 0.01}},
            {
                "result": "done",
                "usage": {"input_tokens": 1200, "output_tokens": 140, "total_cost_usd": 0.03},
            },
        ]
    )
    ctx = RunContext(task_id="t-overwrite", prompt="demo", primary_dir=str(tmp_path))
    res = asyncio.run(
        execute_process(
            runner,
            ctx,
            tmp_path / "events.jsonl",
            tmp_path / "stderr.log",
        )
    )
    assert res.is_error is False
    assert res.usage == {
        "input_tokens": 1200,
        "output_tokens": 140,
        "total_cost_usd": 0.03,
    }


def test_summarize_run_usage_groups_by_worker_and_model() -> None:
    results: list[Any] = [
        TaskResult(
            task_id="t1",
            status="completed",
            worker="claude",
            model="sonnet",
            usage={
                "input_tokens": 1000,
                "cache_read_input_tokens": 4000,
                "cache_creation_input_tokens": 500,
                "output_tokens": 300,
                "total_cost_usd": 0.05,
                "num_turns": 2,
            },
        ),
        {
            "task_id": "t2",
            "status": "completed",
            "worker": "claude",
            "model": "sonnet",
            "usage": {
                "input_tokens": 500,
                "cache_read_input_tokens": 2000,
                "output_tokens": 200,
                "total_cost_usd": 0.025,
                "num_turns": 1,
            },
        },
        TaskResult(
            task_id="t3",
            status="completed",
            worker="codex",
            model="gpt-5-codex",
            usage={
                "input_tokens": 3000,
                "cache_read_input_tokens": 2400,
                "output_tokens": 250,
                "reasoning_tokens": 80,
            },
        ),
        TaskResult(
            task_id="t4",
            status="completed",
            worker="antigravity",
            model="gemini-pro",
            usage={
                "input_tokens": 800,
                "cache_read_input_tokens": 1200,
                "output_tokens": 150,
                "thinking_tokens": 90,
                "total_tokens": 2240,
            },
        ),
        TaskResult(
            task_id="t5",
            status="completed",
            worker="codebuddy",
            model="default",
            usage={"acp_unavailable": True, "duration_ms": 1500},
        ),
        {
            "task_id": "t6",
            "status": "skipped",
            "worker": "cursor",
            "model": "auto",
            "usage": {},
        },
    ]

    summary = summarize_run_usage(results)
    assert summary["has_usage"] is True
    assert summary["tasks_total"] == 6
    assert summary["tasks_with_usage"] == 4
    assert summary["tasks_unavailable"] == 1

    totals = summary["totals"]
    assert totals["input_tokens"] == 5300
    assert totals["cache_read_input_tokens"] == 9600
    assert totals["cache_creation_input_tokens"] == 500
    assert totals["output_tokens"] == 900
    assert totals["thinking_tokens"] == 90
    assert totals["reasoning_tokens"] == 80
    # claude t1 (5800) + claude t2 (2700) + codex t3 (3000+250=3250) + agy t4 (2240)
    assert totals["total_tokens"] == 13990
    assert totals["total_cost_usd"] == 0.075
    assert totals["num_turns"] == 3

    by_worker = {(g["worker"], g["model"]): g for g in summary["by_worker"]}
    assert by_worker[("claude", "sonnet")] == {
        "worker": "claude",
        "model": "sonnet",
        "tasks": 2,
        "input_tokens": 1500,
        "cache_read_input_tokens": 6000,
        "cache_creation_input_tokens": 500,
        "output_tokens": 500,
        "thinking_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 8500,
        "total_cost_usd": 0.075,
    }
    assert by_worker[("codex", "gpt-5-codex")]["total_tokens"] == 3250
    assert by_worker[("codex", "gpt-5-codex")]["reasoning_tokens"] == 80
    assert by_worker[("antigravity", "gemini-pro")]["thinking_tokens"] == 90
    assert by_worker[("codebuddy", "default")]["tasks"] == 1
    assert by_worker[("codebuddy", "default")]["total_tokens"] == 0


def test_summarize_run_usage_empty_and_unavailable_only() -> None:
    empty = summarize_run_usage([])
    assert empty["has_usage"] is False
    assert empty["tasks_total"] == 0
    assert empty["tasks_with_usage"] == 0
    assert empty["tasks_unavailable"] == 0
    assert empty["by_worker"] == []

    unavail_only = summarize_run_usage(
        [
            {"worker": "codebuddy", "model": "auto", "usage": {"acp_unavailable": True}},
        ]
    )
    assert unavail_only["has_usage"] is False
    assert unavail_only["tasks_total"] == 1
    assert unavail_only["tasks_with_usage"] == 0
    assert unavail_only["tasks_unavailable"] == 1
