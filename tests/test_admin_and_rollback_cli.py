"""Tests for timeline checkpoints/locks, MCP redaction & control tools, loopback Admin/SSE server, and CLI."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from starlette.testclient import TestClient

from castrun import admin_server, security
from castrun.checkpoint import create_git_checkpoint
from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.models import PlanSpec, RouteDecision, TaskResult, TaskSpec
from castrun.store import RunStore
from castrun.timeline import get_active_resource_locks, get_run_live_detail


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_git_repo(repo: Path, files: dict[str, str] | None = None) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    for rel, content in (files or {"app.py": "VALUE = 1\n"}).items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _setup_run_with_checkpoint(
    root: Path,
    *,
    run_id: str = "run-ckpt-1",
    task_id: str = "t1",
    repo_name: str = "demo-repo",
    origin: str = "antigravity",
    dirty_before: bool = False,
) -> tuple[Path, Path, dict[str, object]]:
    home = root / ".castrun"
    save_config(DEFAULT_CONFIG, home_override=home)
    repo = root / repo_name
    _init_git_repo(repo, {"app.py": "VALUE = 1\n"})
    if dirty_before:
        (repo / "notes.txt").write_text("untracked-before\n", encoding="utf-8")

    store = RunStore(home_override=home, origin=origin)
    ckpt_dir = store.run_dir(run_id) / "checkpoints" / task_id
    meta = create_git_checkpoint(repo, ckpt_dir, repo_name=repo_name)

    # Simulate worker edits after checkpoint
    (repo / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
    (repo / "extra_by_worker.txt").write_text("temp\n", encoding="utf-8")

    plan = PlanSpec(
        run_name="ckpt-demo",
        tasks=[
            TaskSpec(
                id=task_id,
                prompt="edit app.py",
                workspace=str(repo),
                write_repos=[repo_name],
                resource_locks=["repo-write"],
            )
        ],
    )
    route = RouteDecision(
        task_id=task_id,
        track="personal",
        worker="antigravity",
        model="gemini-flash",
        agy_pool="Gemini Models",
        isolation="direct",
        reason="test",
        workspace_path=str(repo),
        primary_repo=str(repo),
        write_repos=[repo_name],
    )
    manifest = store.init_run(run_id, plan, [route], status="completed", origin=origin)
    manifest.results[task_id] = TaskResult(
        task_id=task_id,
        status="completed",
        worker="antigravity",
        model="gemini-flash",
        duration_seconds=1.5,
        changed_files={repo_name: ["app.py"]},
        checkpoints={repo_name: str(meta["checkpoint_path"])},
        rolled_back=False,
    )
    store.save_manifest(manifest)
    return home, repo, meta


class TestTimelineCheckpointsAndLocks(unittest.TestCase):
    def test_live_detail_exposes_checkpoint_summaries_and_rolled_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, _repo, meta = _setup_run_with_checkpoint(root, dirty_before=True)

            detail = get_run_live_detail("run-ckpt-1", home_override=home, origin="antigravity")
            task_info = detail["tasks"][0]
            self.assertFalse(task_info["rolled_back"])
            self.assertEqual(len(task_info["checkpoints"]), 1)
            summary = task_info["checkpoints"][0]
            self.assertEqual(summary["repo"], "demo-repo")
            self.assertEqual(summary["created_at"], meta["created_at"])
            self.assertTrue(summary["was_dirty"])
            self.assertEqual(detail["active_resource_locks"], [])

    def test_get_active_resource_locks_aggregates_only_running_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            store = RunStore(home_override=home, origin="antigravity")

            plan = PlanSpec(
                run_name="locks-run",
                tasks=[
                    TaskSpec(id="t-run", prompt="a", workspace=str(root), resource_locks=["git", "browser"]),
                    TaskSpec(id="t-wait", prompt="b", workspace=str(root), resource_locks=["db-migrate"]),
                    TaskSpec(id="t-done", prompt="c", workspace=str(root), resource_locks=["old-lock"]),
                ],
            )
            routes = [
                RouteDecision(
                    task_id=tid,
                    track="personal",
                    worker="codebuddy",
                    model="fast-model",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(root),
                    primary_repo=str(root),
                )
                for tid in ("t-run", "t-wait", "t-done")
            ]
            manifest = store.init_run("run-active-locks", plan, routes, status="running", origin="antigravity")
            manifest.results["t-done"] = TaskResult(
                task_id="t-done",
                status="completed",
                worker="codebuddy",
                model="fast-model",
            )
            store.save_manifest(manifest)
            store.save_task_status(
                "run-active-locks",
                "t-run",
                {"status": "running", "worker": "codebuddy", "model": "fast-model", "started_at": time.time() - 3},
            )
            store.save_task_status(
                "run-active-locks",
                "t-wait",
                {"status": "pending", "worker": "codebuddy", "model": "fast-model"},
            )

            # A dead runner PID run should be ignored
            dead_plan = PlanSpec(
                run_name="dead-run",
                tasks=[TaskSpec(id="t-dead", prompt="x", workspace=str(root), resource_locks=["ghost-lock"])],
            )
            store.init_run("run-dead", dead_plan, [routes[0]], status="running", origin="antigravity")
            store.save_task_status("run-dead", "t-dead", {"status": "running"})
            store.save_runner_pid("run-dead", 99999999)

            locks = get_active_resource_locks(home_override=home, origin="antigravity")
            self.assertEqual([item["lock"] for item in locks], ["browser", "git"])
            self.assertTrue(all(item["run_id"] == "run-active-locks" for item in locks))
            self.assertTrue(all(item["task_id"] == "t-run" for item in locks))

            detail = get_run_live_detail("run-active-locks", home_override=home, origin="antigravity")
            self.assertEqual(detail["active_resource_locks"], ["browser", "git"])


class TestMcpRedactionAndControlTools(unittest.TestCase):
    def test_mcp_inspect_and_task_diff_redact_secrets_and_new_app_tools_work(self) -> None:
        import mcp.types as types
        from castrun.mcp_server import build_mcp_server

        secret_openai = "sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz123456"
        secret_bearer = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        secret_db_url = "postgres://admin:SuperSecretPass99@db.internal:5432/prod"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, repo, _meta = _setup_run_with_checkpoint(root, origin="antigravity")
            store = RunStore(home_override=home, origin="antigravity")

            # Inject sensitive strings into manifest result, diff.patch, stderr.log, and prompt.md
            manifest = store.load_manifest("run-ckpt-1")
            manifest.results["t1"].response_summary = f"used key {secret_openai} and {secret_db_url}"
            manifest.results["t1"].verify_output = f"Authorization: {secret_bearer}"
            store.save_manifest(manifest)

            store.save_task_diff(
                "run-ckpt-1",
                "t1",
                f"diff --git a/.env b/.env\n+OPENAI_API_KEY={secret_openai}\n+DB={secret_db_url}\n",
            )
            store.save_task_prompt("run-ckpt-1", "t1", f"Check header Authorization: {secret_bearer}")
            (store.task_dir("run-ckpt-1", "t1") / "stderr.log").write_text(
                f"leaked token {secret_openai}\n",
                encoding="utf-8",
            )

            server = build_mcp_server(home_override=home, origin="antigravity")
            list_handler = server._request_handlers["tools/list"].handler
            call_handler = server._request_handlers["tools/call"].handler

            listed = asyncio.run(list_handler(SimpleNamespace(), types.ListToolsRequest()))
            tools_by_name = {t.name: t for t in listed.tools}
            for new_tool in ("app_get_control_state", "app_set_pause_writes", "app_rollback_run"):
                self.assertIn(new_tool, tools_by_name)
                self.assertEqual(tools_by_name[new_tool].meta["ui"]["visibility"], ["app"])

            # 1. inspect_run redacts both text and structuredContent
            insp = asyncio.run(
                call_handler(
                    SimpleNamespace(),
                    types.CallToolRequestParams(name="inspect_run", arguments={"run_id": "run-ckpt-1"}),
                )
            )
            self.assertFalse(insp.is_error)
            insp_text = insp.content[0].text
            insp_json = json.dumps(insp.structured_content, ensure_ascii=False)
            for leaked in (secret_openai, "SuperSecretPass99", "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"):
                self.assertNotIn(leaked, insp_text)
                self.assertNotIn(leaked, insp_json)
            self.assertIn("[REDACTED", insp_text)

            # 2. app_get_task_diff redacts both text and structuredContent
            diff_res = asyncio.run(
                call_handler(
                    SimpleNamespace(),
                    types.CallToolRequestParams(
                        name="app_get_task_diff",
                        arguments={"run_id": "run-ckpt-1", "task_id": "t1"},
                    ),
                )
            )
            self.assertFalse(diff_res.is_error)
            diff_json = json.dumps(diff_res.structured_content, ensure_ascii=False)
            for leaked in (secret_openai, "SuperSecretPass99", "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"):
                self.assertNotIn(leaked, diff_json)
            self.assertIn("[REDACTED", diff_json)

            # 3. app_set_pause_writes & app_get_control_state
            set_res = asyncio.run(
                call_handler(
                    SimpleNamespace(),
                    types.CallToolRequestParams(
                        name="app_set_pause_writes",
                        arguments={"paused": True, "reason": "emergency"},
                    ),
                )
            )
            self.assertFalse(set_res.is_error)
            self.assertTrue(set_res.structured_content["paused"])
            self.assertTrue(security.is_writes_paused(home))

            ctrl_res = asyncio.run(
                call_handler(
                    SimpleNamespace(),
                    types.CallToolRequestParams(name="app_get_control_state", arguments={}),
                )
            )
            self.assertFalse(ctrl_res.is_error)
            self.assertTrue(ctrl_res.structured_content["pause_writes"]["paused"])
            self.assertEqual(ctrl_res.structured_content["pause_writes"]["reason"], "emergency")
            self.assertIsInstance(ctrl_res.structured_content["active_locks"], list)

            # Non-boolean paused rejected
            bad_pause = asyncio.run(
                call_handler(
                    SimpleNamespace(),
                    types.CallToolRequestParams(name="app_set_pause_writes", arguments={"paused": "yes"}),
                )
            )
            self.assertTrue(bad_pause.is_error)

            # 4. app_rollback_run restores git repo and updates rolled_back
            rb_res = asyncio.run(
                call_handler(
                    SimpleNamespace(),
                    types.CallToolRequestParams(
                        name="app_rollback_run",
                        arguments={"run_id": "run-ckpt-1", "task_id": "t1", "repo": "demo-repo"},
                    ),
                )
            )
            self.assertFalse(rb_res.is_error)
            self.assertTrue(rb_res.structured_content["ok"])
            self.assertEqual(rb_res.structured_content["rolled_back_count"], 1)
            self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "VALUE = 1\n")
            self.assertFalse((repo / "extra_by_worker.txt").exists())

            detail_after = get_run_live_detail("run-ckpt-1", home_override=home, origin="antigravity")
            self.assertTrue(detail_after["tasks"][0]["rolled_back"])


class TestAdminServerSecurityAndEndpoints(unittest.TestCase):
    def test_run_admin_server_rejects_non_loopback_host(self) -> None:
        with self.assertRaises(ValueError):
            admin_server.run_admin_server(host="0.0.0.0", port=28891)
        with self.assertRaises(ValueError):
            admin_server.run_admin_server(host="192.168.1.10", port=28891)

    def test_host_origin_csrf_guards_and_full_api_lifecycle(self) -> None:
        secret_key = "sk-ant-api03-SecretTestTokenValue1234567890"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, repo, _meta = _setup_run_with_checkpoint(root, origin="antigravity")
            store = RunStore(home_override=home, origin="antigravity")
            store.save_task_diff("run-ckpt-1", "t1", f"+ANTHROPIC_API_KEY={secret_key}\n")

            # Also create a queued run to test POST /api/runs/{run_id}/kill
            q_plan = PlanSpec(run_name="queued-job", tasks=[TaskSpec(id="q1", prompt="x", workspace=str(repo))])
            q_route = RouteDecision(
                task_id="q1",
                track="personal",
                worker="codebuddy",
                model="fast-model",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(repo),
                primary_repo=str(repo),
            )
            store.init_run("run-queued-1", q_plan, [q_route], status="queued", origin="antigravity")

            app = admin_server.create_admin_app(
                home_override=home,
                origin="antigravity",
                sse_poll_interval=0.05,
            )

            # 1. Non-loopback Host rejected (including Starlette default 'testserver')
            bad_host_client = TestClient(app)
            self.assertEqual(bad_host_client.get("/api/state").status_code, 403)
            self.assertEqual(
                bad_host_client.get("/api/state", headers={"Host": "evil.example.com"}).status_code,
                403,
            )
            self.assertEqual(
                bad_host_client.get("/api/state", headers={"Host": "127.0.0.1.evil.com:28891"}).status_code,
                403,
            )
            self.assertEqual(
                bad_host_client.get("/api/state", headers={"Host": "0.0.0.0:28891"}).status_code,
                403,
            )

            client = TestClient(app, base_url="http://127.0.0.1:28891")

            # 2. Loopback Hosts allowed (127.0.0.1, localhost, [::1])
            for ok_host in ("127.0.0.1:28891", "localhost:28891", "[::1]:28891"):
                r = client.get("/api/state", headers={"Host": ok_host})
                self.assertEqual(r.status_code, 200, msg=f"Host {ok_host} should be allowed")

            # 3. Non-loopback Origin rejected
            for bad_origin in ("https://evil.com", "http://localhost.evil.com", "null", "file:///etc/passwd"):
                r = client.get("/api/state", headers={"Origin": bad_origin})
                self.assertEqual(r.status_code, 403, msg=f"Origin {bad_origin} should be blocked")

            # 4. GET / serves monitor.html
            r_html = client.get("/")
            self.assertEqual(r_html.status_code, 200)
            self.assertIn("text/html", r_html.headers["content-type"])
            self.assertIn("CastRun", r_html.text)

            # 5. GET /api/state returns runs, pause_writes, active_locks, and unredacted csrf_token
            r_state = client.get("/api/state", headers={"Origin": "http://127.0.0.1:28891"})
            self.assertEqual(r_state.status_code, 200)
            state_data = r_state.json()
            csrf_token = state_data["csrf_token"]
            self.assertTrue(csrf_token)
            self.assertNotIn("REDACTED", csrf_token)
            self.assertEqual(state_data["pause_writes"]["paused"], False)
            self.assertIsInstance(state_data["active_locks"], list)
            run_ids = {item["run_id"] for item in state_data["runs"]}
            self.assertIn("run-ckpt-1", run_ids)

            # 6. GET /api/runs/{id}, diff (redacted), handoff, external-sessions
            r_detail = client.get("/api/runs/run-ckpt-1")
            self.assertEqual(r_detail.status_code, 200)
            self.assertEqual(r_detail.json()["tasks"][0]["checkpoints"][0]["repo"], "demo-repo")
            self.assertEqual(client.get("/api/runs/does-not-exist").status_code, 404)

            r_diff = client.get("/api/runs/run-ckpt-1/tasks/t1/diff")
            self.assertEqual(r_diff.status_code, 200)
            self.assertNotIn(secret_key, r_diff.text)
            self.assertIn("[REDACTED", r_diff.text)

            r_handoff = client.get("/api/runs/run-ckpt-1/handoff")
            self.assertEqual(r_handoff.status_code, 200)
            self.assertIn("run-ckpt-1", r_handoff.json()["handoff_prompt"])

            with patch(
                "castrun.admin_server.list_external_sessions",
                return_value={"sessions": [{"session_id": "s1", "client": "cursor"}]},
            ):
                r_ext = client.get("/api/external-sessions?max_age_seconds=300")
                self.assertEqual(r_ext.status_code, 200)
                self.assertEqual(r_ext.json()["sessions"][0]["session_id"], "s1")

            # 7. Write endpoints reject missing / wrong X-CSRF-Token
            self.assertEqual(client.post("/api/pause", json={"paused": True}).status_code, 403)
            self.assertEqual(
                client.post(
                    "/api/pause",
                    json={"paused": True},
                    headers={"X-CSRF-Token": "wrong-token"},
                ).status_code,
                403,
            )
            self.assertEqual(client.post("/api/rollback", json={"run_id": "run-ckpt-1"}).status_code, 403)
            self.assertEqual(client.post("/api/runs/run-queued-1/kill").status_code, 403)

            csrf_headers = {"X-CSRF-Token": csrf_token, "Origin": "http://127.0.0.1:28891"}

            # 8. POST /api/pause succeeds with valid CSRF token
            r_pause = client.post(
                "/api/pause",
                json={"paused": True, "reason": "deploy freeze"},
                headers=csrf_headers,
            )
            self.assertEqual(r_pause.status_code, 200)
            self.assertTrue(r_pause.json()["paused"])
            self.assertTrue(security.is_writes_paused(home))

            # 9. POST /api/rollback restores repo
            r_rb = client.post(
                "/api/rollback",
                json={"run_id": "run-ckpt-1", "task_id": "t1", "repo": "demo-repo"},
                headers=csrf_headers,
            )
            self.assertEqual(r_rb.status_code, 200)
            self.assertTrue(r_rb.json()["ok"])
            self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "VALUE = 1\n")

            # 10. POST /api/runs/{id}/kill archives queued run
            r_kill = client.post("/api/runs/run-queued-1/kill", headers=csrf_headers)
            self.assertEqual(r_kill.status_code, 200)
            self.assertEqual(r_kill.json()["status"], "failed")

    def test_sse_events_emits_initial_and_live_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, _repo, _meta = _setup_run_with_checkpoint(root, origin="antigravity")
            app = admin_server.create_admin_app(
                home_override=home,
                origin="antigravity",
                sse_poll_interval=0.05,
            )
            client = TestClient(app, base_url="http://127.0.0.1:28891")

            # Single-shot SSE check
            r_once = client.get("/api/events?once=1")
            self.assertEqual(r_once.status_code, 200)
            self.assertIn("text/event-stream", r_once.headers["content-type"])
            self.assertIn("event: state\n", r_once.text)
            data_line = next(line for line in r_once.text.splitlines() if line.startswith("data: "))
            first_payload = json.loads(data_line[len("data: ") :])
            self.assertFalse(first_payload["pause_writes"]["paused"])
            self.assertNotIn("csrf_token", first_payload)

            # Live mutation triggers second SSE event
            def _flip_pause_later() -> None:
                time.sleep(0.12)
                security.set_writes_paused(True, reason="sse-trigger", home_override=home)
                app.state.broadcaster.notify()

            t = threading.Thread(target=_flip_pause_later, daemon=True)
            t.start()
            try:
                r_two = client.get("/api/events?max_events=2&interval=0.05")
            finally:
                t.join(timeout=3)

            self.assertEqual(r_two.status_code, 200)
            data_lines = [line[len("data: ") :] for line in r_two.text.splitlines() if line.startswith("data: ")]
            self.assertEqual(len(data_lines), 2)
            ev1 = json.loads(data_lines[0])
            ev2 = json.loads(data_lines[1])
            self.assertFalse(ev1["pause_writes"]["paused"])
            self.assertTrue(ev2["pause_writes"]["paused"])
            self.assertEqual(ev2["pause_writes"]["reason"], "sse-trigger")


class TestNewCliSubcommands(unittest.TestCase):
    def test_cli_pause_unpause_rollback_and_console(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, repo, _meta = _setup_run_with_checkpoint(root, origin="antigravity")

            with patch.dict(os.environ, {"CASTRUN_HOME": str(home)}, clear=False):
                # 1. pause --reason --json
                out = io.StringIO()
                with redirect_stdout(out):
                    rc_pause = cli_main(["pause", "--reason", "cli-test", "--json"])
                self.assertEqual(rc_pause, 0)
                pause_payload = json.loads(out.getvalue())
                self.assertTrue(pause_payload["paused"])
                self.assertEqual(pause_payload["reason"], "cli-test")
                self.assertTrue(security.is_writes_paused(home))

                # 2. unpause --json
                out = io.StringIO()
                with redirect_stdout(out):
                    rc_unpause = cli_main(["unpause", "--json"])
                self.assertEqual(rc_unpause, 0)
                unpause_payload = json.loads(out.getvalue())
                self.assertFalse(unpause_payload["paused"])
                self.assertFalse(security.is_writes_paused(home))

                # 3. rollback <run_id> --task t1 --repo demo-repo --json
                out = io.StringIO()
                with redirect_stdout(out):
                    rc_rb = cli_main(
                        [
                            "rollback",
                            "run-ckpt-1",
                            "--task",
                            "t1",
                            "--repo",
                            "demo-repo",
                            "--origin",
                            "antigravity",
                            "--json",
                        ]
                    )
                self.assertEqual(rc_rb, 0)
                rb_payload = json.loads(out.getvalue())
                self.assertTrue(rb_payload["ok"])
                self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "VALUE = 1\n")
                self.assertFalse((repo / "extra_by_worker.txt").exists())

                # Rollback with unknown task returns 1 cleanly
                err = io.StringIO()
                with redirect_stderr(err):
                    rc_bad = cli_main(["rollback", "run-ckpt-1", "--task", "missing", "--origin", "antigravity"])
                self.assertEqual(rc_bad, 1)

                # 4. console --port 28901 --open calls run_admin_server bound to 127.0.0.1
                out = io.StringIO()
                with (
                    patch("castrun.admin_server.run_admin_server") as mock_serve,
                    redirect_stdout(out),
                ):
                    rc_console = cli_main(["console", "--port", "28901", "--open", "--origin", "antigravity"])
                self.assertEqual(rc_console, 0)
                mock_serve.assert_called_once_with(
                    host="127.0.0.1",
                    port=28901,
                    origin="antigravity",
                    open_browser=True,
                )
                self.assertIn("http://127.0.0.1:28901/", out.getvalue())

    def test_cli_bilingual_pause_unpause_rollback_and_console(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, _repo, _meta = _setup_run_with_checkpoint(root, origin="antigravity")

            with patch.dict(os.environ, {"CASTRUN_HOME": str(home)}, clear=False):
                # 1. pause & unpause text output under --lang en, --lang zh-CN, and CASTRUN_LANG=en
                out_en = io.StringIO()
                with redirect_stdout(out_en):
                    self.assertEqual(cli_main(["pause", "--reason", "freeze", "--lang", "en"]), 0)
                self.assertIn("Global write pause enabled (pause_writes=true, reason: freeze).", out_en.getvalue())

                out_zh = io.StringIO()
                with redirect_stdout(out_zh):
                    self.assertEqual(cli_main(["pause", "--reason", "freeze", "--lang", "zh-CN"]), 0)
                self.assertIn("已开启全局写入急停（pause_writes=true，原因：freeze）。", out_zh.getvalue())

                out_env_en = io.StringIO()
                with (
                    patch.dict(os.environ, {"CASTRUN_LANG": "en"}, clear=False),
                    redirect_stdout(out_env_en),
                ):
                    self.assertEqual(cli_main(["unpause"]), 0)
                self.assertIn("Global write pause disabled (pause_writes=false)", out_env_en.getvalue())

                # --json contract invariance for pause / unpause
                j_en, j_zh = io.StringIO(), io.StringIO()
                with redirect_stdout(j_en):
                    self.assertEqual(cli_main(["pause", "--reason", "same", "--json", "--lang", "en"]), 0)
                with redirect_stdout(j_zh):
                    self.assertEqual(cli_main(["pause", "--reason", "same", "--json", "--lang", "zh-CN"]), 0)
                p_en, p_zh = json.loads(j_en.getvalue()), json.loads(j_zh.getvalue())
                self.assertEqual(set(p_en.keys()), set(p_zh.keys()))
                self.assertEqual(p_en["paused"], p_zh["paused"])
                self.assertEqual(p_en["reason"], p_zh["reason"])

                # 2. rollback text output (error & success) under --lang en vs --lang zh-CN
                err_en, err_zh = io.StringIO(), io.StringIO()
                with redirect_stderr(err_en):
                    rc_err_en = cli_main(
                        ["rollback", "run-ckpt-1", "--task", "missing", "--origin", "antigravity", "--lang", "en"]
                    )
                with redirect_stderr(err_zh):
                    rc_err_zh = cli_main(
                        ["rollback", "run-ckpt-1", "--task", "missing", "--origin", "antigravity", "--lang", "zh-CN"]
                    )
                self.assertEqual((rc_err_en, rc_err_zh), (1, 1))
                self.assertIn("Error:", err_en.getvalue())
                self.assertIn("错误:", err_zh.getvalue())

                rb_en = io.StringIO()
                with redirect_stdout(rb_en):
                    rc_rb_en = cli_main(
                        [
                            "rollback",
                            "run-ckpt-1",
                            "--task",
                            "t1",
                            "--repo",
                            "demo-repo",
                            "--origin",
                            "antigravity",
                            "--lang",
                            "en",
                        ]
                    )
                self.assertEqual(rc_rb_en, 0)
                self.assertIn("Rolled back Run `run-ckpt-1`", rb_en.getvalue())
                self.assertIn("restored to", rb_en.getvalue())

                # 3. console startup message under --lang en vs --lang zh-CN
                con_en, con_zh = io.StringIO(), io.StringIO()
                with (
                    patch("castrun.admin_server.run_admin_server"),
                    redirect_stdout(con_en),
                ):
                    self.assertEqual(cli_main(["console", "--port", "28902", "--lang", "en"]), 0)
                with (
                    patch("castrun.admin_server.run_admin_server"),
                    redirect_stdout(con_zh),
                ):
                    self.assertEqual(cli_main(["console", "--port", "28902", "--lang", "zh-CN"]), 0)
                self.assertIn("Starting CastRun local console: http://127.0.0.1:28902/", con_en.getvalue())
                self.assertIn("CastRun 本地控制台启动中: http://127.0.0.1:28902/", con_zh.getvalue())


if __name__ == "__main__":
    unittest.main()
