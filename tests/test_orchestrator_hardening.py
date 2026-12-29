"""Integration tests for orchestrator hardening (Task 4)."""

from __future__ import annotations

import copy
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from castrun.cast import run_cast
from castrun.cli import _cmd_inspect, main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.i18n import use_lang
from castrun.models import PlanSpec, TaskResult, TaskSpec
from castrun.runners.base import ProcessResult


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Demo User")
    _git(repo, "config", "user.email", "demo@example.com")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")


def _proc_result(
    *,
    response_text: str = "done",
    session_id: str | None = "sess-1",
    is_error: bool = False,
    error_message: str | None = None,
    exit_code: int = 0,
) -> ProcessResult:
    return ProcessResult(
        exit_code=exit_code if not is_error else (exit_code or 1),
        duration_seconds=0.02,
        session_id=session_id,
        response_text=response_text,
        filtered_stderr="",
        rate_limited=False,
        is_error=is_error,
        error_message=error_message,
        stalled=False,
        usage={},
    )


def _make_config() -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["default_track"] = "default"
    cfg["models"]["antigravity"] = {
        "fast": "gemini-4-carbon",
        "balanced": "gemini-4-carbon",
        "strong": "gemini-4-neon",
    }
    cfg["worker_options"]["antigravity"] = {
        "effort": {
            "fast": "medium",
            "balanced": "high",
            "strong": "xhigh",
        }
    }
    cfg["tracks"]["default"] = {
        "description": "Default track",
        "preferred_workers": ["antigravity", "cursor"],
        "default_profile": "fast",
        "escalate_track": "hard",
    }
    cfg["tracks"]["hard"] = {
        "description": "Hard track",
        "preferred_workers": ["antigravity"],
        "default_profile": "strong",
    }
    return cfg


def _fake_discover_rows(installed_ids: list[str]) -> list[dict]:
    return [
        {
            "id": wid,
            "name": wid.title(),
            "transport": "cli",
            "installed": wid in installed_ids,
            "binary_path": f"/usr/local/bin/{wid}" if wid in installed_ids else None,
            "tracks": ["default", "hard"],
            "cooldown_remaining_seconds": 0,
            "cooldown_reason": None,
            "login": f"{wid} login",
        }
        for wid in ("antigravity", "cursor", "codebuddy", "claude", "codex")
    ]


class TestOrchestratorHardening(unittest.TestCase):
    def _setup_engine(self, root: Path) -> tuple[DispatcherEngine, Path, Path]:
        home = root / ".castrun"
        repo = root / "sample-app"
        _init_git_repo(repo)
        save_config(_make_config(), home_override=home)
        return DispatcherEngine(home_override=home, origin="antigravity"), home, repo

    def test_shared_context_propagated_and_effort_clamped_on_initial_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, _home, repo = self._setup_engine(Path(tmp))
            plan = PlanSpec(
                run_name="prefix-and-clamp",
                shared_context="SHARED_CONTEXT_SENTINEL_42",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        effort="xhigh",
                        allow_fallback=False,
                        prompt="Implement feature alpha.",
                    )
                ],
            )
            captured: list[tuple[object, str | None]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                captured.append((ctx, resume_session_id))
                return _proc_result(response_text="ok", session_id="s-init")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-prefix-clamp")

            self.assertEqual(len(captured), 1)
            ctx, sid = captured[0]
            self.assertIsNone(sid)
            self.assertTrue(ctx.prompt.startswith("## 公共上下文\nSHARED_CONTEXT_SENTINEL_42"))
            self.assertEqual(ctx.effort, "high")
            res = manifest.results["t1"]
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.effort, "high")

    def test_resume_escalate_same_worker_different_model_resets_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, _home, repo = self._setup_engine(Path(tmp))
            plan = PlanSpec(
                run_name="esc-same-worker",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        profile="fast",
                        allow_fallback=False,
                        prompt="ORIGINAL_TASK_REQUIREMENT_XYZ",
                    )
                ],
            )
            calls: list[tuple[object, str | None]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((ctx, resume_session_id))
                if len(calls) == 1:
                    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
                    return _proc_result(
                        response_text="partial",
                        session_id="sess-carbon-1",
                        is_error=True,
                        error_message="initial failure detail",
                    )
                return _proc_result(response_text="fixed", session_id="sess-neon-2")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-esc-1")
                resumed = engine.resume_task("run-esc-1", "t1", "Fix the failure", escalate=True)

            self.assertEqual(len(calls), 2)
            resume_ctx, resume_sid = calls[1]
            self.assertIsNone(resume_sid)
            self.assertEqual(resume_ctx.model, "gemini-4-neon")
            self.assertEqual(resume_ctx.effort, "xhigh")
            self.assertIn("ORIGINAL_TASK_REQUIREMENT_XYZ", resume_ctx.prompt)
            self.assertIn("initial failure detail", resume_ctx.prompt)
            self.assertIn("app.py", resume_ctx.prompt)
            self.assertIn("Fix the failure", resume_ctx.prompt)
            self.assertEqual(resumed.effort, "xhigh")
            self.assertEqual(resumed.session_id, "sess-neon-2")

    def test_resume_escalate_same_worker_same_model_still_resets_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, home, repo = self._setup_engine(Path(tmp))
            cfg = _make_config()
            cfg["models"]["antigravity"]["strong"] = "gemini-4-carbon"
            save_config(cfg, home_override=home)

            plan = PlanSpec(
                run_name="esc-same-model",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        profile="fast",
                        allow_fallback=False,
                        prompt="KEEP_ORIGINAL_PROMPT",
                    )
                ],
            )
            calls: list[tuple[object, str | None]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((ctx, resume_session_id))
                return _proc_result(response_text="ok", session_id=f"sess-{len(calls)}")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-esc-same")
                resumed = engine.resume_task("run-esc-same", "t1", "Try harder", escalate=True)

            self.assertEqual(len(calls), 2)
            resume_ctx, resume_sid = calls[1]
            self.assertIsNone(resume_sid)
            self.assertIn("KEEP_ORIGINAL_PROMPT", resume_ctx.prompt)
            # strong effort xhigh clamped to high on gemini-4-carbon
            self.assertEqual(resume_ctx.effort, "high")
            self.assertEqual(resumed.effort, "high")

    def test_resume_plain_keeps_session_and_locks_model_and_effort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, _home, repo = self._setup_engine(Path(tmp))
            plan = PlanSpec(
                run_name="plain-resume",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        effort="medium",
                        allow_fallback=False,
                        prompt="Original task prompt",
                    )
                ],
            )
            calls: list[tuple[object, str | None]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((ctx, resume_session_id))
                return _proc_result(response_text="ok", session_id="sess-keep")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-plain")
                resumed = engine.resume_task("run-plain", "t1", "Continue step 2")

            self.assertEqual(len(calls), 2)
            resume_ctx, resume_sid = calls[1]
            self.assertEqual(resume_sid, "sess-keep")
            self.assertEqual(resume_ctx.model, "gemini-4-carbon")
            self.assertEqual(resume_ctx.effort, "medium")
            self.assertEqual(resume_ctx.prompt, "Continue step 2")
            self.assertEqual(resumed.effort, "medium")

    def test_resume_explicit_model_override_resets_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, _home, repo = self._setup_engine(Path(tmp))
            plan = PlanSpec(
                run_name="model-override-resume",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        effort="medium",
                        allow_fallback=False,
                        prompt="Original requirement for override",
                    )
                ],
            )
            calls: list[tuple[object, str | None]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((ctx, resume_session_id))
                return _proc_result(response_text="ok", session_id=f"sess-{len(calls)}")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-override")
                engine.resume_task(
                    "run-override",
                    "t1",
                    "Use neon model instead",
                    model="gemini-4-neon",
                )
                # Explicit effort override on same worker & model also clears resume_session_id
                engine.resume_task(
                    "run-override",
                    "t1",
                    "Lower effort on neon",
                    effort="low",
                )

            self.assertEqual(len(calls), 3)
            resume_ctx, resume_sid = calls[1]
            self.assertIsNone(resume_sid)
            self.assertEqual(resume_ctx.model, "gemini-4-neon")
            self.assertIn("Original requirement for override", resume_ctx.prompt)
            eff_ctx, eff_sid = calls[2]
            self.assertIsNone(eff_sid)
            self.assertEqual(eff_ctx.model, "gemini-4-neon")
            self.assertEqual(eff_ctx.effort, "low")
            self.assertIn("Original requirement for override", eff_ctx.prompt)

    def test_cast_resume_resets_session_on_model_or_effort_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "sample-app"
            _init_git_repo(repo)
            save_config(_make_config(), home_override=home)

            calls: list[tuple[object, str | None]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((ctx, resume_session_id))
                return _proc_result(response_text="cast reply", session_id=f"cast-sess-{len(calls)}")

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["antigravity", "cursor"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_fake_exec),
            ):
                r1 = run_cast(
                    "plan",
                    str(repo),
                    "Initial idea",
                    to_worker="antigravity",
                    model="gemini-4-carbon",
                    effort="xhigh",
                    home_override=home,
                    origin="antigravity",
                )
                # Clamped from xhigh -> high on gemini-4-carbon
                self.assertEqual(r1["effort"], "high")
                self.assertEqual(calls[0][0].effort, "high")

                # Plain resume: keeps session_id and inherits effort
                run_cast(
                    "plan",
                    str(repo),
                    "Follow up same config",
                    resume_ref=r1["run_id"],
                    force=True,
                    home_override=home,
                    origin="antigravity",
                )
                self.assertEqual(calls[1][1], "cast-sess-1")
                self.assertEqual(calls[1][0].effort, "high")

                # Model change on same worker: must clear resume_session_id
                run_cast(
                    "plan",
                    str(repo),
                    "Switch model",
                    resume_ref=r1["run_id"],
                    model="gemini-4-neon",
                    force=True,
                    home_override=home,
                    origin="antigravity",
                )
                self.assertIsNone(calls[2][1])

                # Effort change on same worker: must clear resume_session_id
                run_cast(
                    "plan",
                    str(repo),
                    "Lower effort",
                    resume_ref=r1["run_id"],
                    effort="low",
                    force=True,
                    home_override=home,
                    origin="antigravity",
                )
                self.assertIsNone(calls[3][1])
                self.assertEqual(calls[3][0].effort, "low")

    def test_circuit_breaker_blocked_report_fails_skips_verify_and_blocks_downstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, _home, repo = self._setup_engine(Path(tmp))
            verify_marker = repo / "verify_ran.txt"
            plan = PlanSpec(
                run_name="circuit-breaker-dag",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        allow_fallback=False,
                        verify_cmd=f'python3 -c "open({str(verify_marker)!r}, \'w\').write(\'ran\')"',
                        prompt="Do task 1",
                    ),
                    TaskSpec(
                        id="t2",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        allow_fallback=False,
                        depends_on=["t1"],
                        prompt="Do task 2",
                    ),
                ],
            )
            executed_tasks: list[str] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                executed_tasks.append(ctx.task_id)
                body = (
                    "Hit repeated blocker.\n\n"
                    "```castrun-report\n"
                    '{"status": "blocked", "files_changed": [], "commands_run": ["pytest"], "notes": "missing database fixture"}\n'
                    "```"
                )
                return _proc_result(response_text=body, session_id="s-blk", exit_code=0, is_error=False)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-cb")

            self.assertEqual(executed_tasks, ["t1"])
            self.assertFalse(verify_marker.exists())
            t1_res = manifest.results["t1"]
            self.assertEqual(t1_res.status, "failed")
            self.assertIsNone(t1_res.verify_exit_code)
            self.assertIn("Worker circuit-breaker blocked", t1_res.error or "")
            self.assertIn("missing database fixture", t1_res.error or "")
            self.assertEqual(t1_res.step_report["status"], "blocked")
            self.assertEqual(manifest.results["t2"].status, "skipped")

    def test_resume_circuit_breaker_blocked_report_fails_and_skips_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, _home, repo = self._setup_engine(Path(tmp))
            verify_marker = repo / "resume_verify_ran.txt"
            plan = PlanSpec(
                run_name="resume-circuit-breaker",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        allow_fallback=False,
                        verify_cmd=f'python3 -c "open({str(verify_marker)!r}, \'w\').write(\'ran\')"',
                        prompt="Do task 1",
                    )
                ],
            )
            call_count = 0

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                nonlocal call_count
                call_count += 1
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                if call_count == 1:
                    return _proc_result(
                        response_text="failed first",
                        session_id="s-1",
                        is_error=True,
                        error_message="err1",
                    )
                body = (
                    "Still blocked.\n\n"
                    "```castrun-report\n"
                    '{"status": "blocked", "notes": "upstream API unreachable"}\n'
                    "```"
                )
                return _proc_result(response_text=body, session_id="s-1", exit_code=0, is_error=False)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-resume-cb")
                resumed = engine.resume_task("run-resume-cb", "t1", "Retry once")

            self.assertFalse(verify_marker.exists())
            self.assertEqual(resumed.status, "failed")
            self.assertIsNone(resumed.verify_exit_code)
            self.assertIn("Worker circuit-breaker blocked", resumed.error or "")
            self.assertIn("upstream API unreachable", resumed.error or "")

    def test_report_diff_crosscheck_and_inspect_bilingual_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, home, repo = self._setup_engine(Path(tmp))
            plan = PlanSpec(
                run_name="diff-crosscheck",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        allow_fallback=False,
                        prompt="Update app.py",
                    )
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                (repo / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
                body = (
                    "Updated app.py.\n\n"
                    "```castrun-report\n"
                    '{"status": "done", "files_changed": ["app.py", "phantom.py"], "notes": "all set"}\n'
                    "```"
                )
                return _proc_result(response_text=body, session_id="s-diff")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-diff-check")

            res = manifest.results["t1"]
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.step_report["status"], "done")
            self.assertEqual(res.report_diff_check["claimed_not_changed"], ["phantom.py"])
            self.assertEqual(res.report_diff_check["changed_not_claimed"], [])

            args = SimpleNamespace(
                run_id="run-diff-check",
                task=None,
                json=False,
                origin="antigravity",
            )
            for lang in ("zh-CN", "en"):
                buf = io.StringIO()
                with (
                    patch.dict("os.environ", {"CASTRUN_HOME": str(home)}),
                    use_lang(lang),
                    redirect_stdout(buf),
                ):
                    rc = _cmd_inspect(args)
                self.assertEqual(rc, 0)
                out = buf.getvalue()
                self.assertIn("done", out)
                self.assertIn("all set", out)
                self.assertIn("phantom.py", out)

    def test_resume_fresh_same_config_resets_session_and_includes_diff_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine, _home, repo = self._setup_engine(Path(tmp))
            plan = PlanSpec(
                run_name="fresh-resume-same-cfg",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="antigravity",
                        model="gemini-4-carbon",
                        effort="medium",
                        allow_fallback=False,
                        prompt="FRESH_ORIGINAL_REQUIREMENT_101",
                    )
                ],
            )
            calls: list[tuple[object, str | None]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((ctx, resume_session_id))
                if len(calls) == 1:
                    (repo / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
                    return _proc_result(
                        response_text="first attempt",
                        session_id="sess-polluted-1",
                    )
                return _proc_result(response_text="clean rework", session_id="sess-clean-2")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-fresh-1")
                initial_diff_path = engine.store.task_dir("run-fresh-1", "t1") / "diff.patch"
                resumed = engine.resume_task(
                    "run-fresh-1",
                    "t1",
                    "Re-verify logic from scratch",
                    fresh=True,
                )

            self.assertEqual(len(calls), 2)
            self.assertTrue(initial_diff_path.is_file())
            resume_ctx, resume_sid = calls[1]
            self.assertIsNone(resume_sid)
            self.assertEqual(resume_ctx.model, "gemini-4-carbon")
            self.assertEqual(resume_ctx.effort, "medium")
            self.assertTrue(resume_ctx.prompt.startswith("[Fresh Session Follow-up for Task t1]"))
            self.assertIn("FRESH_ORIGINAL_REQUIREMENT_101", resume_ctx.prompt)
            self.assertIn("Re-verify logic from scratch", resume_ctx.prompt)
            self.assertIn(str(initial_diff_path), resume_ctx.prompt)
            self.assertIn("app.py", resume_ctx.prompt)
            self.assertEqual(resumed.session_id, "sess-clean-2")

    def test_cli_resume_fresh_flag_forwarded_to_engine(self) -> None:
        fake_res = TaskResult(
            task_id="t1",
            status="completed",
            worker="antigravity",
            model="gemini-4-carbon",
            session_id="sess-cli-fresh",
        )
        with (
            patch.dict(
                os.environ,
                {"CASTRUN_SUBAGENT": "0", "CASTRUN_WORKER": "0"},
                clear=False,
            ),
            patch.object(DispatcherEngine, "resume_task", return_value=fake_res) as mock_resume,
        ):
            buf_fresh = io.StringIO()
            with redirect_stdout(buf_fresh):
                rc_fresh = cli_main(
                    [
                        "resume",
                        "run-cli-1",
                        "t1",
                        "--prompt",
                        "retry cleanly",
                        "--fresh",
                        "--origin",
                        "antigravity",
                    ]
                )
            self.assertEqual(rc_fresh, 0)
            self.assertTrue(mock_resume.call_args.kwargs["fresh"])

            buf_plain = io.StringIO()
            with redirect_stdout(buf_plain):
                rc_plain = cli_main(
                    [
                        "resume",
                        "run-cli-1",
                        "t1",
                        "--prompt",
                        "continue normally",
                        "--origin",
                        "antigravity",
                    ]
                )
            self.assertEqual(rc_plain, 0)
            self.assertFalse(mock_resume.call_args.kwargs["fresh"])


if __name__ == "__main__":
    unittest.main()
