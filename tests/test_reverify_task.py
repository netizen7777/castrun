"""Tests for verify_error_kind classification and zero-cost DispatcherEngine.reverify_task()."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine, _classify_verify_error
from castrun.models import PlanSpec, TaskResult, TaskSpec
from castrun.runners.base import ProcessResult


def _proc_result(
    *,
    is_error: bool = False,
    exit_code: int = 0,
    error_message: str | None = None,
    response_text: str = "done",
    task_id: str = "t1",
    usage: dict | None = None,
) -> ProcessResult:
    return ProcessResult(
        exit_code=exit_code,
        duration_seconds=0.05,
        session_id=None if is_error else f"sess-{task_id}",
        response_text=response_text,
        filtered_stderr="",
        rate_limited=False,
        is_error=is_error,
        error_message=error_message,
        usage=usage or {"input_tokens": 120, "output_tokens": 45},
    )


def _setup_engine(root: Path, *, trust_repo_hooks: bool = False) -> tuple[DispatcherEngine, Path]:
    home = root / ".castrun"
    repo = root / "sample-app"
    repo.mkdir(parents=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
    return DispatcherEngine(home_override=home, trust_repo_hooks=trust_repo_hooks), repo


class TestClassifyVerifyError(unittest.TestCase):
    def test_zero_and_none_return_none(self) -> None:
        self.assertIsNone(_classify_verify_error(None, ""))
        self.assertIsNone(_classify_verify_error(0, "all tests passed"))
        self.assertIsNone(_classify_verify_error(0, "command not found"))

    def test_exit_codes_127_9009_and_126(self) -> None:
        self.assertEqual(_classify_verify_error(127, ""), "command_not_found")
        self.assertEqual(_classify_verify_error(9009, ""), "command_not_found")
        self.assertEqual(_classify_verify_error(126, ""), "permission_denied")

    def test_stderr_patterns_with_generic_exit_code(self) -> None:
        self.assertEqual(
            _classify_verify_error(1, "/bin/sh: pytest: command not found"),
            "command_not_found",
        )
        self.assertEqual(
            _classify_verify_error(
                1,
                "'pytest' is not recognized as an internal or external command,\noperable program or batch file.",
            ),
            "command_not_found",
        )
        self.assertEqual(
            _classify_verify_error(1, "/bin/sh: 1: .venv/bin/pytest: No such file or directory"),
            "command_not_found",
        )
        self.assertEqual(
            _classify_verify_error(1, "zsh:1: no such file or directory: .venv/bin/pytest"),
            "command_not_found",
        )
        self.assertEqual(
            _classify_verify_error(1, "/bin/sh: ./scripts/check.sh: Permission denied"),
            "permission_denied",
        )

    def test_regular_test_failures_classified_as_test_failed(self) -> None:
        self.assertEqual(
            _classify_verify_error(1, "AssertionError: expected 1 == 2"),
            "test_failed",
        )
        self.assertEqual(
            _classify_verify_error(
                1,
                "FileNotFoundError: [Errno 2] No such file or directory: 'fixture.json'",
            ),
            "test_failed",
        )
        self.assertEqual(_classify_verify_error(2, "ERROR: usage: pytest [options]"), "test_failed")


class TestTaskResultVerifyErrorKindCompat(unittest.TestCase):
    def test_from_dict_backwards_compatible_when_missing(self) -> None:
        legacy = {
            "task_id": "t1",
            "status": "verify_failed",
            "worker": "cursor",
            "model": "auto",
            "verify_exit_code": 127,
            "verify_output": "sh: missing: command not found",
        }
        res = TaskResult.from_dict(legacy)
        self.assertIsNone(res.verify_error_kind)
        self.assertEqual(res.verify_exit_code, 127)

    def test_roundtrip_with_verify_error_kind(self) -> None:
        res = TaskResult(
            task_id="t1",
            status="verify_failed",
            worker="cursor",
            model="auto",
            verify_exit_code=127,
            verify_output="sh: missing: command not found",
            verify_error_kind="command_not_found",
        )
        restored = TaskResult.from_dict(res.to_dict())
        self.assertEqual(restored.verify_error_kind, "command_not_found")


class TestReverifyTask(unittest.TestCase):
    def test_reverify_flips_verify_failed_to_completed_updates_plan_and_preserves_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = _setup_engine(root)
            missing_cmd = "castrun_nonexistent_verify_binary_xyz_12345"
            plan = PlanSpec(
                run_name="reverify-pass",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        verify_cmd=missing_cmd,
                        verify_strict=True,
                        prompt="implement feature",
                    )
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
                return _proc_result(
                    is_error=False,
                    exit_code=0,
                    response_text="implemented feature",
                    task_id="t1",
                    usage={"input_tokens": 500, "output_tokens": 200},
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-reverify")

            first = manifest.results["t1"]
            self.assertEqual(first.status, "verify_failed")
            self.assertEqual(first.verify_error_kind, "command_not_found")
            self.assertEqual(manifest.status, "completed_with_errors")

            # Seed audit fields to ensure reverify_task preserves every single one
            first.out_of_bounds_files = {"sample-app": ["extra.txt"]}
            first.read_repo_violations = {"readonly-lib": ["README.md"]}
            first.checkpoints = {"sample-app": str(root / "ckpt.json")}
            engine.store.save_task_summary("run-reverify", first)
            engine.store.save_manifest(manifest)

            fixed_cmd = f'"{sys.executable}" -c "print(\'verify-ok\')"'
            with (
                patch("castrun.engine.execute_process", side_effect=AssertionError("worker must not run")),
                patch("castrun.engine.get_runner", side_effect=AssertionError("runner must not load")),
            ):
                updated = engine.reverify_task(
                    "run-reverify",
                    "t1",
                    cmd=fixed_cmd,
                    update_plan=True,
                )

            self.assertEqual(updated.status, "completed")
            self.assertEqual(updated.verify_exit_code, 0)
            self.assertIn("verify-ok", updated.verify_output)
            self.assertIsNone(updated.verify_error_kind)

            # Audit & usage fields preserved verbatim
            self.assertEqual(updated.changed_files, first.changed_files)
            self.assertEqual(updated.out_of_bounds_files, {"sample-app": ["extra.txt"]})
            self.assertEqual(updated.read_repo_violations, {"readonly-lib": ["README.md"]})
            self.assertEqual(updated.usage, {"input_tokens": 500, "output_tokens": 200})
            self.assertEqual(updated.attempts, first.attempts)
            self.assertEqual(updated.worktrees, first.worktrees)
            self.assertEqual(updated.checkpoints, {"sample-app": str(root / "ckpt.json")})
            self.assertEqual(updated.session_id, "sess-t1")
            self.assertEqual(updated.response_summary, "implemented feature")

            # Persisted files updated: plan.json, summary.json, status.json, manifest.json
            plan_data = json.loads(
                (engine.store.run_dir("run-reverify") / "plan.json").read_text(encoding="utf-8")
            )
            self.assertEqual(plan_data["tasks"][0]["verify_cmd"], fixed_cmd)

            summary_data = json.loads(
                (engine.store.task_dir("run-reverify", "t1") / "summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(summary_data["status"], "completed")
            self.assertIsNone(summary_data["verify_error_kind"])

            status_data = engine.store.load_task_status("run-reverify", "t1")
            self.assertIsNotNone(status_data)
            self.assertEqual(status_data["status"], "completed")

            reloaded = engine.store.load_manifest("run-reverify")
            self.assertEqual(reloaded.status, "completed")
            self.assertEqual(reloaded.results["t1"].status, "completed")
            self.assertEqual(reloaded.plan.tasks[0].verify_cmd, fixed_cmd)

    def test_reverify_never_washes_worker_failure_to_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = _setup_engine(root)
            plan = PlanSpec(
                run_name="worker-fail",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        verify_cmd=f'"{sys.executable}" -c "print(\'ok\')"',
                        verify_strict=True,
                        prompt="fail worker",
                    )
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("SyntaxError: invalid syntax\n", encoding="utf-8")
                return _proc_result(
                    is_error=True,
                    exit_code=1,
                    error_message="SyntaxError: invalid syntax",
                    response_text="",
                    task_id="t1",
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-worker-fail")

            self.assertEqual(manifest.results["t1"].status, "failed")
            self.assertEqual(manifest.results["t1"].exit_code, 1)

            updated = engine.reverify_task(
                "run-worker-fail",
                "t1",
                cmd=f'"{sys.executable}" -c "print(\'green\')"',
            )
            self.assertEqual(updated.verify_exit_code, 0)
            self.assertIsNone(updated.verify_error_kind)
            self.assertEqual(updated.status, "failed")

            reloaded = engine.store.load_manifest("run-worker-fail")
            self.assertEqual(reloaded.status, "completed_with_errors")
            self.assertEqual(reloaded.results["t1"].status, "failed")

    def test_reverify_then_resume_run_skips_reverified_and_runs_downstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = _setup_engine(root)
            plan = PlanSpec(
                run_name="dag-reverify",
                tasks=[
                    TaskSpec(
                        id="a",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        verify_cmd="castrun_missing_verify_cmd_98765",
                        verify_strict=True,
                        prompt="task a",
                    ),
                    TaskSpec(
                        id="b",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["a"],
                        prompt="task b",
                    ),
                ],
            )

            async def _first_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return _proc_result(is_error=False, response_text=f"done-{ctx.task_id}", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_first_exec),
            ):
                first = engine.run_plan(plan, run_id="run-dag-reverify")

            self.assertEqual(first.results["a"].status, "verify_failed")
            self.assertEqual(first.results["a"].verify_error_kind, "command_not_found")
            self.assertEqual(first.results["b"].status, "skipped")

            fixed_cmd = f'"{sys.executable}" -c "print(\'a-verified\')"'
            rev = engine.reverify_task("run-dag-reverify", "a", cmd=fixed_cmd, update_plan=True)
            self.assertEqual(rev.status, "completed")
            # Run still incomplete because b is skipped
            self.assertEqual(engine.store.load_manifest("run-dag-reverify").status, "completed_with_errors")

            resume_calls: list[str] = []

            async def _second_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                resume_calls.append(ctx.task_id)
                return _proc_result(is_error=False, response_text=f"resumed-{ctx.task_id}", task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_second_exec),
            ):
                resumed = engine.resume_run("run-dag-reverify")

            self.assertEqual(resume_calls, ["b"])
            self.assertEqual(resumed.results["a"].status, "completed")
            self.assertEqual(resumed.results["a"].response_summary, "done-a")
            self.assertEqual(resumed.results["b"].status, "completed")
            self.assertEqual(resumed.results["b"].response_summary, "resumed-b")
            self.assertEqual(resumed.status, "completed")

    def test_reverify_reloads_edited_plan_json_and_uses_existing_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = _setup_engine(root)
            wt_dir = root / "wt-sample-app"
            wt_dir.mkdir(parents=True)
            (wt_dir / "marker.txt").write_text("from-worktree\n", encoding="utf-8")

            plan = PlanSpec(
                run_name="plan-reload",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        verify_cmd="castrun_missing_verify_cmd_11111",
                        verify_strict=True,
                        prompt="work",
                    )
                ],
            )
            _, routes = engine.resolve_plan(plan)
            manifest = engine.store.init_run("run-reload", plan, routes, status="completed_with_errors")
            res = TaskResult(
                task_id="t1",
                status="verify_failed",
                worker="cursor",
                model="auto",
                exit_code=0,
                worktrees={"sample-app": str(wt_dir)},
                verify_exit_code=127,
                verify_error_kind="command_not_found",
            )
            manifest.results["t1"] = res
            engine.store.save_task_summary("run-reload", res)
            engine.store.save_manifest(manifest)

            # User manually edits <run_dir>/plan.json
            plan_path = engine.store.run_dir("run-reload") / "plan.json"
            edited = json.loads(plan_path.read_text(encoding="utf-8"))
            edited["tasks"][0]["verify_cmd"] = (
                f'"{sys.executable}" -c "from pathlib import Path; print(Path(\'marker.txt\').read_text().strip())"'
            )
            plan_path.write_text(json.dumps(edited), encoding="utf-8")

            updated = engine.reverify_task("run-reload", "t1")
            self.assertEqual(updated.status, "completed")
            self.assertEqual(updated.verify_exit_code, 0)
            self.assertEqual(updated.verify_output, "from-worktree")
            self.assertIsNone(updated.verify_error_kind)

    def test_reverify_error_cases_and_repo_hook_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine_untrusted, repo = _setup_engine(root, trust_repo_hooks=False)
            (repo / ".castrun.json").write_text(
                json.dumps({"verify_cmd": f'"{sys.executable}" -c "print(\'from-hook\')"', "verify_strict": True}),
                encoding="utf-8",
            )

            plan = PlanSpec(
                run_name="edge-cases",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        verify_strict=True,
                        prompt="work",
                    )
                ],
            )
            _, routes = engine_untrusted.resolve_plan(plan)
            manifest = engine_untrusted.store.init_run("run-edges", plan, routes, status="completed_with_errors")
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="verify_failed",
                worker="cursor",
                model="auto",
                exit_code=0,
            )
            engine_untrusted.store.save_manifest(manifest)

            with self.assertRaises(KeyError):
                engine_untrusted.reverify_task("run-edges", "nonexistent")

            # Untrusted repo hook ignored -> no verify command -> ValueError
            with self.assertRaises(ValueError):
                engine_untrusted.reverify_task("run-edges", "t1")

            # Trusted repo hook -> picks up .castrun.json verify_cmd
            engine_trusted = DispatcherEngine(home_override=root / ".castrun", trust_repo_hooks=True)
            updated = engine_trusted.reverify_task("run-edges", "t1")
            self.assertEqual(updated.status, "completed")
            self.assertEqual(updated.verify_output, "from-hook")

            # Failing reverify on a completed strict task flips to verify_failed with test_failed kind
            failing_cmd = f'"{sys.executable}" -c "import sys; print(\'AssertionError: boom\'); sys.exit(1)"'
            failed_again = engine_trusted.reverify_task("run-edges", "t1", cmd=failing_cmd)
            self.assertEqual(failed_again.status, "verify_failed")
            self.assertEqual(failed_again.verify_exit_code, 1)
            self.assertEqual(failed_again.verify_error_kind, "test_failed")

    def test_resume_task_records_verify_error_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, repo = _setup_engine(root)
            plan = PlanSpec(
                run_name="resume-task-kind",
                tasks=[
                    TaskSpec(
                        id="t1",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        verify_cmd=f'"{sys.executable}" -c "import sys; sys.exit(1)"',
                        verify_strict=True,
                        prompt="work",
                    )
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return _proc_result(is_error=False, exit_code=0, response_text="done", task_id="t1")

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                engine.run_plan(plan, run_id="run-resume-kind")
                resumed = engine.resume_task("run-resume-kind", "t1", "retry")

            self.assertEqual(resumed.status, "verify_failed")
            self.assertEqual(resumed.verify_error_kind, "test_failed")


class TestCliVerifyAndInspectDiag(unittest.TestCase):
    def _run_cli(self, argv: list[str], *, env: dict[str, str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=False),
            redirect_stdout(out_buf),
            redirect_stderr(err_buf),
        ):
            rc = cli_main(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_cli_verify_success_json_resume_hint_and_error_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "sample-app"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            origin = "cursor"
            engine = DispatcherEngine(home_override=home, origin=origin)
            plan = PlanSpec(
                run_name="cli-verify",
                tasks=[
                    TaskSpec(
                        id="a",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        verify_cmd="castrun_missing_cli_verify_cmd_42",
                        verify_strict=True,
                        prompt="task a",
                    ),
                    TaskSpec(
                        id="b",
                        workspace=str(repo),
                        worker="cursor",
                        allow_fallback=False,
                        depends_on=["a"],
                        prompt="task b",
                    ),
                ],
            )
            _, routes = engine.resolve_plan(plan)
            manifest = engine.store.init_run("run-cli-v", plan, routes, status="completed_with_errors", origin=origin)
            manifest.results["a"] = TaskResult(
                task_id="a",
                status="verify_failed",
                worker="cursor",
                model="auto",
                exit_code=0,
                verify_exit_code=127,
                verify_output="sh: castrun_missing_cli_verify_cmd_42: command not found",
                verify_error_kind="command_not_found",
            )
            manifest.results["b"] = TaskResult(
                task_id="b",
                status="skipped",
                worker="cursor",
                model="auto",
            )
            engine.store.save_manifest(manifest)

            env = {"CASTRUN_HOME": str(home), "CASTRUN_SUBAGENT": "0", "CASTRUN_WORKER": "0"}
            fixed_cmd = f'"{sys.executable}" -c "print(\'cli-ok\')"'

            # Missing task_id -> exit 2
            rc_missing_task, _, err_missing_task = self._run_cli(
                ["verify", "run-cli-v", "nope", "--origin", origin], env=env
            )
            self.assertEqual(rc_missing_task, 2)
            self.assertIn("nope", err_missing_task)

            # Missing run_id -> exit 2
            rc_missing_run, _, err_missing_run = self._run_cli(
                ["verify", "missing-run", "a", "--origin", origin], env=env
            )
            self.assertEqual(rc_missing_run, 2)
            self.assertTrue(err_missing_run.strip())

            # Task with no verify_cmd -> exit 2
            rc_no_cmd, _, err_no_cmd = self._run_cli(
                ["verify", "run-cli-v", "b", "--origin", origin], env=env
            )
            self.assertEqual(rc_no_cmd, 2)
            self.assertTrue(err_no_cmd.strip())

            # Failing verify command -> exit 1
            fail_cmd = f'"{sys.executable}" -c "import sys; print(\'boom\'); sys.exit(1)"'
            rc_fail, out_fail, err_fail = self._run_cli(
                ["--lang", "en", "verify", "run-cli-v", "a", "--cmd", fail_cmd, "--origin", origin],
                env=env,
            )
            self.assertEqual(rc_fail, 1, msg=err_fail)
            self.assertIn("verify_failed", out_fail)
            self.assertIn("test_failed", out_fail)

            # Passing verify command with --update-plan -> exit 0 + resume-run hint (zh-CN)
            rc_ok, out_ok, err_ok = self._run_cli(
                [
                    "--lang",
                    "zh-CN",
                    "verify",
                    "run-cli-v",
                    "a",
                    "--cmd",
                    fixed_cmd,
                    "--update-plan",
                    "--origin",
                    origin,
                ],
                env=env,
            )
            self.assertEqual(rc_ok, 0, msg=err_ok)
            self.assertIn("completed", out_ok)
            self.assertIn(f"castrun resume-run run-cli-v --origin {origin}", out_ok)

            # Passing verify command with --json -> exit 0 + JSON TaskResult
            rc_json, out_json, err_json = self._run_cli(
                ["verify", "run-cli-v", "a", "--json", "--origin", origin],
                env=env,
            )
            self.assertEqual(rc_json, 0, msg=err_json)
            payload = json.loads(out_json)
            self.assertEqual(payload["status"], "completed")
            self.assertEqual(payload["verify_exit_code"], 0)
            self.assertIsNone(payload["verify_error_kind"])

    def test_cli_inspect_env_missing_diag_and_no_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "sample-app"
            repo.mkdir(parents=True)
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            origin = "antigravity"
            engine = DispatcherEngine(home_override=home, origin=origin)
            plan = PlanSpec(
                run_name="inspect-diag",
                tasks=[
                    TaskSpec(id="t127", workspace=str(repo), worker="cursor", prompt="p1"),
                    TaskSpec(id="tlegacy", workspace=str(repo), worker="cursor", prompt="p2"),
                    TaskSpec(id="tfail", workspace=str(repo), worker="cursor", prompt="p3"),
                ],
            )
            _, routes = engine.resolve_plan(plan)
            manifest = engine.store.init_run("run-diag", plan, routes, status="completed_with_errors", origin=origin)
            manifest.results["t127"] = TaskResult(
                task_id="t127",
                status="verify_failed",
                worker="cursor",
                model="auto",
                exit_code=0,
                verify_exit_code=127,
                verify_output="sh: pytest: command not found",
                verify_error_kind="command_not_found",
            )
            manifest.results["tlegacy"] = TaskResult(
                task_id="tlegacy",
                status="verify_failed",
                worker="cursor",
                model="auto",
                exit_code=0,
                verify_exit_code=126,
                verify_output="sh: ./run.sh: Permission denied",
                verify_error_kind=None,
            )
            manifest.results["tfail"] = TaskResult(
                task_id="tfail",
                status="verify_failed",
                worker="cursor",
                model="auto",
                exit_code=0,
                verify_exit_code=1,
                verify_output="AssertionError: 1 != 2",
                verify_error_kind="test_failed",
            )
            engine.store.save_manifest(manifest)

            env = {"CASTRUN_HOME": str(home), "CASTRUN_SUBAGENT": "0", "CASTRUN_WORKER": "0"}

            # command_not_found (zh-CN)
            rc1, out1, err1 = self._run_cli(
                ["--lang", "zh-CN", "inspect", "run-diag", "--task", "t127", "--origin", origin],
                env=env,
            )
            self.assertEqual(rc1, 0, msg=err1)
            self.assertIn("非代码测试失败", out1)
            self.assertIn(f"castrun verify run-diag t127 --cmd", out1)
            self.assertIn(f"--update-plan --origin {origin}", out1)

            # legacy exit=126 with verify_error_kind=None (en)
            rc2, out2, err2 = self._run_cli(
                ["--lang", "en", "inspect", "run-diag", "--task", "tlegacy", "--origin", origin],
                env=env,
            )
            self.assertEqual(rc2, 0, msg=err2)
            self.assertIn("NOT a code/test failure", out2)
            self.assertIn("permission denied", out2)
            self.assertIn(f"castrun verify run-diag tlegacy --cmd", out2)
            self.assertIn(f"--update-plan --origin {origin}", out2)

            # regular test failure (exit=1) must NOT trigger env-missing diagnostic
            rc3, out3, err3 = self._run_cli(
                ["--lang", "zh-CN", "inspect", "run-diag", "--task", "tfail", "--origin", origin],
                env=env,
            )
            self.assertEqual(rc3, 0, msg=err3)
            self.assertNotIn("非代码测试失败", out3)
            self.assertNotIn("castrun verify run-diag tfail", out3)


if __name__ == "__main__":
    unittest.main()
