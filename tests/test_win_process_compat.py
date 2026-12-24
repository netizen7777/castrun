"""Cross-platform process group compatibility tests (simulated Windows + CLI version)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from castrun import __version__, platform_utils
from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import _managed_dev_server, _terminate_process_group as engine_terminate_pg
from castrun.models import DevServerSpec, PlanSpec, RouteDecision, RunManifest, TaskSpec
from castrun.notify import create_cursor_acceptance_conversation
from castrun.registry import AgentEntry
from castrun.runners.acp import AcpRunner, _terminate_process_group as acp_terminate_pg
from castrun.runners.base import RunContext
from castrun.store import RunStore
from castrun.timeline import kill_run_process

_EXPECTED_ATTACHED_FLAGS = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
_EXPECTED_DETACHED_FLAGS = (
    _EXPECTED_ATTACHED_FLAGS
    | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
)


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_cli_version_flag_outputs_version_and_exits_zero(
    flag: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main([flag])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert f"castrun {__version__}" in (captured.out + captured.err)


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_cli_version_subprocess_invocation(flag: str) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else str(repo_root)
    res = subprocess.run(
        [sys.executable, "-m", "castrun.cli", flag],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert res.returncode == 0
    assert f"castrun {__version__}" in (res.stdout + res.stderr)


def test_engine_managed_dev_server_uses_creationflags_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)

    captured_kwargs: dict[str, object] = {}

    class _FakeAsyncProc:
        pid = 42424
        returncode: int | None = None

        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_eof()

        async def wait(self) -> int:
            self.returncode = 0
            return 0

    probe_calls = {"n": 0}

    def _fake_probe(_url: str, _timeout: float = 2.0) -> bool:
        probe_calls["n"] += 1
        # First call checks if an external server is already running (False),
        # second call inside readiness loop returns True.
        return probe_calls["n"] >= 2

    terminate_mock = AsyncMock()
    monkeypatch.setattr(platform_utils, "terminate_async_process_group", terminate_mock)

    spec = DevServerSpec(
        start_cmd="echo ready",
        ready_url="http://127.0.0.1:59999",
        ready_timeout_seconds=5,
    )

    async def _run() -> _FakeAsyncProc:
        fake_proc = _FakeAsyncProc()

        async def _fake_create_shell(cmd: str, **kwargs: object) -> _FakeAsyncProc:
            captured_kwargs.update(kwargs)
            return fake_proc

        with (
            patch("castrun.engine.probe_http_ready", side_effect=_fake_probe),
            patch("castrun.engine.asyncio.create_subprocess_shell", side_effect=_fake_create_shell),
        ):
            async with _managed_dev_server(spec, tmp_path, tmp_path / "task") as info:
                assert info["reused"] is False
        return fake_proc

    fake_proc = asyncio.run(_run())

    assert "start_new_session" not in captured_kwargs
    assert captured_kwargs.get("creationflags") == _EXPECTED_ATTACHED_FLAGS
    terminate_mock.assert_awaited_once()
    assert terminate_mock.await_args is not None
    assert terminate_mock.await_args.args[0] is fake_proc


def test_engine_terminate_process_group_delegates_to_platform_utils(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_term = AsyncMock()
    monkeypatch.setattr(platform_utils, "terminate_async_process_group", mock_term)
    fake_proc = MagicMock()
    asyncio.run(engine_terminate_pg(fake_proc, grace_seconds=1.5))
    mock_term.assert_awaited_once_with(fake_proc, grace_seconds=1.5)


def test_cli_run_and_resume_detach_use_creationflags_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)

    home = tmp_path / ".castrun"
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)

    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        json.dumps(
            {
                "run_name": "win-detach",
                "tasks": [{"id": "t1", "workspace": str(repo), "worker": "cursor", "prompt": "noop"}],
            }
        ),
        encoding="utf-8",
    )

    fake_proc = MagicMock()
    fake_proc.pid = 5151
    fake_proc.poll.return_value = None

    captured_calls: list[dict[str, object]] = []
    real_popen = subprocess.Popen

    def _fake_popen(cmd: object, *args: object, **kwargs: object) -> object:
        if isinstance(cmd, list) and "--detached-child" in cmd:
            captured_calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
            return fake_proc
        return real_popen(cmd, *args, **kwargs)  # type: ignore[arg-type]

    env_patch = {
        "CASTRUN_HOME": str(home),
        "CASTRUN_SUBAGENT": "0",
        "CASTRUN_WORKER": "0",
    }

    with (
        patch.dict(os.environ, env_patch, clear=False),
        patch("castrun.cli.subprocess.Popen", side_effect=_fake_popen),
        patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
        patch("castrun.cli.time.sleep"),
    ):
        rc_run = cli_main(["run", str(plan_file), "--detach", "--run-id", "win-det-1", "--origin", "cursor"])
        assert rc_run == 0, capsys.readouterr()

        rc_resume = cli_main(["resume-run", "win-det-1", "--detach", "--origin", "cursor"])
        assert rc_resume == 0, capsys.readouterr()

    assert len(captured_calls) == 2
    for call in captured_calls:
        kwargs = call["kwargs"]
        assert isinstance(kwargs, dict)
        assert "start_new_session" not in kwargs
        assert kwargs.get("creationflags") == _EXPECTED_DETACHED_FLAGS


def test_notify_cursor_acceptance_uses_creationflags_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)

    home = tmp_path / ".castrun"
    store = RunStore(home_override=home, origin="cursor")
    manifest = RunManifest(
        run_id="win-notify-1",
        run_name="win-notify",
        status="completed",
        created_at="2026-12-21T00:00:00Z",
        updated_at="2026-12-21T00:00:01Z",
        plan=PlanSpec(run_name="win-notify", tasks=[]),
        origin="cursor",
    )
    chat_id = "4d13ac0e-f3ae-41a3-9ecf-6fbe51eff75b"
    created = subprocess.CompletedProcess(["agent", "create-chat"], 0, stdout=f"{chat_id}\n", stderr="")

    with (
        patch.dict(os.environ, {}, clear=False),
        patch("castrun.notify.subprocess.run", return_value=created),
        patch("castrun.notify.subprocess.Popen") as mock_popen,
    ):
        os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
        cid, err = create_cursor_acceptance_conversation(manifest, "请验收", store)

    assert cid == chat_id
    assert err is None
    assert mock_popen.called
    kwargs = mock_popen.call_args.kwargs
    assert "start_new_session" not in kwargs
    assert kwargs.get("creationflags") == _EXPECTED_DETACHED_FLAGS


def test_acp_runner_uses_creationflags_and_delegates_termination_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)

    captured_kwargs: dict[str, object] = {}

    class _FakePopen:
        pid = 6161
        returncode = 1

        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")

        def poll(self) -> int:
            return 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

    fake_proc = _FakePopen()

    def _fake_popen(argv: list[str], **kwargs: object) -> _FakePopen:
        captured_kwargs.update(kwargs)
        return fake_proc

    term_mock = MagicMock()
    monkeypatch.setattr(platform_utils, "terminate_popen_group", term_mock)

    entry = AgentEntry(
        id="mock-win-acp",
        name="Mock Win ACP",
        transport="acp",
        command=["fake-acp-cli"],
        binary="fake-acp-cli",
    )
    runner = AcpRunner(entry)
    ctx = RunContext(
        task_id="t-win",
        prompt="hello",
        primary_dir=str(tmp_path),
        model="auto",
        timeout_seconds=10,
    )

    with patch("castrun.runners.acp.subprocess.Popen", side_effect=_fake_popen):
        res = runner._execute_sync(
            ctx,
            tmp_path / "events.jsonl",
            tmp_path / "stderr.log",
        )

    assert res.is_error is True  # immediate EOF on fake stdout
    assert "start_new_session" not in captured_kwargs
    assert captured_kwargs.get("creationflags") == _EXPECTED_ATTACHED_FLAGS
    assert term_mock.called

    # Direct delegation check on exported helper
    term_mock.reset_mock()
    direct_proc = SimpleNamespace(pid=7171)
    acp_terminate_pg(direct_proc, grace_seconds=2.5)  # type: ignore[arg-type]
    term_mock.assert_called_once_with(direct_proc, grace_seconds=2.5)


def test_timeline_kill_run_process_uses_terminate_pid_tree_without_posix_pgid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)

    home = tmp_path / ".castrun"
    store = RunStore(home_override=home, origin="cursor")
    plan = PlanSpec(
        run_name="win-stop",
        tasks=[TaskSpec(id="t1", prompt="work", workspace=str(tmp_path))],
    )
    route = RouteDecision(
        task_id="t1",
        track="personal",
        worker="cursor",
        model="auto",
        agy_pool=None,
        isolation="direct",
        reason="test",
        workspace_path=str(tmp_path),
        primary_repo=str(tmp_path),
    )
    store.init_run("run-win-stop", plan, [route], status="running", origin="cursor")
    store.save_runner_pid("run-win-stop", 8888)

    def _forbid_posix(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("POSIX getpgid/killpg must not be called on Windows")

    monkeypatch.setattr(os, "getpgid", _forbid_posix, raising=False)
    monkeypatch.setattr(os, "killpg", _forbid_posix, raising=False)
    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid == 8888)

    term_calls: list[tuple[int, bool]] = []

    def _fake_terminate(pid: int, *, force: bool = False) -> bool:
        term_calls.append((pid, force))
        return True

    monkeypatch.setattr(platform_utils, "terminate_pid_tree", _fake_terminate)

    res = kill_run_process("run-win-stop", home_override=home, origin="cursor")
    assert res == {
        "run_id": "run-win-stop",
        "killed": True,
        "pid": 8888,
        "status": "failed",
    }
    assert term_calls == [(8888, False)]

    manifest = store.load_manifest("run-win-stop")
    assert manifest.status == "failed"
    assert manifest.results["t1"].status == "failed"
    assert manifest.results["t1"].error == "Stopped by user"


def test_timeline_kill_run_process_returns_failure_when_terminate_returns_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)

    home = tmp_path / ".castrun"
    store = RunStore(home_override=home, origin="cursor")
    plan = PlanSpec(
        run_name="win-stop-fail",
        tasks=[TaskSpec(id="t1", prompt="work", workspace=str(tmp_path))],
    )
    store.init_run("run-win-fail", plan, [], status="running", origin="cursor")
    store.save_runner_pid("run-win-fail", 9999)

    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid == 9999)
    monkeypatch.setattr(platform_utils, "terminate_pid_tree", lambda pid, *, force=False: False)

    res = kill_run_process("run-win-fail", home_override=home, origin="cursor")
    assert res["run_id"] == "run-win-fail"
    assert res["killed"] is False
    assert res["status"] == "running"
    assert "reason" in res and res["reason"]
