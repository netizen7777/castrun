"""Unit tests for Phase 3 engine needs_input suspension, reply wakeup, DAG resume, guard, and notifications."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from castrun import platform_utils, security
from castrun.cast import run_cast
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.i18n import use_lang
from castrun.models import (
    PlanSpec,
    QuestionOption,
    RouteDecision,
    RunManifest,
    TaskQuestion,
    TaskResult,
    TaskSpec,
)
from castrun.notify import notify_run_needs_input
from castrun.run_guard import (
    WorkspaceConflictError,
    WorkspaceRunLock,
    canonical_repo_path,
    find_active_workspace_conflicts,
)
from castrun.runners.base import ProcessResult
from castrun.store import RunStore, _summarize_event_line


def _proc_result(
    *,
    response_text: str = "done",
    session_id: str | None = "sess-1",
    exit_code: int = 0,
    is_error: bool = False,
    error_message: str | None = None,
    usage: dict | None = None,
) -> ProcessResult:
    return ProcessResult(
        exit_code=exit_code,
        duration_seconds=0.05,
        session_id=session_id,
        response_text=response_text,
        filtered_stderr="",
        rate_limited=False,
        is_error=is_error,
        error_message=error_message,
        stalled=False,
        usage=dict(usage or {"input_tokens": 100, "output_tokens": 20}),
    )


def _ask_block(
    question: str,
    *,
    options: list[dict | str] | None = None,
    context: str = "",
    allow_free_text: bool = True,
    prefix: str = "Encountered a decision point.",
) -> str:
    payload: dict[str, object] = {
        "question": question,
        "allow_free_text": allow_free_text,
    }
    if context:
        payload["context"] = context
    if options is not None:
        payload["options"] = options
    return f"{prefix}\n\n```castrun-ask\n{json.dumps(payload, ensure_ascii=False)}\n```\n"


def _init_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Demo Tester"], cwd=str(repo_dir), check=True)
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=str(repo_dir), check=True)
    return repo_dir


def _setup_engine(tmp_path: Path, *, extra_cfg: dict | None = None) -> tuple[DispatcherEngine, Path, Path]:
    home = tmp_path / "home"
    repo = _init_git_repo(tmp_path / "sample-app")
    cfg = {
        **DEFAULT_CONFIG,
        "default_track": "default",
        **(extra_cfg or {}),
    }
    save_config(cfg, home_override=home)
    return DispatcherEngine(home_override=home, origin="antigravity"), home, repo


class TestStoreReplySignalAndAskEvents:
    def test_pending_reply_atomic_crud(self, tmp_path: Path) -> None:
        store = RunStore(home_override=tmp_path / "home", origin="antigravity")
        assert store.load_pending_reply("run-1", "t1") is None

        reply_path = store.save_pending_reply(
            "run-1",
            "t1",
            {"ask_id": "ask-1", "answer": "Use SQLite", "selected_option": "1"},
        )
        assert reply_path.name == "reply.json"
        assert reply_path.is_file()
        loaded = store.load_pending_reply("run-1", "t1")
        assert loaded == {"ask_id": "ask-1", "answer": "Use SQLite", "selected_option": "1"}

        store.clear_pending_reply("run-1", "t1")
        assert not reply_path.exists()
        assert store.load_pending_reply("run-1", "t1") is None
        # Idempotent clear when missing
        store.clear_pending_reply("run-1", "t1")

    def test_append_task_event_and_summarize_event_line(self, tmp_path: Path) -> None:
        store = RunStore(home_override=tmp_path / "home", origin="antigravity")
        ev_path = store.append_task_event(
            "run-1",
            "t1",
            {"type": "needs_input", "ask_id": "ask-1", "question": "Which cache backend?"},
        )
        assert ev_path.name == "events-ask.jsonl"
        assert "needs_input" in (store.read_latest_event_snippet("run-1", "t1") or "")
        assert "Which cache backend?" in (store.read_latest_event_snippet("run-1", "t1") or "")

        store.append_task_event(
            "run-1",
            "t1",
            {"type": "user_reply", "ask_id": "ask-1", "answer": "Redis"},
        )
        lines = ev_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert _summarize_event_line(lines[0]) == "needs_input: Which cache backend?"
        assert _summarize_event_line(lines[1]) == "user_reply: Redis"
        assert store.read_latest_event_snippet("run-1", "t1") == "user_reply: Redis"


class TestRunGuardNeedsInputConflict:
    def test_exited_needs_input_direct_run_blocks_concurrent_direct_writes(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        home = tmp_path / "home"
        repo_direct = tmp_path / "sample-direct"
        repo_wt = tmp_path / "sample-wt"
        repo_ro = tmp_path / "sample-ro"
        for d in (repo_direct, repo_wt, repo_ro):
            d.mkdir()

        # Runner PID 99001 has already exited cleanly after entering needs_input
        monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid == 5500)

        store = RunStore(home_override=home, origin="antigravity")

        # 1. Direct write run in needs_input with dead PID -> MUST conflict via manifest
        plan_direct = PlanSpec(
            run_name="paused-direct",
            tasks=[TaskSpec(id="t1", prompt="edit", workspace=str(repo_direct))],
        )
        route_direct = RouteDecision(
            task_id="t1",
            track="default",
            worker="cursor",
            model="auto",
            agy_pool=None,
            isolation="direct",
            reason="test",
            workspace_path=str(repo_direct),
            primary_repo=str(repo_direct),
            write_repos=[repo_direct.name],
        )
        m_direct = store.init_run("run-paused-direct", plan_direct, [route_direct], status="needs_input")
        m_direct.results["t1"] = TaskResult(
            task_id="t1",
            status="needs_input",
            worker="cursor",
            model="auto",
        )
        store.save_manifest(m_direct)
        store.save_runner_pid("run-paused-direct", 99001)

        # 2. Worktree run in needs_input -> MUST NOT conflict
        plan_wt = PlanSpec(
            run_name="paused-wt",
            tasks=[TaskSpec(id="t1", prompt="wt", workspace=str(repo_wt), isolation="worktree")],
        )
        route_wt = RouteDecision(
            task_id="t1",
            track="default",
            worker="cursor",
            model="auto",
            agy_pool=None,
            isolation="worktree",
            reason="test",
            workspace_path=str(repo_wt),
            primary_repo=str(repo_wt),
            write_repos=[repo_wt.name],
        )
        m_wt = store.init_run("run-paused-wt", plan_wt, [route_wt], status="needs_input")
        m_wt.results["t1"] = TaskResult(task_id="t1", status="needs_input", worker="cursor", model="auto")
        store.save_manifest(m_wt)

        # 3. Read-only run in needs_input -> MUST NOT conflict
        plan_ro = PlanSpec(
            run_name="paused-ro",
            tasks=[TaskSpec(id="t1", prompt="ro", workspace=str(repo_ro), read_only=True, allow_ask=True)],
        )
        route_ro = RouteDecision(
            task_id="t1",
            track="default",
            worker="cursor",
            model="auto",
            agy_pool=None,
            isolation="direct",
            reason="test",
            workspace_path=str(repo_ro),
            primary_repo=str(repo_ro),
            write_repos=[],
            read_repos=[repo_ro.name],
        )
        m_ro = store.init_run("run-paused-ro", plan_ro, [route_ro], status="needs_input")
        m_ro.results["t1"] = TaskResult(task_id="t1", status="needs_input", worker="cursor", model="auto")
        store.save_manifest(m_ro)

        conflicts = find_active_workspace_conflicts(
            [repo_direct, repo_wt, repo_ro],
            home_override=home,
        )
        assert len(conflicts) == 1
        assert conflicts[0].run_id == "run-paused-direct"
        assert conflicts[0].repo_path == canonical_repo_path(repo_direct)
        assert conflicts[0].source == "manifest"

        # Another run attempting to acquire WorkspaceRunLock on repo_direct is blocked
        with pytest.raises(WorkspaceConflictError) as exc_info:
            with WorkspaceRunLock([repo_direct], run_id="run-intruder", home_override=home, pid=5500):
                pass
        assert exc_info.value.conflicts[0].run_id == "run-paused-direct"
        assert exc_info.value.conflicts[0].source == "manifest"

        # Self resume (same run_id) is allowed without conflict
        with WorkspaceRunLock([repo_direct], run_id="run-paused-direct", home_override=home, pid=5500):
            pass


class TestNotifyNeedsInput:
    def test_notify_run_needs_input_bilingual_and_switches(self, tmp_path: Path) -> None:
        manifest = RunManifest(
            run_id="run-ask-1",
            run_name="sample-feature",
            status="needs_input",
            created_at="2026-12-27T05:00:00Z",
            updated_at="2026-12-27T05:01:00Z",
            plan=PlanSpec(run_name="sample-feature", tasks=[]),
        )
        long_q = "Choose token storage strategy? " + ("detail " * 25)
        question = TaskQuestion(
            ask_id="ask-1",
            round=1,
            question=long_q,
        )

        with patch("castrun.notify.send_macos_notification", return_value=(True, None)) as mock_send:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                with use_lang("zh-CN"):
                    ok_zh, err_zh = notify_run_needs_input(manifest, "t-auth", question, DEFAULT_CONFIG)
                assert ok_zh is True and err_zh is None
                zh_kwargs = mock_send.call_args.kwargs
                assert zh_kwargs["title"] == "CastRun 等待你的回复"
                assert zh_kwargs["subtitle"] == "sample-feature / t-auth"
                assert long_q[:120] in zh_kwargs["message"]
                assert long_q[:125] not in zh_kwargs["message"]

                with use_lang("en"):
                    ok_en, err_en = notify_run_needs_input(manifest, "t-auth", question, DEFAULT_CONFIG)
                assert ok_en is True and err_en is None
                en_kwargs = mock_send.call_args.kwargs
                assert en_kwargs["title"] == "CastRun Needs Your Input"
                assert en_kwargs["subtitle"] == "sample-feature / t-auth"
                assert long_q[:120] in en_kwargs["message"]

        # Disabled via notifications.macos_banner = False (even if macos = True)
        cfg_disabled = {
            **DEFAULT_CONFIG,
            "notifications": {
                **DEFAULT_CONFIG["notifications"],
                "macos_banner": False,
            },
        }
        with patch("castrun.notify.send_macos_notification") as mock_send_off:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                ok_off, err_off = notify_run_needs_input(manifest, "t-auth", question, cfg_disabled)
            assert ok_off is False
            assert err_off == "disabled"
            mock_send_off.assert_not_called()

        # Disabled via CASTRUN_DISABLE_NOTIFY=1
        with patch.dict(os.environ, {"CASTRUN_DISABLE_NOTIFY": "1"}):
            ok_env, err_env = notify_run_needs_input(manifest, "t-auth", question, DEFAULT_CONFIG)
            assert ok_env is False
            assert err_env == "disabled"


class TestAskSwitchAndCastIntegration:
    def test_allow_ask_precedence_for_run_and_read_only(self, tmp_path: Path) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="switch-check",
            tasks=[
                TaskSpec(
                    id="t-default",
                    workspace=str(repo),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="Writable task default allow_ask",
                ),
                TaskSpec(
                    id="t-ro-default",
                    workspace=str(repo),
                    worker="cursor",
                    read_only=True,
                    allow_fallback=False,
                    prompt="Read-only task default allow_ask=False",
                ),
                TaskSpec(
                    id="t-ro-explicit",
                    workspace=str(repo),
                    worker="cursor",
                    read_only=True,
                    allow_ask=True,
                    allow_fallback=False,
                    prompt="Read-only task explicit allow_ask=True",
                ),
                TaskSpec(
                    id="t-off",
                    workspace=str(repo),
                    worker="cursor",
                    allow_ask=False,
                    allow_fallback=False,
                    prompt="Writable task explicit allow_ask=False",
                ),
            ],
        )
        prompts_seen: dict[str, str] = {}

        async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            prompts_seen[ctx.task_id] = ctx.prompt
            return _proc_result(
                response_text=_ask_block("Should I pause?"),
                session_id=f"s-{ctx.task_id}",
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_fake_exec),
            patch("castrun.engine.notify_run_needs_input", return_value=(False, "disabled")),
        ):
            manifest = engine.run_plan(plan, run_id="run-switches")

        assert "castrun-ask" in prompts_seen["t-default"]
        assert "castrun-ask" not in prompts_seen["t-ro-default"]
        assert "castrun-ask" in prompts_seen["t-ro-explicit"]
        assert "castrun-ask" not in prompts_seen["t-off"]

        assert manifest.results["t-default"].status == "needs_input"
        assert manifest.results["t-ro-default"].status == "completed"
        assert manifest.results["t-ro-default"].pending_question is None
        assert manifest.results["t-ro-explicit"].status == "needs_input"
        assert manifest.results["t-off"].status == "completed"
        assert manifest.results["t-off"].pending_question is None
        assert manifest.status == "needs_input"

    def test_config_allow_ask_false_disables_default_for_run(self, tmp_path: Path) -> None:
        engine, _, repo = _setup_engine(tmp_path, extra_cfg={"allow_ask": False})
        plan = PlanSpec(
            run_name="cfg-off",
            tasks=[TaskSpec(id="t1", workspace=str(repo), worker="cursor", prompt="work")],
        )

        async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            assert "castrun-ask" not in ctx.prompt
            return _proc_result(response_text=_ask_block("Ignored ask?"))

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_fake_exec),
        ):
            manifest = engine.run_plan(plan, run_id="run-cfg-off")

        assert manifest.status == "completed"
        assert manifest.results["t1"].status == "completed"

    def test_cast_allow_ask_passthrough(self, tmp_path: Path) -> None:
        _, home, repo = _setup_engine(tmp_path)

        async def _fake_cast_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            return _proc_result(
                response_text=_ask_block("Clarify target module?", options=["Core", "CLI"]),
                session_id="s-cast-1",
            )

        fake_agents = [
            {
                "id": "cursor",
                "name": "Cursor",
                "transport": "cli",
                "installed": True,
                "tracks": ["default"],
            }
        ]
        with (
            patch("castrun.cast.discover_agents", return_value=fake_agents),
            patch("castrun.cast.execute_process", side_effect=_fake_cast_exec),
            patch("castrun.notify.send_macos_notification", return_value=(False, "disabled")),
        ):
            # Default allow_ask=False -> completes normally without suspending
            res_default = run_cast(
                "ask",
                str(repo),
                "Explain architecture",
                to_worker="cursor",
                origin="antigravity",
                home_override=home,
            )
            store = RunStore(home_override=home, origin="antigravity")
            m_default = store.load_manifest(res_default["run_id"])
            assert m_default.plan.tasks[0].allow_ask is False
            assert res_default["status"] == "completed"

            # Explicit allow_ask=True -> suspends in needs_input without triggering cooldown
            res_ask = run_cast(
                "ask",
                str(repo),
                "Explain architecture",
                to_worker="cursor",
                allow_ask=True,
                origin="antigravity",
                home_override=home,
            )
            m_ask = store.load_manifest(res_ask["run_id"])
            assert m_ask.plan.tasks[0].allow_ask is True
            assert res_ask["status"] == "needs_input"
            assert m_ask.status == "needs_input"
            assert m_ask.results["ask"].pending_question is not None
            assert m_ask.results["ask"].pending_question.question == "Clarify target module?"


class TestEngineSuspendWorktreeVerifyAndDag:
    def test_worktree_and_dirty_state_preserved_and_verify_skipped_while_suspended(
        self,
        tmp_path: Path,
    ) -> None:
        engine, _, repo = _setup_engine(tmp_path)
        verify_marker = tmp_path / "verify-ran.txt"
        plan = PlanSpec(
            run_name="wt-suspend",
            tasks=[
                TaskSpec(
                    id="t-wt",
                    workspace=str(repo),
                    worker="cursor",
                    isolation="worktree",
                    owned_paths=["app.py"],
                    verify_cmd=f"{sys.executable} -c \"from pathlib import Path; Path({str(verify_marker)!r}).write_text('ran')\"",
                    verify_strict=True,
                    rollback_on_verify_fail=True,
                    allow_fallback=False,
                    prompt="Update app.py",
                )
            ],
        )

        async def _first_turn(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            # Make partial edit inside the worktree before asking
            (Path(ctx.primary_dir) / "app.py").write_text("VALUE = 'partial'\n", encoding="utf-8")
            return _proc_result(
                response_text=_ask_block(
                    "Should VALUE be 2 or 3?",
                    options=[
                        {"id": "1", "label": "Set VALUE = 2", "recommended": True},
                        {"id": "2", "label": "Set VALUE = 3"},
                    ],
                ),
                session_id="sess-wt-1",
                usage={"input_tokens": 200, "output_tokens": 40},
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_first_turn),
            patch("castrun.engine.notify_run_needs_input", return_value=(True, None)) as mock_notify,
        ):
            manifest = engine.run_plan(plan, run_id="run-wt-ask")

        assert manifest.status == "needs_input"
        mock_notify.assert_called_once()
        res = manifest.results["t-wt"]
        assert res.status == "needs_input"
        assert res.session_id == "sess-wt-1"
        assert res.ask_count == 1
        assert res.pending_question is not None
        assert res.pending_question.question == "Should VALUE be 2 or 3?"
        assert res.verify_exit_code is None
        assert not verify_marker.exists(), "verify_cmd must be skipped while task is in needs_input"

        # Worktree directory and dirty partial edits are preserved on disk
        wt_dir = Path(res.worktrees[repo.name])
        assert wt_dir.is_dir()
        assert (wt_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 'partial'\n"

        # Summary, status, and events-ask.jsonl persisted
        saved_summary = TaskResult.from_dict(
            json.loads((engine.store.task_dir("run-wt-ask", "t-wt") / "summary.json").read_text(encoding="utf-8"))
        )
        assert saved_summary.status == "needs_input"
        assert saved_summary.pending_question == res.pending_question
        saved_status = engine.store.load_task_status("run-wt-ask", "t-wt")
        assert saved_status is not None and saved_status["status"] == "needs_input"
        ask_events = (
            (engine.store.task_dir("run-wt-ask", "t-wt") / "events-ask.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        )
        assert len(ask_events) == 1
        assert json.loads(ask_events[0])["type"] == "needs_input"

        # Now reply synchronously: resumes in existing worktree + session_id, then runs verify_cmd
        resumed_calls: list[tuple[str | None, str, str]] = []

        async def _second_turn(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            resumed_calls.append((resume_session_id, ctx.primary_dir, ctx.prompt))
            assert (Path(ctx.primary_dir) / "app.py").read_text(encoding="utf-8") == "VALUE = 'partial'\n"
            (Path(ctx.primary_dir) / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            return _proc_result(
                response_text="Updated VALUE to 2",
                session_id="sess-wt-1",
                usage={"input_tokens": 150, "output_tokens": 30},
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_second_turn),
        ):
            reply_out = engine.reply_task("run-wt-ask", option_id="1", answer="Keep clean formatting")

        assert reply_out["ok"] is True
        assert reply_out["task_id"] == "t-wt"
        assert reply_out["action"] == "resumed_run"
        assert reply_out["status"] == "completed"

        assert len(resumed_calls) == 1
        sid_seen, dir_seen, prompt_seen = resumed_calls[0]
        assert sid_seen == "sess-wt-1"
        assert Path(dir_seen) == wt_dir
        assert "Set VALUE = 2" in prompt_seen
        assert "Keep clean formatting" in prompt_seen
        assert verify_marker.is_file(), "verify_cmd must run once resumed task completes"

        final_manifest = engine.store.load_manifest("run-wt-ask")
        final_res = final_manifest.results["t-wt"]
        assert final_manifest.status == "completed"
        assert final_res.status == "completed"
        assert final_res.pending_question is None
        assert final_res.ask_count == 1
        assert len(final_res.ask_history) == 1
        assert final_res.ask_history[0].selected_option == "1"
        assert "Keep clean formatting" in (final_res.ask_history[0].answer or "")
        assert final_res.usage["input_tokens"] == 350
        assert len(final_res.attempts) == 2
        assert engine.store.load_pending_reply("run-wt-ask", "t-wt") is None

    def test_parallel_branch_does_not_block_and_downstream_never_marked_skipped(
        self,
        tmp_path: Path,
    ) -> None:
        engine, home, repo_a = _setup_engine(tmp_path)
        repo_b = _init_git_repo(tmp_path / "parallel-app")

        plan = PlanSpec(
            run_name="dag-parallel-ask",
            tasks=[
                TaskSpec(
                    id="a-ask",
                    workspace=str(repo_a),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="Task A asks a question",
                ),
                TaskSpec(
                    id="a-down",
                    workspace=str(repo_a),
                    worker="cursor",
                    depends_on=["a-ask"],
                    allow_fallback=False,
                    prompt="Downstream of Task A",
                ),
                TaskSpec(
                    id="b-1",
                    workspace=str(repo_b),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="Independent branch step 1",
                ),
                TaskSpec(
                    id="b-2",
                    workspace=str(repo_b),
                    worker="cursor",
                    depends_on=["b-1"],
                    allow_fallback=False,
                    prompt="Independent branch step 2",
                ),
            ],
        )

        executed_phase1: list[str] = []

        async def _phase1_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            executed_phase1.append(ctx.task_id)
            if ctx.task_id == "a-ask":
                (repo_a / "app.py").write_text("VALUE = 'draft'\n", encoding="utf-8")
                return _proc_result(
                    response_text=_ask_block("Use v1 or v2 endpoint?", options=["v1", "v2"]),
                    session_id="sess-a-ask",
                )
            return _proc_result(
                response_text=f"completed-{ctx.task_id}",
                session_id=f"sess-{ctx.task_id}",
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_phase1_exec),
            patch("castrun.engine.notify_run_needs_input", return_value=(False, "disabled")),
        ):
            m1 = engine.run_plan(plan, run_id="run-par")

        # Parallel branch b-1 -> b-2 ran to completion, a-ask suspended, a-down stayed pending (NOT skipped!)
        assert m1.status == "needs_input"
        assert set(executed_phase1) == {"a-ask", "b-1", "b-2"}
        assert m1.results["b-1"].status == "completed"
        assert m1.results["b-2"].status == "completed"
        assert m1.results["a-ask"].status == "needs_input"
        assert "a-down" not in m1.results
        assert not (engine.store.task_dir("run-par", "a-down") / "summary.json").exists()

        # Phase 2: reply to a-ask after runner exited -> resumes a-ask via session_id, unlocks a-down, skips b-1/b-2
        executed_phase2: list[tuple[str, str | None]] = []
        downstream_prompt = ""

        async def _phase2_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            nonlocal downstream_prompt
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            executed_phase2.append((ctx.task_id, resume_session_id))
            if ctx.task_id == "a-down":
                downstream_prompt = ctx.prompt
            return _proc_result(
                response_text=f"finished-{ctx.task_id}",
                session_id=resume_session_id or f"sess-{ctx.task_id}",
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_phase2_exec),
        ):
            rep = engine.reply_task("run-par", option_id="2")

        assert rep["action"] == "resumed_run"
        assert rep["status"] == "completed"
        assert executed_phase2 == [("a-ask", "sess-a-ask"), ("a-down", None)]
        assert "finished-a-ask" in downstream_prompt

        m2 = engine.store.load_manifest("run-par")
        assert m2.status == "completed"
        for tid in ("a-ask", "a-down", "b-1", "b-2"):
            assert m2.results[tid].status == "completed"

    def test_live_runner_polls_reply_json_and_resumes_in_same_process(
        self,
        tmp_path: Path,
    ) -> None:
        engine, _, repo_a = _setup_engine(tmp_path, extra_cfg={"reply_poll_interval_seconds": 0.05})
        repo_b = _init_git_repo(tmp_path / "slow-app")

        plan = PlanSpec(
            run_name="live-wakeup",
            tasks=[
                TaskSpec(
                    id="fast-ask",
                    workspace=str(repo_a),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="Ask fast",
                ),
                TaskSpec(
                    id="after-ask",
                    workspace=str(repo_a),
                    worker="cursor",
                    depends_on=["fast-ask"],
                    allow_fallback=False,
                    prompt="Run after fast-ask completes",
                ),
                TaskSpec(
                    id="slow-peer",
                    workspace=str(repo_b),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="Keep runner alive while fast-ask awaits reply",
                ),
            ],
        )

        ask_paused_event = asyncio.Event()
        allow_slow_finish = asyncio.Event()
        call_trace: list[tuple[str, str | None]] = []

        async def _live_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            call_trace.append((ctx.task_id, resume_session_id))

            if ctx.task_id == "fast-ask" and resume_session_id is None:
                return _proc_result(
                    response_text=_ask_block("Confirm live wakeup?"),
                    session_id="sess-live-fast",
                )
            if ctx.task_id == "fast-ask" and resume_session_id == "sess-live-fast":
                return _proc_result(
                    response_text="fast-ask-resumed-done",
                    session_id="sess-live-fast",
                )
            if ctx.task_id == "after-ask":
                allow_slow_finish.set()
                return _proc_result(response_text="after-ask-done", session_id="sess-after")
            if ctx.task_id == "slow-peer":
                await asyncio.wait_for(allow_slow_finish.wait(), timeout=5.0)
                return _proc_result(response_text="slow-peer-done", session_id="sess-slow")
            raise AssertionError(f"Unexpected call: {ctx.task_id}")

        def _on_notify(manifest, task_id, question, config):
            ask_paused_event.set()
            return False, "disabled"

        async def _scenario() -> tuple[RunManifest, dict]:
            run_task = asyncio.create_task(engine.run_plan_async(plan, run_id="run-live-wake"))
            await asyncio.wait_for(ask_paused_event.wait(), timeout=5.0)
            # Deliver reply while slow-peer is still running inside the live DAG loop
            reply_res = await asyncio.to_thread(
                engine.reply_task,
                "run-live-wake",
                "fast-ask",
                answer="Proceed immediately",
            )
            final_manifest = await asyncio.wait_for(run_task, timeout=5.0)
            return final_manifest, reply_res

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_live_exec),
            patch("castrun.engine.notify_run_needs_input", side_effect=_on_notify),
        ):
            final_manifest, reply_res = asyncio.run(_scenario())

        assert reply_res["action"] == "signaled_live_runner"
        assert final_manifest.status == "completed"
        assert ("fast-ask", None) in call_trace
        assert ("fast-ask", "sess-live-fast") in call_trace
        assert ("after-ask", None) in call_trace
        assert final_manifest.results["fast-ask"].status == "completed"
        assert final_manifest.results["after-ask"].status == "completed"
        assert final_manifest.results["slow-peer"].status == "completed"
        assert len(final_manifest.results["fast-ask"].ask_history) == 1
        assert engine.store.load_pending_reply("run-live-wake", "fast-ask") is None


class TestMultiRoundBudgetAndReplyActions:
    def test_multi_round_ask_enforces_max_asks_cap(self, tmp_path: Path) -> None:
        engine, _, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="budget-cap",
            tasks=[
                TaskSpec(
                    id="t-cap",
                    workspace=str(repo),
                    worker="cursor",
                    max_asks=2,
                    allow_fallback=False,
                    prompt="Task with max_asks=2",
                )
            ],
        )

        turn = {"n": 0}
        followup_prompts: list[str] = []

        async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            turn["n"] += 1
            if resume_session_id is not None:
                followup_prompts.append(ctx.prompt)
            # Worker stubbornly outputs castrun-ask on ALL 3 turns
            return _proc_result(
                response_text=_ask_block(f"Question round {turn['n']}?"),
                session_id="sess-cap",
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_fake_exec),
            patch("castrun.engine.notify_run_needs_input", return_value=(False, "disabled")),
        ):
            m1 = engine.run_plan(plan, run_id="run-cap")
            assert m1.status == "needs_input"
            assert m1.results["t-cap"].ask_count == 1
            assert m1.results["t-cap"].pending_question.round == 1  # type: ignore[union-attr]

            # Reply 1 -> worker asks round 2 (allowed, ask_count becomes 2)
            r1 = engine.reply_task("run-cap", answer="Answer 1")
            assert r1["action"] == "resumed_run"
            assert r1["status"] == "needs_input"
            m2 = engine.store.load_manifest("run-cap")
            assert m2.results["t-cap"].ask_count == 2
            assert m2.results["t-cap"].pending_question.round == 2  # type: ignore[union-attr]
            assert len(m2.results["t-cap"].ask_history) == 1

            # Reply 2 -> worker tries to ask round 3, but ask_count == max_asks == 2 -> ignored and completed!
            r2 = engine.reply_task("run-cap", answer="Answer 2")
            assert r2["action"] == "resumed_run"
            assert r2["status"] == "completed"
            m3 = engine.store.load_manifest("run-cap")
            assert m3.status == "completed"
            assert m3.results["t-cap"].status == "completed"
            assert m3.results["t-cap"].pending_question is None
            assert m3.results["t-cap"].ask_count == 2
            assert len(m3.results["t-cap"].ask_history) == 2

        assert len(followup_prompts) == 2
        assert "不再接受" in followup_prompts[1]

    def test_partial_reply_with_multiple_needs_input_tasks(self, tmp_path: Path) -> None:
        engine, _, repo_a = _setup_engine(tmp_path)
        repo_b = _init_git_repo(tmp_path / "second-app")
        plan = PlanSpec(
            run_name="two-asks",
            tasks=[
                TaskSpec(id="t1", workspace=str(repo_a), worker="cursor", prompt="ask 1"),
                TaskSpec(id="t2", workspace=str(repo_b), worker="cursor", prompt="ask 2"),
            ],
        )

        async def _ask_both(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            if resume_session_id is None:
                return _proc_result(
                    response_text=_ask_block(f"Question for {ctx.task_id}?"),
                    session_id=f"s-{ctx.task_id}",
                )
            return _proc_result(response_text=f"done-{ctx.task_id}", session_id=resume_session_id)

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_ask_both),
            patch("castrun.engine.notify_run_needs_input", return_value=(False, "disabled")),
        ):
            m = engine.run_plan(plan, run_id="run-two")
            assert m.status == "needs_input"

            # Ambiguous task_id=None with 2 waiting tasks must raise ValueError
            with pytest.raises(ValueError, match="t1.*t2|multiple"):
                engine.reply_task("run-two", answer="Which one?")

            # Reply only to t1 -> t1 completes, t2 remains suspended in needs_input!
            out1 = engine.reply_task("run-two", "t1", answer="Answer for t1")
            assert out1["status"] == "needs_input"
            m_mid = engine.store.load_manifest("run-two")
            assert m_mid.results["t1"].status == "completed"
            assert m_mid.results["t2"].status == "needs_input"
            assert m_mid.results["t2"].pending_question is not None

            # Now only 1 waiting task remains -> task_id=None auto-selects t2!
            out2 = engine.reply_task("run-two", answer="Answer for t2")
            assert out2["task_id"] == "t2"
            assert out2["status"] == "completed"

    def test_reply_task_abort_detach_live_pid_and_pause_writes(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        engine, home, repo = _setup_engine(tmp_path)
        plan = PlanSpec(
            run_name="actions",
            tasks=[TaskSpec(id="t1", workspace=str(repo), worker="cursor", prompt="ask me")],
        )

        def _seed_waiting_run(run_id: str, *, read_only: bool = False, run_status: str = "needs_input") -> None:
            t_spec = TaskSpec(
                id="t1",
                workspace=str(repo),
                worker="cursor",
                read_only=read_only,
                allow_ask=True,
                prompt="ask me",
            )
            p_spec = PlanSpec(run_name="actions", tasks=[t_spec])
            route = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="auto",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(repo),
                primary_repo=str(repo),
                write_repos=[] if read_only else [repo.name],
            )
            m = engine.store.init_run(run_id, p_spec, [route], status=run_status)
            m.results["t1"] = TaskResult(
                task_id="t1",
                status="needs_input",
                worker="cursor",
                model="auto",
                session_id="s-1",
                pending_question=TaskQuestion(
                    ask_id="ask-1",
                    round=1,
                    question="Continue?",
                    options=[QuestionOption(id="1", label="Yes")],
                    allow_free_text=False,
                ),
                ask_count=1,
            )
            engine.store.save_task_summary(run_id, m.results["t1"])
            engine.store.save_manifest(m)

        # 1. abort=True sets cancelled, clears pending_question, updates manifest.status
        _seed_waiting_run("run-abort")
        aborted = engine.reply_task("run-abort", abort=True)
        assert aborted["ok"] is True
        assert aborted["run_id"] == "run-abort"
        assert aborted["task_id"] == "t1"
        assert aborted["action"] == "aborted"
        m_aborted = engine.store.load_manifest("run-abort")
        assert m_aborted.results["t1"].status == "cancelled"
        assert m_aborted.results["t1"].pending_question is None
        assert m_aborted.status == aborted["status"]
        assert m_aborted.status != "needs_input"

        # Replying again to a non-needs_input task raises ValueError
        with pytest.raises(ValueError):
            engine.reply_task("run-abort", "t1", option_id="1")
        with pytest.raises(ValueError):
            engine.reply_task("run-abort", option_id="1")

        # 2. pause_writes blocks writable reply with PermissionError, but allows read_only
        _seed_waiting_run("run-paused-write", read_only=False)
        _seed_waiting_run("run-paused-ro", read_only=True, run_status="running")
        engine.store.save_runner_pid("run-paused-ro", 88776)
        monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid == 88776)
        security.set_writes_paused(True, reason="maintenance", home_override=home)
        try:
            with pytest.raises(PermissionError):
                engine.reply_task("run-paused-write", "t1", option_id="1")
            ro_out = engine.reply_task("run-paused-ro", "t1", option_id="1")
            assert ro_out["action"] == "signaled_live_runner"
        finally:
            security.set_writes_paused(False, home_override=home)

        # 3. External live runner PID + manifest.status == "running" -> signaled_live_runner
        _seed_waiting_run("run-ext-live", run_status="running")
        engine.store.save_runner_pid("run-ext-live", 88776)
        sig_out = engine.reply_task("run-ext-live", "t1", option_id="1", replied_by="monitor")
        assert sig_out["action"] == "signaled_live_runner"
        pending_file = engine.store.load_pending_reply("run-ext-live", "t1")
        assert pending_file is not None
        assert pending_file["selected_option"] == "1"
        assert pending_file["replied_by"] == "monitor"

        # 4. Dead PID or self PID (when not active in-process) + detach=True -> spawned_resume_run
        _seed_waiting_run("run-detach")
        engine.store.save_runner_pid("run-detach", os.getpid())
        fake_proc = MagicMock()
        fake_proc.pid = 43210
        with patch("castrun.engine.subprocess.Popen", return_value=fake_proc) as mock_popen:
            det_out = engine.reply_task("run-detach", "t1", option_id="1", detach=True)
        assert det_out["action"] == "spawned_resume_run"
        assert det_out["pid"] == 43210
        spawned_cmd = mock_popen.call_args.args[0]
        assert spawned_cmd == [
            sys.executable,
            "-m",
            "castrun.cli",
            "resume-run",
            "run-detach",
            "--origin",
            "antigravity",
        ]

    def test_nonzero_exit_ignores_ask_and_direct_checkpoint_and_wt_skip_merge_cleanup(
        self,
        tmp_path: Path,
    ) -> None:
        engine, _, repo_a = _setup_engine(tmp_path)
        repo_b = _init_git_repo(tmp_path / "wt-app")

        plan = PlanSpec(
            run_name="edge-guards",
            tasks=[
                TaskSpec(
                    id="t-err",
                    workspace=str(repo_a),
                    worker="cursor",
                    allow_fallback=False,
                    prompt="Fails with exit 1 despite trailing ask block",
                ),
                TaskSpec(
                    id="t-direct-ask",
                    workspace=str(repo_a),
                    worker="cursor",
                    isolation="direct",
                    owned_paths=["app.py"],
                    verify_cmd=f"{sys.executable} -c 'import sys; sys.exit(1)'",
                    verify_strict=True,
                    rollback_on_verify_fail=True,
                    allow_fallback=False,
                    prompt="Direct write pauses with dirty edits and checkpoint",
                ),
                TaskSpec(
                    id="t-wt-ask",
                    workspace=str(repo_b),
                    worker="cursor",
                    isolation="worktree",
                    owned_paths=["app.py"],
                    allow_fallback=False,
                    prompt="Worktree task pauses",
                ),
            ],
        )

        # Avoid auto-upgrading t-err and t-direct-ask to worktree by making t-err read_only
        plan.tasks[0].read_only = True
        plan.tasks[0].allow_ask = True

        async def _exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            if ctx.task_id == "t-err":
                return _proc_result(
                    response_text=_ask_block("Should not trigger needs_input on exit 1"),
                    exit_code=1,
                    is_error=True,
                    error_message="Process exited with code 1",
                )
            if ctx.task_id == "t-direct-ask":
                (Path(ctx.primary_dir) / "app.py").write_text("VALUE = 'direct-draft'\n", encoding="utf-8")
                return _proc_result(
                    response_text=_ask_block("Keep direct draft?"),
                    session_id="s-direct",
                )
            (Path(ctx.primary_dir) / "app.py").write_text("VALUE = 'wt-draft'\n", encoding="utf-8")
            return _proc_result(
                response_text=_ask_block("Keep wt draft?"),
                session_id="s-wt",
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.engine.execute_process", side_effect=_exec),
            patch("castrun.engine.notify_run_needs_input", return_value=(False, "disabled")),
        ):
            m = engine.run_plan(plan, run_id="run-edges")

        assert m.status == "needs_input"
        # Non-zero exit must NOT enter needs_input
        assert m.results["t-err"].status == "failed"
        assert m.results["t-err"].pending_question is None

        # Direct task kept dirty edits + checkpoint without premature rollback
        direct_res = m.results["t-direct-ask"]
        assert direct_res.status == "needs_input"
        assert direct_res.rolled_back is False
        assert repo_a.name in direct_res.checkpoints
        assert Path(direct_res.checkpoints[repo_a.name]).is_file()
        assert (repo_a / "app.py").read_text(encoding="utf-8") == "VALUE = 'direct-draft'\n"

        # Worktree task skipped by merge_run and cleanup_run while suspended in needs_input
        wt_res = m.results["t-wt-ask"]
        wt_dir = Path(wt_res.worktrees[repo_b.name])
        assert engine.merge_run("run-edges") == []
        assert engine.cleanup_run("run-edges") == []
        assert wt_dir.is_dir()
        assert (wt_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 'wt-draft'\n"

    def test_reply_task_escalate_forwards_flag_on_resume(self, tmp_path: Path) -> None:
        engine, _, repo = _setup_engine(
            tmp_path,
            extra_cfg={
                "models": {
                    **DEFAULT_CONFIG["models"],
                    "cursor": {"fast": "cursor-fast", "strong": "cursor-strong"},
                }
            },
        )
        plan = PlanSpec(
            run_name="escalate-reply",
            tasks=[
                TaskSpec(
                    id="t1",
                    workspace=str(repo),
                    worker="cursor",
                    profile="fast",
                    allow_fallback=False,
                    prompt="Need stronger model on reply",
                )
            ],
        )
        seen_models: list[str] = []
        seen_resume_sids: list[str | None] = []

        async def _exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            seen_models.append(ctx.model)
            seen_resume_sids.append(resume_session_id)
            if len(seen_models) == 1:
                return _proc_result(response_text=_ask_block("Escalate me?"), session_id="s-esc")
            return _proc_result(
                response_text="Escalated and done",
                session_id=resume_session_id or "s-esc-2",
            )

        with (
            patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            patch("castrun.quota.is_worker_binary_available", return_value=True),
            patch("castrun.engine.execute_process", side_effect=_exec),
            patch("castrun.engine.notify_run_needs_input", return_value=(False, "disabled")),
        ):
            engine.run_plan(plan, run_id="run-esc")
            rep = engine.reply_task("run-esc", answer="Go ahead with strong model", escalate=True)

        assert rep["status"] == "completed"
        assert seen_models == ["cursor-fast", "cursor-strong"]
        assert seen_resume_sids == [None, None]

