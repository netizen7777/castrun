"""Tests for zombie task elapsed-time freezing and engine workspace lock integration."""

from __future__ import annotations

import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from castrun.cli import _collect_live_tasks, _install_detached_sigterm_handler, main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.models import PlanSpec, RouteDecision, TaskResult, TaskSpec
from castrun.run_guard import WorkspaceConflictError, WorkspaceRunLock, lock_file_path
from castrun.runners.base import ProcessResult
from castrun.store import RunStore
from castrun.timeline import _compute_live_elapsed, get_run_live_detail, list_runs


def _proc_result(
    *,
    is_error: bool = False,
    error_message: str | None = None,
    response_text: str = "ok",
    task_id: str = "t1",
) -> ProcessResult:
    return ProcessResult(
        exit_code=1 if is_error else 0,
        duration_seconds=0.05,
        session_id=None if is_error else f"sess-{task_id}",
        response_text=response_text,
        filtered_stderr="",
        rate_limited=False,
        is_error=is_error,
        error_message=error_message,
        stalled=False,
        usage={},
    )


def _setup_engine(tmp_path: Path) -> tuple[DispatcherEngine, Path, Path]:
    home = tmp_path / ".castrun"
    repo = tmp_path / "sample-repo"
    repo.mkdir(parents=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
    return DispatcherEngine(home_override=home), home, repo


class TestComputeLiveElapsed:
    def test_returns_none_for_missing_or_invalid_started_at(self, tmp_path: Path) -> None:
        assert _compute_live_elapsed(None, {}, tmp_path, now=2000.0, runner_dead=False) is None
        assert _compute_live_elapsed(0, {}, tmp_path, now=2000.0, runner_dead=True) is None
        assert _compute_live_elapsed(False, {}, tmp_path, now=2000.0, runner_dead=True) is None
        assert _compute_live_elapsed("invalid", {}, tmp_path, now=2000.0, runner_dead=True) is None

    def test_live_runner_keeps_advancing_elapsed(self, tmp_path: Path) -> None:
        live = {"started_at": 1000.0, "updated_at": 1005.0}
        t1 = _compute_live_elapsed(1000.0, live, tmp_path, now=1010.24, runner_dead=False)
        t2 = _compute_live_elapsed(1000.0, live, tmp_path, now=1100.24, runner_dead=False)
        assert t1 == 10.2
        assert t2 == 100.2

    def test_dead_runner_freezes_at_max_activity_timestamp_capped_at_now(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "task-a"
        task_dir.mkdir(parents=True)

        status_path = task_dir / "status.json"
        status_path.write_text("{}", encoding="utf-8")
        os.utime(status_path, (1012.0, 1012.0))

        ev_path = task_dir / "events.jsonl"
        ev_path.write_text("{}\n", encoding="utf-8")
        os.utime(ev_path, (1035.5, 1035.5))

        stderr_path = task_dir / "stderr.log"
        stderr_path.write_text("warn\n", encoding="utf-8")
        os.utime(stderr_path, (1020.0, 1020.0))

        # Unrelated artifact should not affect the frozen timestamp
        prompt_path = task_dir / "prompt.md"
        prompt_path.write_text("prompt\n", encoding="utf-8")
        os.utime(prompt_path, (1999.0, 1999.0))

        live = {"started_at": 1000.0, "updated_at": 1015.0}
        frozen_early = _compute_live_elapsed(1000.0, live, task_dir, now=1500.0, runner_dead=True)
        frozen_later = _compute_live_elapsed(1000.0, live, task_dir, now=9500.0, runner_dead=True)
        assert frozen_early == 35.5
        assert frozen_later == 35.5

        # Cap at `now` if clock skew / mtime is ahead of `now`
        capped = _compute_live_elapsed(1000.0, live, task_dir, now=1025.0, runner_dead=True)
        assert capped == 25.0

    def test_dead_runner_without_logs_falls_back_to_updated_at_or_started_at(self, tmp_path: Path) -> None:
        missing_dir = tmp_path / "nonexistent"
        assert (
            _compute_live_elapsed(1000.0, {"updated_at": 1018.4}, missing_dir, now=2000.0, runner_dead=True)
            == 18.4
        )
        assert _compute_live_elapsed(1000.0, {}, missing_dir, now=2000.0, runner_dead=True) == 0.0


class TestTimelineZombieFreezing:
    def test_dead_pid_freezes_elapsed_in_list_runs_and_detail(self, tmp_path: Path) -> None:
        home = tmp_path / ".castrun"
        repo = tmp_path / "demo-repo"
        repo.mkdir(parents=True)
        store = RunStore(home_override=home)

        plan = PlanSpec(
            run_name="zombie-run",
            tasks=[
                TaskSpec(id="t-done", prompt="done", workspace=str(repo)),
                TaskSpec(id="t-stuck", prompt="stuck", workspace=str(repo)),
            ],
        )
        routes = [
            RouteDecision(
                task_id=tid,
                track="default",
                worker="cursor",
                model="model-fast",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(repo),
                primary_repo=str(repo),
            )
            for tid in ("t-done", "t-stuck")
        ]
        manifest = store.init_run("run-zombie-freeze", plan, routes, status="running")
        manifest.results["t-done"] = TaskResult(
            task_id="t-done",
            status="completed",
            worker="cursor",
            model="model-fast",
            duration_seconds=4.5,
        )
        store.save_manifest(manifest)
        store.save_runner_pid("run-zombie-freeze", 999999)

        store.save_task_status(
            "run-zombie-freeze",
            "t-stuck",
            {
                "task_id": "t-stuck",
                "status": "running",
                "worker": "cursor",
                "model": "model-fast",
                "started_at": 1000.0,
                "updated_at": 1014.0,
            },
        )
        tdir = store.task_dir("run-zombie-freeze", "t-stuck")
        os.utime(tdir / "status.json", (1014.0, 1014.0))
        ev_file = tdir / "events.jsonl"
        ev_file.write_text(json.dumps({"event": "init", "init": {"model": "m"}}) + "\n", encoding="utf-8")
        os.utime(ev_file, (1042.5, 1042.5))

        with (
            patch("castrun.timeline.platform_utils.pid_alive", return_value=False),
            patch("castrun.timeline.time.time", return_value=2000.0),
        ):
            runs_1 = list_runs(limit=10, home_override=home)
            detail_1 = get_run_live_detail("run-zombie-freeze", home_override=home)

        with (
            patch("castrun.timeline.platform_utils.pid_alive", return_value=False),
            patch("castrun.timeline.time.time", return_value=5000.0),
        ):
            runs_2 = list_runs(limit=10, home_override=home)
            detail_2 = get_run_live_detail("run-zombie-freeze", home_override=home)

        active_1 = {t["task_id"]: t for t in runs_1[0]["active_tasks"]}
        active_2 = {t["task_id"]: t for t in runs_2[0]["active_tasks"]}
        assert active_1["t-stuck"]["elapsed_seconds"] == 42.5
        assert active_2["t-stuck"]["elapsed_seconds"] == 42.5
        assert active_1["t-stuck"]["elapsed_frozen"] is True
        assert active_1["t-done"]["elapsed_seconds"] == 4.5
        assert active_1["t-done"]["elapsed_frozen"] is False

        det_1 = {t["task_id"]: t for t in detail_1["tasks"]}
        det_2 = {t["task_id"]: t for t in detail_2["tasks"]}
        assert det_1["t-stuck"]["elapsed_seconds"] == 42.5
        assert det_2["t-stuck"]["elapsed_seconds"] == 42.5
        assert det_1["t-stuck"]["elapsed_frozen"] is True
        assert det_1["t-done"]["elapsed_frozen"] is False

    def test_missing_pid_and_live_pid_keep_advancing_without_freezing(self, tmp_path: Path) -> None:
        home = tmp_path / ".castrun"
        repo = tmp_path / "demo-repo"
        repo.mkdir(parents=True)
        store = RunStore(home_override=home)

        plan = PlanSpec(
            run_name="no-pid-run",
            tasks=[TaskSpec(id="t1", prompt="work", workspace=str(repo))],
        )
        route = RouteDecision(
            task_id="t1",
            track="default",
            worker="cursor",
            model="model-fast",
            agy_pool=None,
            isolation="direct",
            reason="test",
            workspace_path=str(repo),
            primary_repo=str(repo),
        )
        store.init_run("run-no-pid", plan, [route], status="running")
        store.save_task_status(
            "run-no-pid",
            "t1",
            {
                "task_id": "t1",
                "status": "running",
                "worker": "cursor",
                "model": "model-fast",
                "started_at": 1000.0,
                "updated_at": 1005.0,
            },
        )

        with patch("castrun.timeline.time.time", return_value=1020.0):
            runs_a = list_runs(limit=10, home_override=home)
            det_a = get_run_live_detail("run-no-pid", home_override=home)
        with patch("castrun.timeline.time.time", return_value=1080.0):
            runs_b = list_runs(limit=10, home_override=home)
            det_b = get_run_live_detail("run-no-pid", home_override=home)

        assert runs_a[0]["active_tasks"][0]["elapsed_seconds"] == 20.0
        assert runs_b[0]["active_tasks"][0]["elapsed_seconds"] == 80.0
        assert runs_a[0]["active_tasks"][0]["elapsed_frozen"] is False
        assert det_a["tasks"][0]["elapsed_seconds"] == 20.0
        assert det_b["tasks"][0]["elapsed_seconds"] == 80.0
        assert det_a["tasks"][0]["elapsed_frozen"] is False

        # Live PID behaves identically
        store.save_runner_pid("run-no-pid", os.getpid())
        with patch("castrun.timeline.time.time", return_value=1120.0):
            det_live = get_run_live_detail("run-no-pid", home_override=home)
        assert det_live["runner_alive"] is True
        assert det_live["tasks"][0]["elapsed_seconds"] == 120.0
        assert det_live["tasks"][0]["elapsed_frozen"] is False


class TestEngineLockAndInterrupt:
    def test_run_plan_saves_runner_pid_holds_lock_and_releases_on_finish(self, tmp_path: Path) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="lock-lifecycle",
            tasks=[
                TaskSpec(
                    id="t1",
                    workspace=str(repo),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="edit file",
                )
            ],
        )
        lpath = lock_file_path(repo, home_override=home)
        observed: dict[str, object] = {}

        async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            observed["lock_exists"] = lpath.is_file()
            observed["runner_pid"] = engine.store.load_runner_pid("run-lock-ok")
            return _proc_result(task_id=ctx.task_id)

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_fake_exec),
        ):
            manifest = engine.run_plan(plan, run_id="run-lock-ok")

        assert manifest.status == "completed"
        assert observed["lock_exists"] is True
        assert observed["runner_pid"] == os.getpid()
        assert not lpath.exists()

    def test_run_plan_blocks_concurrent_direct_write_and_allow_concurrent_bypasses(
        self, tmp_path: Path
    ) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="concurrent-check",
            tasks=[
                TaskSpec(
                    id="t1",
                    workspace=str(repo),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="edit file",
                )
            ],
        )
        lpath = lock_file_path(repo, home_override=home)

        async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            return _proc_result(task_id=ctx.task_id)

        with WorkspaceRunLock(
            [repo],
            run_id="run-holder",
            run_name="holder",
            origin=engine.origin,
            home_override=home,
        ):
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                with pytest.raises(WorkspaceConflictError) as exc_info:
                    engine.run_plan(plan, run_id="run-blocked")

                assert len(exc_info.value.conflicts) == 1
                assert exc_info.value.conflicts[0].run_id == "run-holder"
                assert not (engine.store.run_dir("run-blocked") / "manifest.json").exists()

                # allow_concurrent=True bypasses lock acquisition and leaves holder's lock intact
                bypassed = engine.run_plan(plan, run_id="run-allowed", allow_concurrent=True)
                assert bypassed.status == "completed"
                assert lpath.is_file()
                holder_payload = json.loads(lpath.read_text(encoding="utf-8"))
                assert holder_payload["run_id"] == "run-holder"

        assert not lpath.exists()

    def test_resume_run_blocks_concurrent_direct_write_and_allows_override(
        self, tmp_path: Path
    ) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="resume-lock",
            tasks=[
                TaskSpec(
                    id="t1",
                    workspace=str(repo),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="first fail",
                )
            ],
        )
        lpath = lock_file_path(repo, home_override=home)

        async def _fail_once(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            return _proc_result(is_error=True, error_message="SyntaxError: boom", task_id=ctx.task_id)

        async def _succeed(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            return _proc_result(task_id=ctx.task_id)

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_fail_once),
        ):
            first = engine.run_plan(plan, run_id="run-resume-guard")
        assert first.status == "completed_with_errors"
        assert not lpath.exists()

        with WorkspaceRunLock(
            [repo],
            run_id="run-other",
            run_name="other",
            origin=engine.origin,
            home_override=home,
        ):
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_succeed),
            ):
                with pytest.raises(WorkspaceConflictError):
                    engine.resume_run("run-resume-guard")

                # Manifest stays untouched when blocked before execution
                untouched = engine.store.load_manifest("run-resume-guard")
                assert untouched.status == "completed_with_errors"
                assert untouched.results["t1"].status == "failed"

                resumed = engine.resume_run("run-resume-guard", allow_concurrent=True)
                assert resumed.status == "completed"
                assert lpath.is_file()

        assert not lpath.exists()

    def test_cancelled_run_marks_unfinished_tasks_and_manifest_failed_and_releases_lock(
        self, tmp_path: Path
    ) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="cancel-run",
            tasks=[
                TaskSpec(id="t1", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                TaskSpec(
                    id="t2",
                    workspace=str(repo),
                    worker="cursor",
                    allow_fallback=False,
                    depends_on=["t1"],
                    prompt="b",
                ),
                TaskSpec(
                    id="t3",
                    workspace=str(repo),
                    worker="cursor",
                    allow_fallback=False,
                    depends_on=["t2"],
                    prompt="c",
                ),
            ],
        )
        lpath = lock_file_path(repo, home_override=home)

        async def _scenario() -> None:
            t2_started = asyncio.Event()

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                if ctx.task_id == "t1":
                    return _proc_result(task_id="t1")
                t2_started.set()
                await asyncio.sleep(60)
                return _proc_result(task_id=ctx.task_id)

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                run_task = asyncio.create_task(engine.run_plan_async(plan, run_id="run-cancel"))
                await asyncio.wait_for(t2_started.wait(), timeout=5.0)
                assert lpath.is_file()
                run_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await run_task

        asyncio.run(_scenario())

        assert not lpath.exists()
        reloaded = engine.store.load_manifest("run-cancel")
        assert reloaded.status == "failed"
        assert reloaded.results["t1"].status == "completed"
        assert reloaded.results["t2"].status == "failed"
        assert reloaded.results["t3"].status == "failed"
        t2_status = engine.store.load_task_status("run-cancel", "t2")
        assert t2_status is not None and t2_status["status"] == "failed"

    def test_keyboard_interrupt_in_run_and_resume_marks_failed_and_releases_lock(
        self, tmp_path: Path
    ) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="kb-interrupt",
            tasks=[
                TaskSpec(id="t1", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a"),
                TaskSpec(
                    id="t2",
                    workspace=str(repo),
                    worker="cursor",
                    allow_fallback=False,
                    depends_on=["t1"],
                    prompt="b",
                ),
            ],
        )
        lpath = lock_file_path(repo, home_override=home)

        async def _raise_kb(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            raise KeyboardInterrupt()

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_raise_kb),
        ):
            with pytest.raises(KeyboardInterrupt):
                engine.run_plan(plan, run_id="run-kb")

        assert not lpath.exists()
        after_run = engine.store.load_manifest("run-kb")
        assert after_run.status == "failed"
        assert after_run.results["t1"].status == "failed"
        assert after_run.results["t2"].status == "failed"

        # Same guarantee during resume_run
        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_raise_kb),
        ):
            with pytest.raises(KeyboardInterrupt):
                engine.resume_run("run-kb")

        assert not lpath.exists()
        after_resume = engine.store.load_manifest("run-kb")
        assert after_resume.status == "failed"
        assert after_resume.results["t1"].status == "failed"
        assert after_resume.results["t2"].status == "failed"

    def test_unexpected_exception_releases_workspace_lock(self, tmp_path: Path) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="boom-release",
            tasks=[
                TaskSpec(id="t1", workspace=str(repo), worker="cursor", allow_fallback=False, prompt="a")
            ],
        )
        lpath = lock_file_path(repo, home_override=home)

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch.object(engine.store, "init_run", side_effect=RuntimeError("disk full")),
        ):
            with pytest.raises(RuntimeError, match="disk full"):
                engine.run_plan(plan, run_id="run-disk-full")

        assert not lpath.exists()


class TestCliZombieTimerAndSigterm:
    def test_status_and_collect_live_tasks_freeze_elapsed_when_runner_dead(self, tmp_path: Path) -> None:
        home = tmp_path / ".castrun"
        repo = tmp_path / "demo-repo"
        repo.mkdir(parents=True)
        store = RunStore(home_override=home, origin="cursor")

        plan = PlanSpec(
            run_name="cli-zombie-freeze",
            tasks=[
                TaskSpec(id="t-done", prompt="done", workspace=str(repo)),
                TaskSpec(id="t-stuck", prompt="stuck", workspace=str(repo)),
            ],
        )
        routes = [
            RouteDecision(
                task_id=tid,
                track="default",
                worker="cursor",
                model="model-fast",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(repo),
                primary_repo=str(repo),
            )
            for tid in ("t-done", "t-stuck")
        ]
        manifest = store.init_run("run-cli-zombie", plan, routes, status="running", origin="cursor")
        manifest.results["t-done"] = TaskResult(
            task_id="t-done",
            status="completed",
            worker="cursor",
            model="model-fast",
            duration_seconds=3.2,
        )
        store.save_manifest(manifest)
        store.save_runner_pid("run-cli-zombie", 999998)
        store.save_task_status(
            "run-cli-zombie",
            "t-stuck",
            {
                "task_id": "t-stuck",
                "status": "running",
                "worker": "cursor",
                "model": "model-fast",
                "started_at": 1000.0,
                "updated_at": 1011.0,
            },
        )
        tdir = store.task_dir("run-cli-zombie", "t-stuck")
        os.utime(tdir / "status.json", (1011.0, 1011.0))
        ev_file = tdir / "events.jsonl"
        ev_file.write_text(json.dumps({"event": "init", "init": {"model": "m"}}) + "\n", encoding="utf-8")
        os.utime(ev_file, (1027.5, 1027.5))

        env = {"CASTRUN_HOME": str(home), "CASTRUN_SUBAGENT": "0", "CASTRUN_WORKER": "0"}

        with (
            patch.dict(os.environ, env, clear=False),
            patch("castrun.cli.platform_utils.pid_alive", return_value=False),
            patch("castrun.cli.time.time", return_value=2000.0),
        ):
            buf_j1 = io.StringIO()
            with redirect_stdout(buf_j1):
                assert cli_main(["status", "run-cli-zombie", "--origin", "cursor", "--json"]) == 0
            buf_txt_zh = io.StringIO()
            with redirect_stdout(buf_txt_zh):
                assert cli_main(["status", "run-cli-zombie", "--origin", "cursor", "--lang", "zh-CN"]) == 0
            buf_txt_en = io.StringIO()
            with redirect_stdout(buf_txt_en):
                assert cli_main(["status", "run-cli-zombie", "--origin", "cursor", "--lang", "en"]) == 0
            direct_dead = _collect_live_tasks(store, manifest, runner_dead=True)

        with (
            patch.dict(os.environ, env, clear=False),
            patch("castrun.cli.platform_utils.pid_alive", return_value=False),
            patch("castrun.cli.time.time", return_value=6000.0),
        ):
            buf_j2 = io.StringIO()
            with redirect_stdout(buf_j2):
                assert cli_main(["status", "run-cli-zombie", "--origin", "cursor", "--json"]) == 0

        with patch("castrun.cli.time.time", return_value=1100.0):
            direct_live = _collect_live_tasks(store, manifest, runner_dead=False)

        tasks_1 = {t["task_id"]: t for t in json.loads(buf_j1.getvalue())["live_tasks"]}
        tasks_2 = {t["task_id"]: t for t in json.loads(buf_j2.getvalue())["live_tasks"]}
        assert tasks_1["t-stuck"]["elapsed_seconds"] == 27.5
        assert tasks_2["t-stuck"]["elapsed_seconds"] == 27.5
        assert tasks_1["t-stuck"]["elapsed_frozen"] is True
        assert tasks_1["t-done"]["elapsed_seconds"] == 3.2
        assert tasks_1["t-done"]["elapsed_frozen"] is False
        assert "27.5s (已冻结)" in buf_txt_zh.getvalue()
        assert "27.5s (frozen)" in buf_txt_en.getvalue()

        assert {t["task_id"]: t for t in direct_dead}["t-stuck"]["elapsed_seconds"] == 27.5
        assert {t["task_id"]: t for t in direct_live}["t-stuck"]["elapsed_seconds"] == 100.0
        assert {t["task_id"]: t for t in direct_live}["t-stuck"]["elapsed_frozen"] is False

    @pytest.mark.skipif(not hasattr(signal, "SIGTERM"), reason="SIGTERM unavailable on this platform")
    def test_sigterm_handler_registers_raises_once_and_restores(self) -> None:
        prev = signal.getsignal(signal.SIGTERM)
        with _install_detached_sigterm_handler(enabled=True) as state:
            installed = signal.getsignal(signal.SIGTERM)
            assert installed is not prev
            assert callable(installed)
            with pytest.raises(KeyboardInterrupt, match="SIGTERM"):
                installed(signal.SIGTERM, None)
            assert state["triggered"] is True
            # Second SIGTERM is suppressed so cleanup/lock-release cannot be interrupted
            installed(signal.SIGTERM, None)
        assert signal.getsignal(signal.SIGTERM) is prev

    @pytest.mark.skipif(
        sys.platform == "win32" or not hasattr(signal, "SIGTERM"),
        reason="POSIX SIGTERM subprocess test",
    )
    def test_detached_child_handles_sigterm_marks_failed_and_releases_lock(self, tmp_path: Path) -> None:
        home = tmp_path / ".castrun"
        repo = tmp_path / "sigterm-repo"
        repo.mkdir(parents=True)
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)

        plan_file = tmp_path / "plan.json"
        plan_file.write_text(
            json.dumps(
                {
                    "run_name": "sigterm-child",
                    "tasks": [
                        {
                            "id": "t1",
                            "workspace": str(repo),
                            "worker": "cursor",
                            "isolation": "direct",
                            "allow_fallback": False,
                            "prompt": "hang until sigterm",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        lpath = lock_file_path(repo, home_override=home)
        repo_root = str(Path(__file__).resolve().parent.parent)
        driver = (
            "import asyncio, sys\n"
            "from unittest.mock import patch\n"
            "from castrun.cli import main\n"
            "async def _hang(runner, ctx, events_path, stderr_path, resume_session_id=None):\n"
            "    events_path.parent.mkdir(parents=True, exist_ok=True)\n"
            "    events_path.write_text('', encoding='utf-8')\n"
            "    stderr_path.write_text('', encoding='utf-8')\n"
            "    await asyncio.sleep(60)\n"
            "with patch('castrun.quota.fetch_agy_usage', return_value=([], 'offline')), "
            "patch('castrun.engine.execute_process', side_effect=_hang):\n"
            "    raise SystemExit(main(sys.argv[1:]))\n"
        )
        env = os.environ.copy()
        env.update(
            {
                "CASTRUN_HOME": str(home),
                "CASTRUN_SUBAGENT": "0",
                "CASTRUN_WORKER": "0",
                "PYTHONPATH": repo_root,
            }
        )
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                driver,
                "run",
                str(plan_file),
                "--run-id",
                "run-sigterm-e2e",
                "--detached-child",
                "--origin",
                "cursor",
                "--no-notify",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            store = RunStore(home_override=home, origin="cursor")
            deadline = time.time() + 10.0
            while time.time() < deadline:
                t_status = store.load_task_status("run-sigterm-e2e", "t1")
                if lpath.is_file() and t_status and t_status.get("status") == "running":
                    break
                assert proc.poll() is None, f"child exited early: {proc.stderr.read()}"
                time.sleep(0.05)
            else:
                raise AssertionError("Timed out waiting for detached child to acquire lock and start task")

            os.kill(proc.pid, signal.SIGTERM)
            rc = proc.wait(timeout=10.0)
            stderr_out = proc.stderr.read()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)

        assert rc == 143, f"expected 143, got {rc}; stderr={stderr_out}"
        assert not lpath.exists()
        reloaded = store.load_manifest("run-sigterm-e2e")
        assert reloaded.status == "failed"
        assert reloaded.results["t1"].status == "failed"
