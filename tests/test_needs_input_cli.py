"""Unit tests for Phase 3 needs_input CLI support and SKILL.md anti-proxy-answer discipline."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from castrun.cli import SUBAGENT_BLOCK_EXIT_CODE, build_handoff, main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.i18n import set_runtime_lang
from castrun.models import (
    PlanSpec,
    QuestionOption,
    RouteDecision,
    TaskQuestion,
    TaskResult,
    TaskSpec,
)
from castrun.security import set_writes_paused
from castrun.store import RunStore

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_MD = REPO_ROOT / "skills" / "castrun" / "SKILL.md"


def _make_route(
    task_id: str,
    workspace: str,
    worker: str = "cursor",
    model: str = "auto",
) -> RouteDecision:
    return RouteDecision(
        task_id=task_id,
        track="personal",
        worker=worker,
        model=model,
        agy_pool=None,
        isolation="direct",
        reason="test",
        workspace_path=workspace,
        primary_repo=workspace,
        write_repos=["sample-app"],
    )


def _make_question(
    *,
    ask_id: str = "ask-1",
    round_num: int = 1,
    question: str = "Which auth strategy should we use?",
    context: str = "Found both JWT and cookie session middleware in sample-app.",
    options: list[QuestionOption] | None = None,
    allow_free_text: bool = True,
) -> TaskQuestion:
    return TaskQuestion(
        ask_id=ask_id,
        round=round_num,
        question=question,
        context=context,
        options=options
        if options is not None
        else [
            QuestionOption(id="1", label="JWT bearer", recommended=True),
            QuestionOption(id="2", label="Cookie session", recommended=False),
        ],
        allow_free_text=allow_free_text,
        asked_at="2026-12-27T10:00:00Z",
    )


def _seed_needs_input_run(
    home: Path,
    workspace: Path,
    *,
    run_id: str = "run-ask-cli-1",
    run_name: str = "auth-migration",
    origin: str = "antigravity",
    task_ids: list[str] | None = None,
    question: TaskQuestion | None = None,
    runner_pid: int | None = None,
    read_only: bool = False,
) -> RunStore:
    save_config(DEFAULT_CONFIG, home_override=home)
    store = RunStore(home_override=home, origin=origin)
    waiting_ids = task_ids or ["t1"]
    tasks = [
        TaskSpec(
            id=tid,
            prompt=f"implement {tid}",
            workspace=str(workspace),
            write_repos=[] if read_only else ["sample-app"],
            read_only=read_only,
            allow_ask=True,
            max_asks=3,
        )
        for tid in waiting_ids
    ]
    routes = [_make_route(tid, str(workspace)) for tid in waiting_ids]
    plan = PlanSpec(run_name=run_name, tasks=tasks)
    manifest = store.init_run(run_id, plan, routes, status="needs_input", origin=origin)

    for idx, tid in enumerate(waiting_ids, start=1):
        if idx == 1:
            q = question if question is not None else _make_question()
        else:
            q = _make_question(
                ask_id=f"ask-{idx}",
                round_num=1,
                question=f"Need decision for {tid}?",
                context=f"Context for {tid}",
            )
        manifest.results[tid] = TaskResult(
            task_id=tid,
            status="needs_input",
            worker="cursor",
            model="auto",
            session_id=f"sess-{tid}",
            duration_seconds=3.5,
            pending_question=q,
            ask_history=[],
            ask_count=1,
        )
        store.save_task_status(
            run_id,
            tid,
            {
                "task_id": tid,
                "status": "needs_input",
                "worker": "cursor",
                "model": "auto",
                "started_at": time.time() - 5,
                "updated_at": time.time(),
                "pending_question": q.to_dict(),
                "ask_count": 1,
            },
        )
    store.save_manifest(manifest)
    if runner_pid is not None:
        store.save_runner_pid(run_id, runner_pid)
    return store


def _run_cli(argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    clean_env = os.environ.copy()
    for guard_key in ("CASTRUN_SUBAGENT", "CASTRUN_WORKER", "CASTRUN_WORKER_TASK_ID"):
        clean_env.pop(guard_key, None)
    if env:
        clean_env.update(env)
    with patch.dict(os.environ, clean_env, clear=True):
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli_main(argv)
    return rc, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# 1. castrun reply
# ---------------------------------------------------------------------------


def test_cli_reply_full_positional_args_and_text_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    _seed_needs_input_run(home, ws, run_id="run-r1")
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    captured: dict[str, Any] = {}

    def _fake_reply(self: DispatcherEngine, run_id: str, task_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        captured["run_id"] = run_id
        captured["task_id"] = task_id
        captured.update(kwargs)
        return {
            "ok": True,
            "run_id": run_id,
            "task_id": task_id or "t1",
            "action": "resumed_run",
            "status": "completed",
            "answer": kwargs.get("answer"),
            "selected_option": kwargs.get("option_id"),
        }

    with patch.object(DispatcherEngine, "reply_task", _fake_reply):
        rc, out, err = _run_cli(
            ["reply", "run-r1", "t1", "Use JWT bearer", "--origin", "antigravity", "--lang", "en"]
        )

    assert rc == 0, err
    assert captured["run_id"] == "run-r1"
    assert captured["task_id"] == "t1"
    assert captured["answer"] == "Use JWT bearer"
    assert captured["option_id"] is None
    assert captured["abort"] is False
    assert captured["escalate"] is False
    assert captured["detach"] is False
    assert "run-r1" in out
    assert "t1" in out
    assert "completed" in out
    out.encode("cp1252")


def test_cli_reply_omitted_task_id_disambiguates_single_needs_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    _seed_needs_input_run(home, ws, run_id="run-omit-1")
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    captured: dict[str, Any] = {}

    def _fake_reply(self: DispatcherEngine, run_id: str, task_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        captured["run_id"] = run_id
        captured["task_id"] = task_id
        captured.update(kwargs)
        return {
            "ok": True,
            "run_id": run_id,
            "task_id": task_id,
            "action": "signaled_live_runner",
            "status": "needs_input",
            "pid": 12345,
        }

    with patch.object(DispatcherEngine, "reply_task", _fake_reply):
        rc, out, err = _run_cli(
            ["reply", "run-omit-1", "Use stateless JWT", "--origin", "antigravity", "--lang", "en"]
        )

    assert rc == 0, err
    assert captured["task_id"] == "t1"
    assert captured["answer"] == "Use stateless JWT"
    assert "run-omit-1" in out
    assert "t1" in out
    out.encode("cp1252")


def test_cli_reply_single_positional_matching_task_id_is_not_treated_as_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    _seed_needs_input_run(home, ws, run_id="run-match-tid")
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    # Passing only `t1` (which matches the waiting task_id) without answer/option/abort must fail with exit 1.
    rc, _out, err = _run_cli(
        ["reply", "run-match-tid", "t1", "--origin", "antigravity", "--lang", "en"]
    )
    assert rc == 1
    assert err.strip()


def test_cli_reply_option_escalate_abort_detach_and_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    _seed_needs_input_run(home, ws, run_id="run-opts")
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    calls: list[dict[str, Any]] = []

    def _fake_reply(self: DispatcherEngine, run_id: str, task_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        calls.append({"run_id": run_id, "task_id": task_id, **kwargs})
        if kwargs.get("abort"):
            return {
                "ok": True,
                "run_id": run_id,
                "task_id": task_id or "t1",
                "action": "aborted",
                "status": "completed_with_errors",
            }
        if kwargs.get("detach"):
            return {
                "ok": True,
                "run_id": run_id,
                "task_id": task_id or "t1",
                "action": "spawned_resume_run",
                "status": "needs_input",
                "pid": 43210,
            }
        return {
            "ok": True,
            "run_id": run_id,
            "task_id": task_id or "t1",
            "action": "resumed_run",
            "status": "completed",
            "selected_option": kwargs.get("option_id"),
        }

    with patch.object(DispatcherEngine, "reply_task", _fake_reply):
        # 1) --option + --escalate + --json (omitted task_id)
        rc1, out1, err1 = _run_cli(
            [
                "reply",
                "run-opts",
                "--option",
                "1",
                "--escalate",
                "--json",
                "--origin",
                "antigravity",
                "--lang",
                "en",
            ]
        )
        assert rc1 == 0, err1
        data1 = json.loads(out1)
        assert data1["ok"] is True
        assert data1["selected_option"] == "1"
        assert calls[-1]["task_id"] is None
        assert calls[-1]["option_id"] == "1"
        assert calls[-1]["escalate"] is True

        # 2) --detach text output includes PID
        rc2, out2, err2 = _run_cli(
            [
                "reply",
                "run-opts",
                "t1",
                "--option",
                "1",
                "--detach",
                "--origin",
                "antigravity",
                "--lang",
                "en",
            ]
        )
        assert rc2 == 0, err2
        assert "43210" in out2
        assert calls[-1]["detach"] is True
        out2.encode("cp1252")

        # 3) --abort text output
        rc3, out3, err3 = _run_cli(
            [
                "reply",
                "run-opts",
                "--abort",
                "--origin",
                "antigravity",
                "--lang",
                "en",
            ]
        )
        assert rc3 == 0, err3
        assert "Aborted" in out3
        assert calls[-1]["abort"] is True
        out3.encode("cp1252")

        # 4) --answer flag works for copyable hint command
        rc4, _out4, err4 = _run_cli(
            [
                "reply",
                "run-opts",
                "t1",
                "--answer",
                "Use option 1 with refresh token",
                "--origin",
                "antigravity",
                "--lang",
                "en",
            ]
        )
        assert rc4 == 0, err4
        assert calls[-1]["task_id"] == "t1"
        assert calls[-1]["answer"] == "Use option 1 with refresh token"


def test_cli_reply_blocked_when_writes_paused_returns_exit_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    _seed_needs_input_run(home, ws, run_id="run-paused", read_only=False)
    set_writes_paused(True, reason="maintenance window", home_override=home)
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    rc, _out, err = _run_cli(
        ["reply", "run-paused", "t1", "--option", "1", "--origin", "antigravity", "--lang", "en"]
    )
    assert rc == 1
    assert "maintenance window" in err or "paused" in err.lower()


def test_cli_reply_missing_run_returns_exit_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    save_config(DEFAULT_CONFIG, home_override=home)
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    rc, _out, err = _run_cli(
        ["reply", "run-does-not-exist", "t1", "--option", "1", "--origin", "antigravity", "--lang", "en"]
    )
    assert rc == 1
    assert err.strip()


def test_cli_reply_blocked_in_subagent_recursion_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CASTRUN_HOME", str(home))
    rc, _out, err = _run_cli(
        ["reply", "run-any", "t1", "hi", "--origin", "antigravity", "--lang", "en"],
        env={"CASTRUN_SUBAGENT": "1", "CASTRUN_WORKER_TASK_ID": "t1"},
    )
    assert rc == SUBAGENT_BLOCK_EXIT_CODE
    assert "reply" in err


# ---------------------------------------------------------------------------
# 2. castrun watch
# ---------------------------------------------------------------------------


def test_cli_watch_exits_immediately_with_code_2_on_needs_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    _seed_needs_input_run(home, ws, run_id="run-watch-ask", runner_pid=999999)
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    with (
        patch("castrun.cli.time.sleep", side_effect=AssertionError("watch must exit immediately on needs_input")),
        patch("castrun.cli._is_pid_alive", return_value=False),
    ):
        rc, out, err = _run_cli(
            ["watch", "run-watch-ask", "--interval", "5", "--origin", "antigravity", "--lang", "en"]
        )

    assert rc == 2, f"expected exit code 2, got {rc}; stderr={err}"
    assert "[NEEDS_INPUT]" in out
    assert "Which auth strategy should we use?" in out
    assert "JWT bearer" in out
    assert "(Recommended)" in out
    assert "Cookie session" in out
    assert "castrun reply run-watch-ask t1" in out
    out.encode("cp1252")


# ---------------------------------------------------------------------------
# 3. castrun status / inspect / handoff + cp1252 safety
# ---------------------------------------------------------------------------


def test_cli_status_inspect_handoff_render_needs_input_and_cp1252_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    _seed_needs_input_run(home, ws, run_id="run-display-ask", runner_pid=999999)
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    with patch("castrun.cli._is_pid_alive", return_value=False):
        # English outputs must be strictly cp1252-encodable
        rc_s, out_s, err_s = _run_cli(
            ["status", "run-display-ask", "--origin", "antigravity", "--lang", "en"]
        )
        assert rc_s == 0, err_s
        assert "[NEEDS_INPUT]" in out_s
        assert "Which auth strategy should we use?" in out_s
        assert "Found both JWT and cookie session middleware in sample-app." in out_s
        assert "[1] JWT bearer (Recommended)" in out_s
        assert "[2] Cookie session" in out_s
        assert "castrun reply run-display-ask t1" in out_s
        # Must not misreport normal needs_input pause as abnormal runner crash
        assert "exited before reaching a terminal state" not in out_s
        out_s.encode("cp1252")

        # status --json includes pending_question in live_tasks
        rc_sj, out_sj, err_sj = _run_cli(
            ["status", "run-display-ask", "--json", "--origin", "antigravity", "--lang", "en"]
        )
        assert rc_sj == 0, err_sj
        status_data = json.loads(out_sj)
        assert status_data["live_tasks"][0]["pending_question"]["question"] == "Which auth strategy should we use?"

    # inspect (en)
    rc_i, out_i, err_i = _run_cli(
        ["inspect", "run-display-ask", "--origin", "antigravity", "--lang", "en"]
    )
    assert rc_i == 0, err_i
    assert "[NEEDS_INPUT]" in out_i
    assert "Which auth strategy should we use?" in out_i
    assert "Found both JWT and cookie session middleware in sample-app." in out_i
    assert "[1] JWT bearer (Recommended)" in out_i
    assert "castrun reply run-display-ask t1" in out_i
    out_i.encode("cp1252")

    # handoff (en)
    rc_h, out_h, err_h = _run_cli(
        ["handoff", "run-display-ask", "--origin", "antigravity", "--lang", "en"]
    )
    assert rc_h == 0, err_h
    assert "[NEEDS_INPUT]" in out_h
    assert "Which auth strategy should we use?" in out_h
    assert "Found both JWT and cookie session middleware in sample-app." in out_h
    assert "[1] JWT bearer (Recommended)" in out_h
    assert "castrun reply run-display-ask t1" in out_h
    out_h.encode("cp1252")

    # zh-CN rendering works and survives cp1252 stream with errors='replace'
    set_runtime_lang("zh-CN")
    try:
        handoff_zh = build_handoff("run-display-ask", home_override=home, origin="antigravity")
        assert "[NEEDS_INPUT]" in handoff_zh
        assert "（推荐）" in handoff_zh
        assert "castrun reply run-display-ask t1" in handoff_zh
        buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="replace")
        buf.write(handoff_zh)
        buf.flush()
    finally:
        set_runtime_lang(None)

    # Real subprocess smoke test under PYTHONIOENCODING=cp1252
    env = os.environ.copy()
    env["CASTRUN_HOME"] = str(home)
    env["PYTHONIOENCODING"] = "cp1252"
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "castrun.cli",
            "status",
            "run-display-ask",
            "--origin",
            "antigravity",
            "--lang",
            "zh-CN",
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[NEEDS_INPUT]" in proc.stdout


# ---------------------------------------------------------------------------
# 4. castrun cast --allow-ask
# ---------------------------------------------------------------------------


def test_cli_cast_passes_allow_ask_flag(tmp_path: Path) -> None:
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    captured_calls: list[dict[str, Any]] = []

    def _fake_run_cast(scene: str, workspace: str, task: str | None = None, **kwargs: Any) -> dict[str, Any]:
        captured_calls.append({"scene": scene, "workspace": workspace, "task": task, **kwargs})
        payload: dict[str, Any] = {
            "run_id": "cast-plan-1",
            "mode": "cast",
            "scene": scene,
            "task_id": scene,
            "round": 1,
            "max_rounds": 3,
            "status": "needs_input" if kwargs.get("allow_ask") else "completed",
            "worker": "cursor",
            "model": "auto",
            "duration_seconds": 1.2,
            "response": "advisor output",
            "origin": kwargs.get("origin") or "antigravity",
        }
        if kwargs.get("allow_ask"):
            payload["pending_question"] = _make_question().to_dict()
        return payload

    with patch("castrun.cli.run_cast", side_effect=_fake_run_cast):
        rc_default, _out_default, err_default = _run_cli(
            ["cast", "plan", str(ws), "design api", "--origin", "antigravity", "--lang", "en"]
        )
        assert rc_default == 0, err_default
        assert captured_calls[-1]["allow_ask"] is False

        rc_ask, out_ask, err_ask = _run_cli(
            [
                "cast",
                "plan",
                str(ws),
                "design api",
                "--allow-ask",
                "--origin",
                "antigravity",
                "--lang",
                "en",
            ]
        )
        assert rc_ask == 0, err_ask
        assert captured_calls[-1]["allow_ask"] is True
        assert "[NEEDS_INPUT]" in out_ask
        assert "castrun reply cast-plan-1 plan" in out_ask
        out_ask.encode("cp1252")


# ---------------------------------------------------------------------------
# 5. skills/castrun/SKILL.md anti-proxy-answer discipline
# ---------------------------------------------------------------------------


def test_skill_md_enforces_no_proxy_answer_discipline_within_limits() -> None:
    raw = SKILL_MD.read_bytes()
    text = raw.decode("utf-8")
    lines = text.splitlines()

    assert len(lines) <= 60, f"SKILL.md exceeded 60 lines: {len(lines)}"
    assert len(raw) <= 2560, f"SKILL.md exceeded 2560 bytes: {len(raw)}"
    assert "needs_input" in text
    assert "pending_question" in text
    assert "reply_task" in text
    assert "castrun reply" in text
    assert "禁止代答" in text or "严禁" in text
