"""Transient network retry and run-level resume-run."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from contextlib import redirect_stderr

from castrun.cli import _RECURSION_BLOCKED_COMMANDS, build_parser, main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine, _is_transient_network_error
from castrun.models import PlanSpec, TaskSpec
from castrun.runners.base import ProcessResult


def _result(
    *,
    is_error: bool,
    error_message: str | None = None,
    stderr: str = "",
    response_text: str = "",
    task_id: str = "t",
    rate_limited: bool = False,
    stalled: bool = False,
    usage: dict | None = None,
) -> ProcessResult:
    return ProcessResult(
        exit_code=1 if is_error else 0,
        duration_seconds=0.01,
        session_id=None if is_error else f"s-{task_id}",
        response_text=response_text,
        filtered_stderr=stderr,
        rate_limited=rate_limited,
        is_error=is_error,
        error_message=error_message,
        stalled=stalled,
        usage=dict(usage or {}),
    )


class TestTransientNetworkError(unittest.TestCase):
    def test_matches_explicit_network_failures_only(self) -> None:
        positives = [
            "read ECONNRESET",
            "502 Bad Gateway",
            "connect ETIMEDOUT 10.0.0.1:443",
            "429 Too Many Requests",
            "503 Service Unavailable",
            "504 Gateway Timeout",
            "socket hang up",
            "fetch failed",
            "temporary failure in name resolution",
        ]
        for text in positives:
            res = SimpleNamespace(is_error=True, error_message=text, filtered_stderr="")
            self.assertTrue(_is_transient_network_error(res), msg=text)

        negatives = [
            "TypeError: cannot read property",
            "401 Unauthorized",
            "403 Forbidden",
            "404 Not Found",
            "400 Bad Request",
            "pytest failed",
            "SyntaxError: invalid syntax",
            "permission denied",
        ]
        for text in negatives:
            res = SimpleNamespace(is_error=True, error_message=text, filtered_stderr="")
            self.assertFalse(_is_transient_network_error(res), msg=text)

        success = SimpleNamespace(is_error=False, error_message="ECONNRESET", filtered_stderr="")
        self.assertFalse(_is_transient_network_error(success))

        stderr_only = SimpleNamespace(is_error=True, error_message="", filtered_stderr="connection reset by peer")
        self.assertTrue(_is_transient_network_error(stderr_only))


class TestNetworkRetryLoop(unittest.TestCase):
    def _engine(self, root: Path, *, network_retry: dict | None = None) -> tuple[DispatcherEngine, Path]:
        home = root / ".castrun"
        repo = root / "repo"
        repo.mkdir(parents=True)
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        cfg = {**DEFAULT_CONFIG, "default_track": "personal"}
        if network_retry is not None:
            cfg["network_retry"] = network_retry
        save_config(cfg, home_override=home)
        return DispatcherEngine(home_override=home), repo

    def test_retries_503_then_succeeds_with_backoff_and_attempt_reasons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = self._engine(root)
            plan = PlanSpec(
                run_name="net-retry",
                tasks=[
                    TaskSpec(
                        id="only",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        prompt="do the thing",
                    )
                ],
            )
            script = [
                _result(is_error=True, error_message="503 Service Unavailable"),
                _result(is_error=True, error_message="503 Service Unavailable"),
                _result(is_error=False, response_text="recovered", task_id="only"),
            ]
            calls: list[str] = []
            sleeps: list[float] = []

            async def _fast_sleep(delay: float) -> None:
                sleeps.append(delay)

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append(events_path.name)
                return script.pop(0)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
                patch("castrun.engine.asyncio.sleep", side_effect=_fast_sleep),
            ):
                manifest = engine.run_plan(plan, run_id="run-retry")

            self.assertEqual(calls, ["events.jsonl", "events.netretry1.jsonl", "events.netretry2.jsonl"])
            self.assertEqual(sleeps, [3.0, 6.0])
            result = manifest.results["only"]
            self.assertEqual(result.status, "completed")
            self.assertEqual(len(result.attempts), 3)
            self.assertNotIn("retry_reason", result.attempts[0])
            self.assertEqual(result.attempts[1]["retry_reason"], "transient_network")
            self.assertEqual(result.attempts[2]["retry_reason"], "transient_network")
            self.assertFalse(script)

    def test_syntax_error_does_not_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = self._engine(root)
            plan = PlanSpec(
                run_name="no-retry",
                tasks=[
                    TaskSpec(
                        id="only",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        prompt="bad code",
                    )
                ],
            )
            calls: list[str] = []
            sleeps: list[float] = []

            async def _fast_sleep(delay: float) -> None:
                sleeps.append(delay)

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("SyntaxError: invalid syntax\n", encoding="utf-8")
                calls.append(ctx.task_id)
                return _result(is_error=True, error_message="SyntaxError: invalid syntax")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
                patch("castrun.engine.asyncio.sleep", side_effect=_fast_sleep),
            ):
                manifest = engine.run_plan(plan, run_id="run-syntax")

            self.assertEqual(calls, ["only"])
            self.assertEqual(sleeps, [])
            result = manifest.results["only"]
            self.assertEqual(result.status, "failed")
            self.assertEqual(len(result.attempts), 1)
            self.assertNotIn("retry_reason", result.attempts[0])

    def test_respects_configured_max_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = self._engine(
                root,
                network_retry={"max_retries": 1, "base_delay_seconds": 1, "max_delay_seconds": 4},
            )
            plan = PlanSpec(
                run_name="cap",
                tasks=[
                    TaskSpec(
                        id="only",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        prompt="still down",
                    )
                ],
            )
            calls = {"n": 0}

            async def _fast_sleep(delay: float) -> None:
                return None

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls["n"] += 1
                return _result(is_error=True, error_message="ETIMEDOUT")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
                patch("castrun.engine.asyncio.sleep", side_effect=_fast_sleep),
            ):
                manifest = engine.run_plan(plan, run_id="run-cap")

            self.assertEqual(calls["n"], 2)
            self.assertEqual(manifest.results["only"].status, "failed")
            self.assertEqual(len(manifest.results["only"].attempts), 2)

    def test_accumulates_usage_across_network_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = self._engine(root)
            plan = PlanSpec(
                run_name="net-retry-usage",
                tasks=[
                    TaskSpec(
                        id="only",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        prompt="retry with usage",
                    )
                ],
            )
            script = [
                _result(
                    is_error=True,
                    error_message="503 Service Unavailable",
                    usage={"input_tokens": 120, "output_tokens": 10, "total_cost_usd": 0.01},
                ),
                _result(
                    is_error=False,
                    response_text="ok",
                    task_id="only",
                    usage={"input_tokens": 300, "output_tokens": 45, "total_cost_usd": 0.02},
                ),
            ]

            async def _fast_sleep(delay: float) -> None:
                return None

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return script.pop(0)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
                patch("castrun.engine.asyncio.sleep", side_effect=_fast_sleep),
            ):
                manifest = engine.run_plan(plan, run_id="run-retry-usage")

            res = manifest.results["only"]
            self.assertEqual(res.status, "completed")
            self.assertEqual(len(res.attempts), 2)
            self.assertEqual(
                res.attempts[0]["usage"],
                {"input_tokens": 120, "output_tokens": 10, "total_cost_usd": 0.01},
            )
            self.assertEqual(
                res.attempts[1]["usage"],
                {"input_tokens": 300, "output_tokens": 45, "total_cost_usd": 0.02},
            )
            self.assertEqual(
                res.usage,
                {"input_tokens": 420, "output_tokens": 55, "total_cost_usd": 0.03},
            )

    def test_accumulates_usage_across_model_and_rate_limit_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            cfg = {
                **DEFAULT_CONFIG,
                "default_track": "personal",
                "tracks": {
                    "personal": {
                        "preferred_workers": ["codebuddy", "cursor"],
                        "default_profile": "fast",
                        "allow_rate_limit_fallback": True,
                    }
                },
                "models": {
                    "codebuddy": {"fast": ["model-a", "model-b"]},
                    "cursor": {"fast": ["cursor-fast"]},
                },
            }
            save_config(cfg, home_override=home)
            engine = DispatcherEngine(home_override=home)
            plan = PlanSpec(
                run_name="fallback-usage",
                tasks=[
                    TaskSpec(
                        id="fb",
                        workspace=str(repo),
                        track="personal",
                        profile="fast",
                        allow_fallback=True,
                        prompt="fallback usage",
                    )
                ],
            )
            script = [
                # Attempt 1: codebuddy:model-a stalls -> triggers same-worker model fallback
                _result(
                    is_error=True,
                    stalled=True,
                    error_message="Stalled",
                    usage={"input_tokens": 100, "output_tokens": 0, "duration_ms": 500},
                ),
                # Attempt 2: codebuddy:model-b hits rate limit with acp_unavailable -> triggers cross-worker fallback
                _result(
                    is_error=True,
                    rate_limited=True,
                    error_message="429 Too Many Requests",
                    usage={"acp_unavailable": True, "duration_ms": 300},
                ),
                # Attempt 3: cursor:cursor-fast succeeds with real token counts
                _result(
                    is_error=False,
                    response_text="done via cursor",
                    task_id="fb",
                    usage={
                        "input_tokens": 450,
                        "output_tokens": 90,
                        "total_cost_usd": 0.04,
                        "duration_ms": 700,
                    },
                ),
            ]

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return script.pop(0)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.quota.is_worker_binary_available", return_value=True),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-fb-usage")

            res = manifest.results["fb"]
            self.assertEqual(res.status, "completed")
            self.assertEqual(len(res.attempts), 3)
            self.assertEqual(res.attempts[0]["worker"], "codebuddy")
            self.assertEqual(res.attempts[0]["model"], "model-a")
            self.assertEqual(res.attempts[0]["usage"]["input_tokens"], 100)
            self.assertEqual(res.attempts[1]["worker"], "codebuddy")
            self.assertEqual(res.attempts[1]["model"], "model-b")
            self.assertEqual(res.attempts[1]["usage"], {"acp_unavailable": True, "duration_ms": 300})
            self.assertEqual(res.attempts[2]["worker"], "cursor")
            self.assertEqual(res.attempts[2]["model"], "cursor-fast")
            self.assertEqual(res.attempts[2]["usage"]["input_tokens"], 450)
            # Merged task usage sums all attempts and drops acp_unavailable
            self.assertNotIn("acp_unavailable", res.usage)
            self.assertEqual(res.usage["input_tokens"], 550)
            self.assertEqual(res.usage["output_tokens"], 90)
            self.assertEqual(res.usage["total_cost_usd"], 0.04)
            self.assertEqual(res.usage["duration_ms"], 1500)

    def test_resume_task_preserves_and_accumulates_attempts_and_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = self._engine(root)
            plan = PlanSpec(
                run_name="resume-usage",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        prompt="initial task",
                    )
                ],
            )
            first_res = _result(
                is_error=False,
                response_text="first pass",
                task_id="t1",
                usage={
                    "input_tokens": 500,
                    "cache_read_input_tokens": 100,
                    "output_tokens": 60,
                    "total_cost_usd": 0.01,
                    "num_turns": 1,
                },
            )
            resume_1 = _result(
                is_error=False,
                response_text="second pass",
                task_id="t1",
                usage={
                    "input_tokens": 250,
                    "cache_read_input_tokens": 400,
                    "output_tokens": 40,
                    "total_cost_usd": 0.02,
                    "num_turns": 1,
                },
            )
            resume_2 = _result(
                is_error=False,
                response_text="third pass",
                task_id="t1",
                usage={
                    "input_tokens": 150,
                    "output_tokens": 25,
                    "total_cost_usd": 0.005,
                    "num_turns": 2,
                },
            )

            script = [first_res, resume_1, resume_2]

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return script.pop(0)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-resume-usage")
                after_first_resume = engine.resume_task("run-resume-usage", "t1", "follow-up 1")
                after_second_resume = engine.resume_task("run-resume-usage", "t1", "follow-up 2")

            self.assertEqual(len(after_first_resume.attempts), 2)
            self.assertTrue(after_first_resume.attempts[1].get("resumed"))
            self.assertEqual(after_first_resume.attempts[1]["usage"]["input_tokens"], 250)
            self.assertEqual(
                after_first_resume.usage,
                {
                    "input_tokens": 750,
                    "cache_read_input_tokens": 500,
                    "output_tokens": 100,
                    "total_cost_usd": 0.03,
                    "num_turns": 2,
                },
            )

            self.assertEqual(len(after_second_resume.attempts), 3)
            self.assertNotIn("resumed", after_second_resume.attempts[0])
            self.assertTrue(after_second_resume.attempts[1].get("resumed"))
            self.assertTrue(after_second_resume.attempts[2].get("resumed"))
            self.assertEqual(
                after_second_resume.usage,
                {
                    "input_tokens": 900,
                    "cache_read_input_tokens": 500,
                    "output_tokens": 125,
                    "total_cost_usd": 0.035,
                    "num_turns": 4,
                },
            )
            reloaded = engine.store.load_manifest("run-resume-usage")
            self.assertEqual(len(reloaded.results["t1"].attempts), 3)
            self.assertEqual(reloaded.results["t1"].usage, after_second_resume.usage)


class TestResumeRun(unittest.TestCase):
    def test_skips_completed_and_reruns_failed_plus_downstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)
            plan = PlanSpec(
                run_name="dag",
                tasks=[
                    TaskSpec(id="a", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                    TaskSpec(
                        id="b",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["a"],
                        prompt="b",
                    ),
                    TaskSpec(
                        id="c",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["b"],
                        prompt="c",
                    ),
                ],
            )

            async def _first(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                if ctx.task_id == "b":
                    return _result(is_error=True, error_message="SyntaxError: boom", task_id="b")
                return _result(is_error=False, response_text=f"done-{ctx.task_id}", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_first),
            ):
                first = engine.run_plan(plan, run_id="run-dag")

            self.assertEqual(first.results["a"].status, "completed")
            self.assertEqual(first.results["b"].status, "failed")
            self.assertEqual(first.results["c"].status, "skipped")
            # A downstream task already marked completed must still re-run, because b is.
            first.results["c"].status = "completed"
            first.results["c"].response_summary = "stale-c"
            engine.store.save_task_summary("run-dag", first.results["c"])
            engine.store.save_manifest(first)
            summary_path = engine.store.task_dir("run-dag", "a") / "summary.json"
            preserved = summary_path.read_text(encoding="utf-8")
            self.assertIn("done-a", preserved)

            calls: list[str] = []
            prompts: dict[str, str] = {}

            async def _second(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append(ctx.task_id)
                prompts[ctx.task_id] = ctx.prompt
                return _result(is_error=False, response_text=f"rerun-{ctx.task_id}", task_id=ctx.task_id)

            async def _fast_sleep(delay: float) -> None:
                return None

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_second),
                patch("castrun.engine.asyncio.sleep", side_effect=_fast_sleep),
            ):
                resumed = engine.resume_run("run-dag")

            self.assertEqual(calls, ["b", "c"])
            self.assertIn("done-a", prompts["b"])
            self.assertIn("rerun-b", prompts["c"])
            self.assertEqual(summary_path.read_text(encoding="utf-8"), preserved)
            self.assertEqual(resumed.results["a"].response_summary, "done-a")
            self.assertEqual(resumed.results["a"].status, "completed")
            self.assertEqual(resumed.results["b"].status, "completed")
            self.assertEqual(resumed.results["c"].status, "completed")
            self.assertEqual(resumed.status, "completed")
            self.assertEqual(resumed.run_id, "run-dag")
            raw = json.loads((engine.store.run_dir("run-dag") / "manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(raw.get("finished_at"))
            self.assertEqual(raw["status"], "completed")

    def test_no_verify_failed_keeps_verify_failed_but_reruns_downstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)
            plan = PlanSpec(
                run_name="verify",
                tasks=[
                    TaskSpec(id="a", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                    TaskSpec(
                        id="b",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["a"],
                        prompt="b",
                    ),
                ],
            )

            async def _first(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                if ctx.task_id == "b":
                    return _result(is_error=True, error_message="verify", task_id="b")
                return _result(is_error=False, response_text="done-a", task_id="a")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_first),
            ):
                first = engine.run_plan(plan, run_id="run-vf")

            first.results["b"].status = "verify_failed"
            engine.store.save_task_summary("run-vf", first.results["b"])
            engine.store.save_manifest(first)
            kept = (engine.store.task_dir("run-vf", "b") / "summary.json").read_text(encoding="utf-8")

            calls: list[str] = []

            async def _second(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append(ctx.task_id)
                return _result(is_error=False, response_text=f"rerun-{ctx.task_id}", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_second),
            ):
                skipped = engine.resume_run("run-vf", include_verify_failed=False)

            self.assertEqual(calls, [])
            self.assertEqual(skipped.results["b"].status, "verify_failed")
            self.assertEqual(skipped.results["a"].response_summary, "done-a")
            self.assertEqual((engine.store.task_dir("run-vf", "b") / "summary.json").read_text(encoding="utf-8"), kept)
            self.assertEqual(skipped.status, "completed_with_errors")

            calls.clear()
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_second),
            ):
                reran = engine.resume_run("run-vf")

            self.assertEqual(calls, ["b"])
            self.assertEqual(reran.results["b"].status, "completed")
            self.assertEqual(reran.results["a"].response_summary, "done-a")
            self.assertEqual(reran.status, "completed")

    def test_transitive_dependency_skip_propagation_in_run_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)
            plan = PlanSpec(
                run_name="chain-skip",
                tasks=[
                    TaskSpec(id="a", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                    TaskSpec(
                        id="b",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["a"],
                        prompt="b",
                    ),
                    TaskSpec(
                        id="c",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["b"],
                        prompt="c",
                    ),
                    TaskSpec(
                        id="d",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["c"],
                        prompt="d",
                    ),
                ],
            )
            calls: list[str] = []

            async def _always_fail_a(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append(ctx.task_id)
                return _result(is_error=True, error_message="SyntaxError: a failed", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_always_fail_a),
            ):
                first = engine.run_plan(plan, run_id="run-chain")

            self.assertEqual(calls, ["a"])
            self.assertEqual(first.status, "completed_with_errors")
            self.assertEqual(first.results["a"].status, "failed")
            for tid in ("b", "c", "d"):
                self.assertIn(tid, first.results, msg=f"Missing transitive skipped result for {tid}")
                self.assertEqual(first.results[tid].status, "skipped")
                self.assertTrue((engine.store.task_dir("run-chain", tid) / "summary.json").is_file())

            # Remove downstream results to simulate an interrupted manifest before resume_run
            for tid in ("b", "c", "d"):
                first.results.pop(tid, None)
            engine.store.save_manifest(first)
            calls.clear()

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_always_fail_a),
            ):
                resumed = engine.resume_run("run-chain")

            self.assertEqual(calls, ["a"])
            self.assertEqual(resumed.status, "completed_with_errors")
            self.assertEqual(resumed.results["a"].status, "failed")
            for tid in ("b", "c", "d"):
                self.assertIn(tid, resumed.results, msg=f"Missing transitive skipped result on resume for {tid}")
                self.assertEqual(resumed.results[tid].status, "skipped")

    def test_resume_task_does_not_mark_run_completed_when_plan_tasks_missing_from_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)
            plan = PlanSpec(
                run_name="partial-resume-task",
                tasks=[
                    TaskSpec(id="a", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                    TaskSpec(
                        id="b",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["a"],
                        prompt="b",
                    ),
                ],
            )

            async def _fail_a(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return _result(is_error=True, error_message="SyntaxError: boom", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fail_a),
            ):
                manifest = engine.run_plan(plan, run_id="run-partial")

            # Simulate an interrupted run where task 'b' was never recorded in manifest.results
            manifest.results.pop("b", None)
            engine.store.save_manifest(manifest)

            async def _succeed(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return _result(is_error=False, response_text="fixed-a", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_succeed),
            ):
                updated = engine.resume_task("run-partial", "a", "fix a")

            self.assertEqual(updated.status, "completed")
            reloaded = engine.store.load_manifest("run-partial")
            self.assertEqual(reloaded.status, "completed_with_errors")

            # Once all tasks in plan.tasks are completed, resume_task marks manifest completed
            reloaded.results["b"] = type(updated)(
                task_id="b",
                status="completed",
                worker=updated.worker,
                model=updated.model,
            )
            engine.store.save_manifest(reloaded)
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_succeed),
            ):
                engine.resume_task("run-partial", "a", "polish a")
            final_manifest = engine.store.load_manifest("run-partial")
            self.assertEqual(final_manifest.status, "completed")

    def test_run_plan_marks_completed_with_errors_when_plan_tasks_still_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)
            plan = PlanSpec(
                run_name="run-still-open",
                tasks=[
                    TaskSpec(id="a", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                ],
            )

            async def _return_completed_without_recording(
                run_id, task, route, manifest, config, locks, manifest_lock
            ):
                from castrun.models import TaskResult

                return TaskResult(
                    task_id=task.id,
                    status="completed",
                    worker=route.worker,
                    model=route.model,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch.object(engine, "_execute_single_task", side_effect=_return_completed_without_recording),
            ):
                missing_res_manifest = engine.run_plan(plan, run_id="run-open-missing")

            self.assertNotIn("a", missing_res_manifest.results)
            self.assertEqual(missing_res_manifest.status, "completed_with_errors")

            async def _record_non_completed_status(
                run_id, task, route, manifest, config, locks, manifest_lock
            ):
                from castrun.models import TaskResult

                manifest.results[task.id] = TaskResult(
                    task_id=task.id,
                    status="verify_failed",
                    worker=route.worker,
                    model=route.model,
                )
                return TaskResult(
                    task_id=task.id,
                    status="completed",
                    worker=route.worker,
                    model=route.model,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch.object(engine, "_execute_single_task", side_effect=_record_non_completed_status),
            ):
                non_completed_manifest = engine.run_plan(plan, run_id="run-open-non-completed")

            self.assertEqual(non_completed_manifest.results["a"].status, "verify_failed")
            self.assertEqual(non_completed_manifest.status, "completed_with_errors")

    def test_resume_run_clears_stale_skipped_results_while_running(self) -> None:
        from castrun.timeline import get_run_live_detail, list_runs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)
            plan = PlanSpec(
                run_name="dag-live-reset",
                tasks=[
                    TaskSpec(id="a", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                    TaskSpec(
                        id="b",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["a"],
                        prompt="b",
                    ),
                    TaskSpec(
                        id="c",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["b"],
                        prompt="c",
                    ),
                ],
            )

            async def _first(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                if ctx.task_id == "b":
                    return _result(is_error=True, error_message="SyntaxError: boom", task_id="b")
                return _result(is_error=False, response_text=f"done-{ctx.task_id}", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_first),
            ):
                first = engine.run_plan(plan, run_id="run-live-reset")

            self.assertEqual(first.results["b"].status, "failed")
            self.assertEqual(first.results["c"].status, "skipped")
            self.assertTrue((engine.store.task_dir("run-live-reset", "c") / "summary.json").is_file())

            mid_snapshots: dict[str, object] = {}

            async def _second(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                if ctx.task_id == "b":
                    raw = json.loads(
                        (engine.store.run_dir("run-live-reset") / "manifest.json").read_text(encoding="utf-8")
                    )
                    mid_snapshots["manifest_results_keys"] = sorted(raw["results"].keys())
                    mid_snapshots["c_summary_exists"] = (
                        engine.store.task_dir("run-live-reset", "c") / "summary.json"
                    ).exists()
                    mid_snapshots["c_status_exists"] = (
                        engine.store.task_dir("run-live-reset", "c") / "status.json"
                    ).exists()
                    runs = {r["run_id"]: r for r in list_runs(limit=10, home_override=home)}
                    mid_snapshots["list_entry"] = runs["run-live-reset"]
                    mid_snapshots["detail"] = get_run_live_detail("run-live-reset", home_override=home)
                return _result(is_error=False, response_text=f"rerun-{ctx.task_id}", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_second),
            ):
                resumed = engine.resume_run("run-live-reset")

            self.assertEqual(mid_snapshots["manifest_results_keys"], ["a"])
            self.assertFalse(mid_snapshots["c_summary_exists"])
            self.assertFalse(mid_snapshots["c_status_exists"])
            list_entry = mid_snapshots["list_entry"]
            assert isinstance(list_entry, dict)
            self.assertEqual(list_entry["completed_count"], 1)
            self.assertEqual(list_entry["failed_count"], 0)
            active_by_id = {t["task_id"]: t["status"] for t in list_entry["active_tasks"]}
            self.assertEqual(active_by_id, {"a": "completed", "b": "running", "c": "pending"})
            detail = mid_snapshots["detail"]
            assert isinstance(detail, dict)
            detail_by_id = {t["task_id"]: t["status"] for t in detail["tasks"]}
            self.assertEqual(detail_by_id, {"a": "completed", "b": "running", "c": "pending"})
            self.assertEqual(resumed.status, "completed")
            self.assertEqual(engine.store.load_runner_pid("run-live-reset"), os.getpid())
            self.assertEqual({k: v.status for k, v in resumed.results.items()}, {
                "a": "completed",
                "b": "completed",
                "c": "completed",
            })


class TestResumeRunCli(unittest.TestCase):
    def test_parser_flags_and_recursion_block(self) -> None:
        self.assertIn("resume-run", _RECURSION_BLOCKED_COMMANDS)
        parser = build_parser()
        args = parser.parse_args(
            ["resume-run", "run-9", "--origin", "cursor", "--no-verify-failed", "--refresh-quota", "--detach"]
        )
        self.assertEqual(args.command, "resume-run")
        self.assertEqual(args.run_id, "run-9")
        self.assertEqual(args.origin, "cursor")
        self.assertTrue(args.no_verify_failed)
        self.assertTrue(args.refresh_quota)
        self.assertTrue(args.detach)

        example = json.loads(
            (Path(__file__).resolve().parents[1] / "config.example.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            example["network_retry"],
            {"max_retries": 2, "base_delay_seconds": 3, "max_delay_seconds": 20},
        )

        with patch.dict(
            os.environ,
            {"CASTRUN_WORKER": "1", "CASTRUN_WORKER_TASK_ID": "t-sub-9"},
            clear=False,
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                rc = cli_main(["resume-run", "run-9"])
        self.assertEqual(rc, 5)
        self.assertIn(
            "你是被派来执行任务的 Worker，禁止再次调用 castrun 向下派发；"
            "请直接完成本任务，做不到的部分写入最终汇报。",
            err.getvalue(),
        )
        self.assertIn("resume-run", err.getvalue())
        self.assertIn("t-sub-9", err.getvalue())


if __name__ == "__main__":
    unittest.main()
