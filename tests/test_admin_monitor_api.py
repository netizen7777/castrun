"""Tests for multi-origin isolation, monitor config, capsule, overlay, focus, and SSE APIs."""

from __future__ import annotations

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
from unittest.mock import patch

from starlette.testclient import TestClient

from castrun import __version__, admin_server, cli, ide_bridge
from castrun.checkpoint import create_git_checkpoint
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.i18n import get_runtime_lang
from castrun.models import PlanSpec, QuestionOption, RouteDecision, TaskQuestion, TaskResult, TaskSpec
from castrun.store import RunStore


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


def _create_run(
    home: Path,
    repo: Path,
    *,
    run_id: str,
    run_name: str,
    origin: str,
    status: str = "completed",
    tasks: list[TaskSpec] | None = None,
    results: dict[str, TaskResult] | None = None,
    live_statuses: dict[str, dict[str, object]] | None = None,
    with_checkpoint: bool = False,
) -> RunStore:
    store = RunStore(home_override=home, origin=origin)
    task_list = tasks or [
        TaskSpec(
            id="t1",
            prompt="do work",
            workspace=str(repo),
            write_repos=[repo.name] if with_checkpoint else [],
            role="builder",
        )
    ]
    routes = [
        RouteDecision(
            task_id=t.id,
            track="personal",
            worker="antigravity",
            model="gemini-flash",
            agy_pool="Gemini Models",
            isolation="direct",
            reason="test",
            workspace_path=str(repo),
            primary_repo=str(repo),
            write_repos=list(t.write_repos),
            role=t.role,
            role_label="一线搬砖侠" if t.role == "builder" else None,
        )
        for t in task_list
    ]
    plan = PlanSpec(run_name=run_name, tasks=task_list)
    manifest = store.init_run(run_id, plan, routes, status=status, origin=origin)

    if with_checkpoint:
        ckpt_dir = store.run_dir(run_id) / "checkpoints" / task_list[0].id
        meta = create_git_checkpoint(repo, ckpt_dir, repo_name=repo.name)
        (repo / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        manifest.results[task_list[0].id] = TaskResult(
            task_id=task_list[0].id,
            status="completed",
            worker="antigravity",
            model="gemini-flash",
            duration_seconds=1.2,
            changed_files={repo.name: ["app.py"]},
            checkpoints={repo.name: str(meta["checkpoint_path"])},
            rolled_back=False,
        )

    if results:
        manifest.results.update(results)

    store.save_manifest(manifest)

    for tid, st_payload in (live_statuses or {}).items():
        store.save_task_status(run_id, tid, dict(st_payload))

    return store


def _parse_sse_events(body: str) -> list[tuple[str, dict[str, object]]]:
    events: list[tuple[str, dict[str, object]]] = []
    cur_event: str | None = None
    for line in body.splitlines():
        if line.startswith("event: "):
            cur_event = line[len("event: ") :].strip()
        elif line.startswith("data: "):
            payload = json.loads(line[len("data: ") :])
            events.append((cur_event or "message", payload))
            cur_event = None
    return events


class TestAdminMonitorApi(unittest.TestCase):
    def test_security_guards_strict_for_new_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(home_override=home, origin="antigravity")

            # Non-loopback Host rejected across new endpoints
            bad_host_client = TestClient(app)
            for path in (
                "/api/monitor/config",
                "/api/monitor/capsule",
                "/api/monitor/overlay/diagnostics",
                "/api/monitor/focus",
            ):
                resp = bad_host_client.get(path)
                self.assertEqual(resp.status_code, 403, msg=f"Host guard failed for {path}")

            client = TestClient(app, base_url="http://127.0.0.1:28891")

            # Non-loopback Origin (including vscode-file:// and null) strictly rejected, no CORS header
            for bad_origin in (
                "vscode-file://vscode-app",
                "null",
                "https://evil.example.com",
                "file:///etc/passwd",
            ):
                r_get = client.get("/api/monitor/capsule", headers={"Origin": bad_origin})
                self.assertEqual(r_get.status_code, 403, msg=f"Origin {bad_origin} must be blocked")
                self.assertNotIn("access-control-allow-origin", r_get.headers)

            # Valid loopback request must also never emit CORS headers
            r_ok = client.get("/api/monitor/config", headers={"Origin": "http://127.0.0.1:28891"})
            self.assertEqual(r_ok.status_code, 200)
            self.assertNotIn("access-control-allow-origin", r_ok.headers)

            # All new write endpoints reject missing or wrong CSRF token
            self.assertEqual(
                client.patch("/api/monitor/config", json={"view": {"hide_thinking": True}}).status_code,
                403,
            )
            self.assertEqual(
                client.patch(
                    "/api/monitor/config",
                    json={"view": {"hide_thinking": True}},
                    headers={"X-CSRF-Token": "wrong"},
                ).status_code,
                403,
            )
            self.assertEqual(client.post("/api/monitor/config/reset").status_code, 403)
            self.assertEqual(
                client.post("/api/monitor/overlay/authorize", json={"host": "cursor"}).status_code,
                403,
            )
            self.assertEqual(
                client.post("/api/monitor/focus", json={"run_id": "r1"}).status_code,
                403,
            )

    def test_multi_origin_isolation_and_invalid_origin_400(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)

            repo_agy = root / "repo-agy"
            repo_cur = root / "repo-cur"
            _init_git_repo(repo_agy)
            _init_git_repo(repo_cur)

            store_agy = _create_run(
                home,
                repo_agy,
                run_id="run-agy-1",
                run_name="agy-job",
                origin="antigravity",
                status="completed",
            )
            store_agy.save_task_diff("run-agy-1", "t1", "diff --git a/a.py b/a.py\n+agy\n")

            store_cur = _create_run(
                home,
                repo_cur,
                run_id="run-cur-1",
                run_name="cursor-job",
                origin="cursor",
                status="completed",
                with_checkpoint=True,
            )
            store_cur.save_task_diff("run-cur-1", "t1", "diff --git a/c.py b/c.py\n+cur\n")

            _create_run(
                home,
                repo_cur,
                run_id="run-cur-q",
                run_name="cursor-queued",
                origin="cursor",
                status="queued",
            )

            app = admin_server.create_admin_app(
                home_override=home,
                origin="antigravity",
                sse_poll_interval=0.05,
            )
            client = TestClient(app, base_url="http://127.0.0.1:28891")

            # Default origin falls back to resolved_origin ("antigravity")
            r_default = client.get("/api/state")
            self.assertEqual(r_default.status_code, 200)
            default_data = r_default.json()
            csrf_headers = {"X-CSRF-Token": default_data["csrf_token"]}
            self.assertEqual(default_data["origin"], "antigravity")
            self.assertEqual(default_data["runtime_version"], __version__)
            self.assertEqual([r["run_id"] for r in default_data["runs"]], ["run-agy-1"])

            # ?origin=cursor isolates runs
            r_cur = client.get("/api/state?origin=cursor")
            self.assertEqual(r_cur.status_code, 200)
            self.assertEqual(r_cur.json()["origin"], "cursor")
            self.assertEqual(r_cur.json()["runtime_version"], __version__)
            self.assertEqual(
                {r["run_id"] for r in r_cur.json()["runs"]},
                {"run-cur-1", "run-cur-q"},
            )

            # Run detail / diff / handoff respect ?origin=
            self.assertEqual(client.get("/api/runs/run-cur-1").status_code, 404)
            self.assertEqual(client.get("/api/runs/run-cur-1?origin=cursor").status_code, 200)
            self.assertEqual(client.get("/api/runs/run-cur-1/tasks/t1/diff").status_code, 404)
            r_diff = client.get("/api/runs/run-cur-1/tasks/t1/diff?origin=cursor")
            self.assertEqual(r_diff.status_code, 200)
            self.assertIn("+cur", r_diff.text)
            self.assertEqual(client.get("/api/runs/run-cur-1/handoff").status_code, 404)
            self.assertEqual(client.get("/api/runs/run-cur-1/handoff?origin=cursor").status_code, 200)

            # External sessions forwards origin
            with patch(
                "castrun.admin_server.list_external_sessions",
                return_value={"sessions": [], "origin": "cursor"},
            ) as mock_ext:
                r_ext = client.get("/api/external-sessions?origin=cursor")
                self.assertEqual(r_ext.status_code, 200)
                mock_ext.assert_called_once_with(home_override=home, origin="cursor")

            # Rollback supports body origin (and query origin)
            r_rb = client.post(
                "/api/rollback",
                json={"run_id": "run-cur-1", "task_id": "t1", "repo": "repo-cur", "origin": "cursor"},
                headers=csrf_headers,
            )
            self.assertEqual(r_rb.status_code, 200)
            self.assertTrue(r_rb.json()["ok"])
            self.assertEqual((repo_cur / "app.py").read_text(encoding="utf-8"), "VALUE = 1\n")

            # Kill respects ?origin=
            self.assertEqual(
                client.post("/api/runs/run-cur-q/kill", headers=csrf_headers).status_code,
                404,
            )
            r_kill = client.post("/api/runs/run-cur-q/kill?origin=cursor", headers=csrf_headers)
            self.assertEqual(r_kill.status_code, 200)
            self.assertEqual(r_kill.json()["status"], "failed")

            # SSE respects ?origin=
            r_sse = client.get("/api/events?origin=cursor&once=1")
            self.assertEqual(r_sse.status_code, 200)
            ev_list = _parse_sse_events(r_sse.text)
            self.assertEqual(ev_list[0][0], "state")
            self.assertEqual(ev_list[0][1]["origin"], "cursor")

            # Invalid ?origin= returns 400 across all origin-aware endpoints
            for bad in ("../etc", "bad!origin", "foo/bar"):
                self.assertEqual(client.get(f"/api/state?origin={bad}").status_code, 400)
                self.assertEqual(client.get(f"/api/runs/run-agy-1?origin={bad}").status_code, 400)
                self.assertEqual(
                    client.get(f"/api/runs/run-agy-1/tasks/t1/diff?origin={bad}").status_code,
                    400,
                )
                self.assertEqual(
                    client.get(f"/api/runs/run-agy-1/handoff?origin={bad}").status_code,
                    400,
                )
                self.assertEqual(client.get(f"/api/external-sessions?origin={bad}").status_code, 400)
                self.assertEqual(client.get(f"/api/monitor/capsule?origin={bad}").status_code, 400)
                self.assertEqual(client.get(f"/api/monitor/focus?origin={bad}").status_code, 400)
                self.assertEqual(client.get(f"/api/events?origin={bad}&once=1").status_code, 400)
                self.assertEqual(
                    client.post(
                        "/api/rollback",
                        json={"run_id": "run-agy-1", "origin": bad},
                        headers=csrf_headers,
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    client.post(
                        f"/api/runs/run-agy-1/kill?origin={bad}",
                        headers=csrf_headers,
                    ).status_code,
                    400,
                )

    def test_monitor_config_get_patch_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")

            csrf_headers = {"X-CSRF-Token": app.state.csrf_token}

            # GET returns full defaults
            r_get = client.get("/api/monitor/config")
            self.assertEqual(r_get.status_code, 200)
            cfg = r_get.json()
            self.assertEqual(cfg["schema_version"], 1)
            self.assertEqual(cfg["capsule"]["hover"]["recent_runs_limit"], 3)
            self.assertEqual(cfg["office"]["fps_mode"], "normal")
            self.assertEqual(cfg["appearance"]["reduced_motion"], "system")
            self.assertEqual(cfg["appearance"]["language"], "auto")

            # Invalid body rejected with 400
            self.assertEqual(
                client.patch("/api/monitor/config", json=["not-a-dict"], headers=csrf_headers).status_code,
                400,
            )

            # PATCH merges partial updates, clamps bounds, and drops unknown keys
            r_patch = client.patch(
                "/api/monitor/config",
                json={
                    "capsule": {"idle_mode": "label", "hover": {"recent_runs_limit": 99}},
                    "office": {"fps_mode": "eco"},
                    "appearance": {"reduced_motion": "always", "language": "en"},
                    "unknown_top_key": 123,
                },
                headers=csrf_headers,
            )
            self.assertEqual(r_patch.status_code, 200)
            updated = r_patch.json()
            self.assertEqual(updated["capsule"]["idle_mode"], "label")
            self.assertEqual(updated["capsule"]["hover"]["recent_runs_limit"], 5)
            self.assertEqual(updated["office"]["fps_mode"], "eco")
            self.assertEqual(updated["appearance"]["reduced_motion"], "always")
            self.assertEqual(updated["appearance"]["language"], "en")
            self.assertNotIn("unknown_top_key", updated)
            self.assertTrue((home / "monitor.json").is_file())

            # POST /api/monitor/config/reset restores defaults
            r_reset = client.post("/api/monitor/config/reset", headers=csrf_headers)
            self.assertEqual(r_reset.status_code, 200)
            reset_cfg = r_reset.json()
            self.assertEqual(reset_cfg["capsule"]["idle_mode"], "icon")
            self.assertEqual(reset_cfg["capsule"]["hover"]["recent_runs_limit"], 3)
            self.assertEqual(reset_cfg["office"]["fps_mode"], "normal")
            self.assertEqual(reset_cfg["appearance"]["language"], "auto")

    def test_monitor_capsule_aggregation_ordering_and_limit_clamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            repo = root / "demo"
            repo.mkdir()

            # Completed newer run
            _create_run(
                home,
                repo,
                run_id="run-done-1",
                run_name="done-1",
                origin="antigravity",
                status="completed",
                results={
                    "t1": TaskResult(
                        task_id="t1", status="completed", worker="antigravity", model="gemini-flash"
                    )
                },
            )
            # Failed run
            _create_run(
                home,
                repo,
                run_id="run-fail-1",
                run_name="fail-1",
                origin="antigravity",
                status="failed",
                results={
                    "t1": TaskResult(
                        task_id="t1",
                        status="failed",
                        worker="cursor",
                        model="auto",
                        error="pytest failed",
                    )
                },
            )
            # Active running run with 14 tasks (running + queued + failed + completed) to test 12-agent cap
            many_tasks = [
                TaskSpec(
                    id=f"t{i}",
                    prompt=f"task {i}",
                    workspace=str(repo),
                    role="builder",
                    resource_locks=["browser"] if i == 1 else [],
                )
                for i in range(1, 16)
            ]
            live_statuses: dict[str, dict[str, object]] = {}
            results: dict[str, TaskResult] = {}
            now = time.time()
            for i in range(1, 10):
                live_statuses[f"t{i}"] = {
                    "status": "running",
                    "worker": "antigravity",
                    "model": "gemini-flash",
                    "started_at": now - 10,
                }
            for i in range(10, 14):
                live_statuses[f"t{i}"] = {"status": "pending", "worker": "cursor", "model": "auto"}
            results["t14"] = TaskResult(
                task_id="t14", status="failed", worker="codebuddy", model="auto", error="lint err"
            )
            results["t15"] = TaskResult(
                task_id="t15", status="completed", worker="antigravity", model="gemini-flash"
            )
            _create_run(
                home,
                repo,
                run_id="run-active-1",
                run_name="active-job",
                origin="antigravity",
                status="running",
                tasks=many_tasks,
                results=results,
                live_statuses=live_statuses,
            )

            # Separate origin run should not leak into antigravity capsule
            _create_run(
                home,
                repo,
                run_id="run-other-origin",
                run_name="other",
                origin="cursor",
                status="running",
                live_statuses={"t1": {"status": "running", "worker": "cursor", "started_at": now - 5}},
            )

            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")

            r_cap = client.get("/api/monitor/capsule?origin=antigravity&limit=99")
            self.assertEqual(r_cap.status_code, 200)
            cap = r_cap.json()

            self.assertEqual(cap["origin"], "antigravity")
            self.assertEqual(cap["active_count"], 1)
            self.assertEqual(cap["running_tasks"], 9)
            self.assertEqual(cap["queued_tasks"], 4)
            self.assertEqual(cap["completed_tasks"], 1)
            self.assertEqual(cap["failed_tasks"], 1)
            self.assertEqual(cap["total_tasks"], 15)
            self.assertGreaterEqual(cap["elapsed_seconds"], 0.0)
            self.assertTrue(cap["has_unread_failure"])
            self.assertEqual(cap["pause_writes"]["paused"], False)
            self.assertEqual([l["lock"] for l in cap["active_locks"]], ["browser"])
            self.assertEqual(cap["office_fps_mode"], "normal")
            self.assertEqual(cap["reduced_motion"], "system")
            self.assertEqual(cap["language"], "auto")
            self.assertIsInstance(cap["capsule_config"], dict)

            # ide_bridge status_summary also forwards monitor_config_summary.language
            bridge_resp = ide_bridge.handle_request(
                {"id": 1, "method": "status_summary", "params": {}},
                home_override=home,
                origin="antigravity",
            )
            self.assertTrue(bridge_resp["ok"])
            self.assertEqual(bridge_resp["data"]["monitor_config_summary"]["language"], "auto")

            # Changing appearance.language propagates to both capsule and ide_bridge
            csrf_headers = {"X-CSRF-Token": app.state.csrf_token}
            r_lang_patch = client.patch(
                "/api/monitor/config",
                json={"appearance": {"language": "zh-CN"}},
                headers=csrf_headers,
            )
            self.assertEqual(r_lang_patch.status_code, 200)
            self.assertEqual(r_lang_patch.json()["appearance"]["language"], "zh-CN")
            self.assertEqual(
                client.get("/api/monitor/capsule?origin=antigravity").json()["language"],
                "zh-CN",
            )
            bridge_resp_zh = ide_bridge.handle_request(
                {"id": 2, "method": "status_summary", "params": {}},
                home_override=home,
                origin="antigravity",
            )
            self.assertEqual(bridge_resp_zh["data"]["monitor_config_summary"]["language"], "zh-CN")

            # Active run pinned at top; runs capped at 5 (we have 3 in antigravity)
            self.assertEqual(cap["runs"][0]["run_id"], "run-active-1")
            self.assertEqual(len(cap["runs"]), 3)
            for run_item in cap["runs"]:
                for key in (
                    "run_id",
                    "run_name",
                    "status",
                    "completed_count",
                    "task_count",
                    "failed_count",
                    "elapsed_seconds",
                    "active_tasks",
                ):
                    self.assertIn(key, run_item)

            # mini_office_agents capped at 12 and contains expected schema
            self.assertEqual(len(cap["mini_office_agents"]), 12)
            for agent in cap["mini_office_agents"]:
                for key in (
                    "key",
                    "run_id",
                    "task_id",
                    "role",
                    "role_label",
                    "worker",
                    "status",
                    "latest_title",
                ):
                    self.assertIn(key, agent)

            # limit=1 respected
            r_lim = client.get("/api/monitor/capsule?origin=antigravity&limit=1")
            self.assertEqual(r_lim.status_code, 200)
            self.assertEqual(len(r_lim.json()["runs"]), 1)

            # cursor capsule only sees cursor run
            r_cur = client.get("/api/monitor/capsule?origin=cursor")
            self.assertEqual(r_cur.status_code, 200)
            self.assertEqual(r_cur.json()["active_count"], 1)
            self.assertEqual([r["run_id"] for r in r_cur.json()["runs"]], ["run-other-origin"])

    def test_overlay_diagnostics_and_authorize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf_headers = {"X-CSRF-Token": app.state.csrf_token}

            fake_diag = {
                "capsule_enabled": True,
                "admin_port": 28891,
                "daemon": {"running": False, "pid": None, "owners": [], "mounted_hosts": []},
                "hosts": [{"host": "cursor", "status": "port_disabled"}],
            }
            with patch("castrun.admin_server.get_overlay_diagnostics", return_value=fake_diag) as mock_diag:
                r_diag = client.get("/api/monitor/overlay/diagnostics")
                self.assertEqual(r_diag.status_code, 200)
                self.assertEqual(r_diag.json(), fake_diag)
                mock_diag.assert_called_once_with(home_override=home)

            # Invalid host returns 400
            for bad_body in ({}, {"host": ""}, {"host": "unknown_host"}, {"host": 123}):
                r_bad = client.post(
                    "/api/monitor/overlay/authorize",
                    json=bad_body,
                    headers=csrf_headers,
                )
                self.assertEqual(r_bad.status_code, 400)

            # Valid host calls authorize_overlay_host
            fake_auth_result = {
                "ok": True,
                "host": "cursor",
                "argv_path": str(root / ".cursor" / "argv.json"),
                "patched": True,
                "already_configured": False,
                "requires_restart": True,
                "message": "ok",
            }
            with patch(
                "castrun.admin_server.authorize_overlay_host",
                return_value=fake_auth_result,
            ) as mock_auth:
                r_auth = client.post(
                    "/api/monitor/overlay/authorize",
                    json={"host": "cursor"},
                    headers=csrf_headers,
                )
                self.assertEqual(r_auth.status_code, 200)
                self.assertEqual(r_auth.json(), fake_auth_result)
                mock_auth.assert_called_once_with("cursor", home_override=home)

    def test_focus_write_read_consume_origin_isolation_and_ttl_expiry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf_headers = {"X-CSRF-Token": app.state.csrf_token}

            # Initially empty
            r_empty = client.get("/api/monitor/focus?origin=antigravity")
            self.assertEqual(r_empty.status_code, 200)
            self.assertIsNone(r_empty.json()["focus"])

            # Write focus for antigravity
            r_post = client.post(
                "/api/monitor/focus?origin=antigravity",
                json={"run_id": "run-1", "task_id": "t2", "open_settings": True},
                headers=csrf_headers,
            )
            self.assertEqual(r_post.status_code, 200)
            post_body = r_post.json()
            self.assertTrue(post_body["ok"])
            self.assertEqual(post_body["focus"]["origin"], "antigravity")
            self.assertEqual(post_body["focus"]["run_id"], "run-1")
            self.assertEqual(post_body["focus"]["task_id"], "t2")
            self.assertTrue(post_body["focus"]["open_settings"])
            self.assertIsInstance(post_body["focus"]["ts"], float)

            focus_file = home / "state" / "monitor_focus.json"
            self.assertTrue(focus_file.is_file())

            # Different origin does not see antigravity focus
            r_other = client.get("/api/monitor/focus?origin=cursor")
            self.assertEqual(r_other.status_code, 200)
            self.assertIsNone(r_other.json()["focus"])

            # Read without consume keeps focus
            r_peek = client.get("/api/monitor/focus?origin=antigravity")
            self.assertEqual(r_peek.status_code, 200)
            self.assertEqual(r_peek.json()["focus"]["run_id"], "run-1")
            self.assertEqual(r_peek.headers.get("x-frame-options"), "DENY")
            self.assertIn("frame-ancestors 'none'", r_peek.headers.get("content-security-policy", ""))

            # GET with consume=1 is rejected (GET must be read-only)
            r_get_consume = client.get("/api/monitor/focus?origin=antigravity&consume=1")
            self.assertEqual(r_get_consume.status_code, 405)

            # POST /api/monitor/focus/consume without CSRF is rejected
            r_no_csrf = client.post("/api/monitor/focus/consume?origin=antigravity")
            self.assertEqual(r_no_csrf.status_code, 403)

            # POST /api/monitor/focus/consume with CSRF returns and atomically removes focus
            r_consume = client.post(
                "/api/monitor/focus/consume?origin=antigravity",
                headers=csrf_headers,
            )
            self.assertEqual(r_consume.status_code, 200)
            self.assertEqual(r_consume.json()["focus"]["run_id"], "run-1")

            r_after = client.get("/api/monitor/focus?origin=antigravity")
            self.assertEqual(r_after.status_code, 200)
            self.assertIsNone(r_after.json()["focus"])

            # Expired focus (>30s TTL) returns None
            expired_payload = {
                "antigravity": {
                    "origin": "antigravity",
                    "run_id": "run-old",
                    "task_id": None,
                    "open_settings": False,
                    "ts": time.time() - 60.0,
                }
            }
            focus_file.write_text(json.dumps(expired_payload), encoding="utf-8")
            r_exp = client.get("/api/monitor/focus?origin=antigravity")
            self.assertEqual(r_exp.status_code, 200)
            self.assertIsNone(r_exp.json()["focus"])

    def test_sse_emits_config_updated_and_focus_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(
                home_override=home,
                origin="antigravity",
                sse_poll_interval=0.05,
            )
            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf_headers = {"X-CSRF-Token": app.state.csrf_token}

            # 1. Config update triggers event: config_updated
            def _patch_config_later() -> None:
                time.sleep(0.12)
                c = TestClient(app, base_url="http://127.0.0.1:28891")
                c.patch(
                    "/api/monitor/config",
                    json={"office": {"fps_mode": "eco"}},
                    headers=csrf_headers,
                )

            t_cfg = threading.Thread(target=_patch_config_later, daemon=True)
            t_cfg.start()
            try:
                r_cfg_sse = client.get("/api/events?max_events=2&interval=0.05")
            finally:
                t_cfg.join(timeout=3)

            self.assertEqual(r_cfg_sse.status_code, 200)
            cfg_events = _parse_sse_events(r_cfg_sse.text)
            self.assertEqual(len(cfg_events), 2)
            self.assertEqual(cfg_events[0][0], "state")
            self.assertEqual(cfg_events[1][0], "config_updated")
            self.assertEqual(cfg_events[1][1]["config"]["office"]["fps_mode"], "eco")

            # 2. Focus write triggers event: focus for matching origin
            def _post_focus_later() -> None:
                time.sleep(0.12)
                c = TestClient(app, base_url="http://127.0.0.1:28891")
                c.post(
                    "/api/monitor/focus?origin=cursor",
                    json={"run_id": "run-cur-9", "task_id": "t3", "open_settings": False},
                    headers=csrf_headers,
                )

            t_focus = threading.Thread(target=_post_focus_later, daemon=True)
            t_focus.start()
            try:
                r_focus_sse = client.get("/api/events?origin=cursor&max_events=2&interval=0.05")
            finally:
                t_focus.join(timeout=3)

            self.assertEqual(r_focus_sse.status_code, 200)
            focus_events = _parse_sse_events(r_focus_sse.text)
            self.assertEqual(len(focus_events), 2)
            self.assertEqual(focus_events[0][0], "state")
            self.assertEqual(focus_events[0][1]["origin"], "cursor")
            self.assertEqual(focus_events[1][0], "focus")
            self.assertEqual(focus_events[1][1]["run_id"], "run-cur-9")
            self.assertEqual(focus_events[1][1]["task_id"], "t3")

    def test_cli_lang_command_and_global_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)

            def _run_cli(argv: list[str]) -> tuple[int, str, str]:
                out = io.StringIO()
                err = io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    try:
                        code = cli.main(argv)
                    except SystemExit as exc:
                        code = int(exc.code) if isinstance(exc.code, int) else 1
                return code, out.getvalue(), err.getvalue()

            env = {
                k: v
                for k, v in os.environ.items()
                if k not in {"CASTRUN_LANG", "LC_ALL", "LC_MESSAGES"}
            }
            env["CASTRUN_HOME"] = str(home)
            env["LANG"] = "zh_CN.UTF-8"

            with patch.dict(os.environ, env, clear=True):
                # Default: auto / effective zh-CN
                code, out, err = _run_cli(["lang"])
                self.assertEqual(code, 0, err)
                self.assertIn("auto", out)
                self.assertIn("zh-CN", out)

                code, out, err = _run_cli(["lang", "--json"])
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out), {"configured": "auto", "effective": "zh-CN"})

                # Global --lang before subcommand overrides effective without mutating monitor.json
                code, out, err = _run_cli(["--lang", "en", "lang", "--json"])
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out), {"configured": "auto", "effective": "en"})
                self.assertEqual(get_runtime_lang(), "zh-CN")

                # --lang placed after subcommand also works
                code, out, err = _run_cli(["lang", "--lang", "en-US", "--json"])
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out), {"configured": "auto", "effective": "en"})

                # Set normalized language values (zh -> zh-CN, en-US -> en, auto -> auto)
                code, out, err = _run_cli(["lang", "en-US", "--json"])
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out), {"configured": "en", "effective": "en"})
                self.assertTrue((home / "monitor.json").is_file())

                code, out, err = _run_cli(["lang", "zh"])
                self.assertEqual(code, 0, err)
                self.assertIn("zh-CN", out)

                code, out, err = _run_cli(["lang", "auto", "--json"])
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out), {"configured": "auto", "effective": "zh-CN"})

                # Invalid --lang (before/after) and missing value return exit code 2
                for bad_argv in (
                    ["--lang", "fr", "lang"],
                    ["lang", "--lang", "jp"],
                    ["--lang"],
                    ["lang", "klingon"],
                ):
                    code, _out, err = _run_cli(bad_argv)
                    self.assertEqual(code, 2, msg=f"Expected exit code 2 for {bad_argv}, got {code}")
                    self.assertTrue(err.strip(), msg=f"Expected stderr message for {bad_argv}")

                # --help with --lang exits cleanly without leaking runtime language
                seen_during_help: list[str] = []
                orig_build_parser = cli.build_parser

                def _spy_build_parser():
                    seen_during_help.append(get_runtime_lang())
                    return orig_build_parser()

                with patch.object(cli, "build_parser", side_effect=_spy_build_parser):
                    code, out, _err = _run_cli(["--lang", "en", "--help"])
                self.assertEqual(code, 0)
                self.assertEqual(seen_during_help, ["en"])
                self.assertIn("lang", out)
                self.assertEqual(get_runtime_lang(), "zh-CN")

    def test_asset_katex_js_route_present_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")

            sample_js = "window.__castrunKatexApi = { version: 'test' };\n"
            with patch("castrun.admin_server.load_katex_bundle", return_value=sample_js):
                resp_ok = client.get("/assets/katex.js")
            self.assertEqual(resp_ok.status_code, 200)
            self.assertIn("application/javascript", resp_ok.headers["content-type"])
            self.assertEqual(resp_ok.headers.get("cache-control"), "public, max-age=3600")
            self.assertEqual(resp_ok.text, sample_js)

            with patch("castrun.admin_server.load_katex_bundle", return_value=""):
                resp_missing = client.get("/assets/katex.js")
            self.assertEqual(resp_missing.status_code, 404)
            self.assertIn("application/javascript", resp_missing.headers["content-type"])

    def test_monitor_capsule_needs_input_details_project_meta_and_office_priority(self) -> None:
        fake_secret = "sk-proj-fakeSecretValueForRedactionTest1234567890"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            repo = root / "sample-app"
            repo.mkdir()

            long_question = f"Need confirmation for token {fake_secret} " + ("detail " * 25)
            q_active = TaskQuestion(
                ask_id="ask-1",
                round=1,
                question=long_question,
                context=f"Context containing {fake_secret}",
                options=[
                    QuestionOption(id="opt-1", label=f"Use {fake_secret}", recommended=True),
                    QuestionOption(id="opt-2", label="Skip", recommended=False),
                ],
                allow_free_text=False,
                asked_at="2026-12-28T10:00:00Z",
            )
            tasks = [
                TaskSpec(id="t-done", prompt="done", workspace=str(repo), role="builder"),
                TaskSpec(id="t-pending", prompt="pending", workspace=str(repo), role="builder"),
                TaskSpec(id="t-fail", prompt="fail", workspace=str(repo), role="builder"),
                TaskSpec(id="t-run", prompt="run", workspace=str(repo), role="builder"),
                TaskSpec(id="t-ask", prompt="ask", workspace=str(repo), role="builder"),
            ]
            results = {
                "t-done": TaskResult(
                    task_id="t-done", status="completed", worker="antigravity", model="gemini-flash"
                ),
                "t-fail": TaskResult(
                    task_id="t-fail", status="failed", worker="codebuddy", model="auto", error="boom"
                ),
                "t-ask": TaskResult(
                    task_id="t-ask",
                    status="needs_input",
                    worker="cursor",
                    model="auto",
                    pending_question=q_active,
                ),
            }
            live_statuses = {
                "t-pending": {"status": "pending", "worker": "cursor", "model": "auto"},
                "t-run": {
                    "status": "running",
                    "worker": "antigravity",
                    "model": "gemini-flash",
                    "started_at": time.time() - 5,
                },
                "t-ask": {
                    "status": "needs_input",
                    "worker": "cursor",
                    "model": "auto",
                    "pending_question": q_active.to_dict(),
                },
            }
            _create_run(
                home,
                repo,
                run_id="run-active-ask",
                run_name="active-ask-job",
                origin="antigravity",
                status="running",
                tasks=tasks,
                results=results,
                live_statuses=live_statuses,
            )

            # Secondary paused run without active_tasks tests route/plan/result fallbacks
            q_paused = TaskQuestion(
                ask_id="ask-2",
                round=1,
                question="Proceed with fallback?",
                context="Fallback context",
                options=[QuestionOption(id="a", label="Yes", recommended=False)],
                allow_free_text=True,
                asked_at="2026-12-28T10:05:00Z",
            )
            _create_run(
                home,
                repo,
                run_id="run-paused-ask",
                run_name="paused-ask-job",
                origin="antigravity",
                status="needs_input",
                tasks=[TaskSpec(id="tf", prompt="fallback", workspace=str(repo), role="builder")],
                results={
                    "tf": TaskResult(
                        task_id="tf",
                        status="needs_input",
                        worker="codex",
                        model="auto",
                        pending_question=q_paused,
                    )
                },
            )

            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")

            resp = client.get("/api/monitor/capsule?origin=antigravity")
            self.assertEqual(resp.status_code, 200)
            cap = resp.json()

            # runs[] includes project & timestamp fields
            self.assertGreaterEqual(len(cap["runs"]), 2)
            for run_item in cap["runs"]:
                for key in ("project_key", "project_label", "project_path", "created_at", "updated_at"):
                    self.assertIn(key, run_item)
                self.assertEqual(run_item["project_label"], "sample-app")
                self.assertEqual(run_item["project_path"], str(repo))
                self.assertTrue(run_item["updated_at"])

            # needs_input_tasks carries full redacted metadata
            ni_by_run = {item["run_id"]: item for item in cap["needs_input_tasks"]}
            self.assertIn("run-active-ask", ni_by_run)
            ni = ni_by_run["run-active-ask"]
            self.assertEqual(ni["task_id"], "t-ask")
            self.assertEqual(ni["role"], "builder")
            self.assertEqual(ni["role_label"], "一线搬砖侠")
            self.assertEqual(ni["worker"], "cursor")
            self.assertIs(ni["allow_free_text"], False)
            self.assertIn("Context containing", ni["context"])
            self.assertNotIn(fake_secret, ni["context"])
            self.assertNotIn(fake_secret, ni["question"])
            self.assertEqual(len(ni["options"]), 2)
            self.assertEqual(ni["options"][0]["id"], "opt-1")
            self.assertIs(ni["options"][0]["recommended"], True)
            self.assertIn("Use ", ni["options"][0]["label"])
            self.assertNotIn(fake_secret, ni["options"][0]["label"])
            self.assertEqual(ni["options"][1], {"id": "opt-2", "label": "Skip", "recommended": False})

            self.assertIn("run-paused-ask", ni_by_run)
            ni_fb = ni_by_run["run-paused-ask"]
            self.assertEqual(ni_fb["role"], "builder")
            self.assertEqual(ni_fb["role_label"], "一线搬砖侠")
            self.assertEqual(ni_fb["worker"], "codex")
            self.assertIs(ni_fb["allow_free_text"], True)
            self.assertEqual(ni_fb["context"], "Fallback context")
            self.assertEqual(ni_fb["options"], [{"id": "a", "label": "Yes", "recommended": False}])

            # mini_office_agents places needs_input (including standalone paused runs) at prio 0
            agents = cap["mini_office_agents"]
            self.assertEqual(
                [a["status"] for a in agents],
                ["needs_input", "needs_input", "running", "failed", "pending", "completed"],
            )
            ask_agents_by_tid = {a["task_id"]: a for a in agents[:2]}
            self.assertIn("t-ask", ask_agents_by_tid)
            ask_agent = ask_agents_by_tid["t-ask"]
            self.assertTrue(ask_agent["latest_title"])
            self.assertLessEqual(len(ask_agent["latest_title"]), 120)
            self.assertNotIn(fake_secret, ask_agent["latest_title"])

            self.assertIn("tf", ask_agents_by_tid)
            paused_agent = ask_agents_by_tid["tf"]
            self.assertEqual(paused_agent["run_id"], "run-paused-ask")
            self.assertEqual(paused_agent["key"], "run-paused-ask:tf")
            self.assertEqual(paused_agent["role"], "builder")
            self.assertEqual(paused_agent["role_label"], "一线搬砖侠")
            self.assertEqual(paused_agent["worker"], "codex")
            self.assertEqual(paused_agent["status"], "needs_input")
            self.assertEqual(paused_agent["latest_title"], "Proceed with fallback?")

    def test_focus_tab_allowlist_and_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf_headers = {"X-CSRF-Token": app.state.csrf_token}

            # Valid tab: "diff" persists across POST, GET, and POST /consume
            r_post = client.post(
                "/api/monitor/focus?origin=antigravity",
                json={"run_id": "run-1", "task_id": "t1", "tab": "diff"},
                headers=csrf_headers,
            )
            self.assertEqual(r_post.status_code, 200)
            self.assertEqual(r_post.json()["focus"]["tab"], "diff")

            r_get = client.get("/api/monitor/focus?origin=antigravity")
            self.assertEqual(r_get.status_code, 200)
            self.assertEqual(r_get.json()["focus"]["tab"], "diff")

            r_consume = client.post(
                "/api/monitor/focus/consume?origin=antigravity",
                headers=csrf_headers,
            )
            self.assertEqual(r_consume.status_code, 200)
            self.assertEqual(r_consume.json()["focus"]["tab"], "diff")

            # Whitespace is stripped before allowlist check
            r_logs = client.post(
                "/api/monitor/focus?origin=antigravity",
                json={"run_id": "run-1", "tab": "  logs  "},
                headers=csrf_headers,
            )
            self.assertEqual(r_logs.status_code, 200)
            self.assertEqual(r_logs.json()["focus"]["tab"], "logs")

            # Invalid / empty tab is dropped
            for bad_tab in ("evil", "", "   ", 123):
                r_bad = client.post(
                    "/api/monitor/focus?origin=antigravity",
                    json={"run_id": "run-1", "tab": bad_tab},
                    headers=csrf_headers,
                )
                self.assertEqual(r_bad.status_code, 200)
                self.assertNotIn("tab", r_bad.json()["focus"])
                r_bad_get = client.get("/api/monitor/focus?origin=antigravity")
                self.assertNotIn("tab", r_bad_get.json()["focus"])

            # Invalid tab already stored on disk is stripped on read
            focus_file = home / "state" / "monitor_focus.json"
            focus_file.write_text(
                json.dumps(
                    {
                        "antigravity": {
                            "origin": "antigravity",
                            "run_id": "run-2",
                            "task_id": None,
                            "open_settings": False,
                            "tab": "evil",
                            "ts": time.time(),
                        }
                    }
                ),
                encoding="utf-8",
            )
            r_disk = client.get("/api/monitor/focus?origin=antigravity")
            self.assertEqual(r_disk.status_code, 200)
            self.assertEqual(r_disk.json()["focus"]["run_id"], "run-2")
            self.assertNotIn("tab", r_disk.json()["focus"])

    def test_acceptance_session_endpoint_and_enriched_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "sample-app"
            root.mkdir()
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)

            store = RunStore(home_override=home, origin="antigravity")
            route = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="fast-model",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(root),
                primary_repo=str(root),
            )
            manifest = store.init_run(
                "run-acc-1",
                PlanSpec(run_name="acc-demo", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))]),
                [route],
                status="completed",
            )
            manifest.antigravity_project_id = "proj-sample-999"
            store.save_manifest(manifest)

            app = admin_server.create_admin_app(home_override=home, origin="antigravity")
            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf_headers = {"X-CSRF-Token": app.state.csrf_token}
            fake_secret = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"

            # 1. GET /api/runs/{run_id}/handoff preserves legacy fields and includes target metadata (redacted)
            with patch(
                "castrun.admin_server.resolve_run_handoff_target",
                return_value={
                    "target_workspace": str(root),
                    "target_project_label": f"sample-app {fake_secret}",
                    "target_project_id": "proj-sample-999",
                },
            ) as mock_target:
                r_handoff = client.get("/api/runs/run-acc-1/handoff")
            self.assertEqual(r_handoff.status_code, 200)
            mock_target.assert_called_once_with(
                "run-acc-1",
                home_override=home,
                origin="antigravity",
            )
            handoff_data = r_handoff.json()
            self.assertEqual(handoff_data["run_id"], "run-acc-1")
            self.assertIn("run-acc-1", handoff_data["handoff_prompt"])
            self.assertEqual(handoff_data["target_workspace"], str(root))
            self.assertEqual(handoff_data["target_project_id"], "proj-sample-999")
            self.assertNotIn(fake_secret, handoff_data["target_project_label"])

            # 2. POST /api/runs/{run_id}/acceptance-session enforces CSRF
            r_no_csrf = client.post("/api/runs/run-acc-1/acceptance-session", json={})
            self.assertEqual(r_no_csrf.status_code, 403)

            # 3. Invalid JSON, non-object JSON, non-string prompt, invalid run_id / origin -> 400
            r_bad_json = client.post(
                "/api/runs/run-acc-1/acceptance-session",
                content=b"{not-json",
                headers={**csrf_headers, "Content-Type": "application/json"},
            )
            self.assertEqual(r_bad_json.status_code, 400)

            r_list_json = client.post(
                "/api/runs/run-acc-1/acceptance-session",
                json=["not-a-dict"],
                headers=csrf_headers,
            )
            self.assertEqual(r_list_json.status_code, 400)

            r_bad_prompt = client.post(
                "/api/runs/run-acc-1/acceptance-session",
                json={"prompt": 123},
                headers=csrf_headers,
            )
            self.assertEqual(r_bad_prompt.status_code, 400)

            r_bad_id = client.post(
                "/api/runs/bad!id/acceptance-session",
                json={},
                headers=csrf_headers,
            )
            self.assertEqual(r_bad_id.status_code, 400)

            r_bad_origin = client.post(
                "/api/runs/run-acc-1/acceptance-session?origin=bad!origin",
                json={},
                headers=csrf_headers,
            )
            self.assertEqual(r_bad_origin.status_code, 400)

            # 4. Missing run or cross-origin run -> 404
            r_missing = client.post(
                "/api/runs/run-does-not-exist/acceptance-session",
                json={},
                headers=csrf_headers,
            )
            self.assertEqual(r_missing.status_code, 404)

            r_cross_origin = client.post(
                "/api/runs/run-acc-1/acceptance-session?origin=cursor",
                json={},
                headers=csrf_headers,
            )
            self.assertEqual(r_cross_origin.status_code, 404)

            # 5. Valid POST (empty body & custom prompt) returns 200 with redacted payload
            with patch(
                "castrun.admin_server.create_manual_acceptance_conversation",
                return_value={
                    "ok": True,
                    "run_id": "run-acc-1",
                    "conversation_id": "conv-admin-1",
                    "project_id": "proj-sample-999",
                    "target_workspace": str(root),
                    "target_project_label": f"sample-app {fake_secret}",
                    "target_project_id": "proj-sample-999",
                },
            ) as mock_create:
                r_empty = client.post(
                    "/api/runs/run-acc-1/acceptance-session",
                    headers=csrf_headers,
                )
            self.assertEqual(r_empty.status_code, 200)
            mock_create.assert_called_once_with(
                "run-acc-1",
                home_override=home,
                origin="antigravity",
                handoff_prompt=None,
            )
            self.assertTrue(r_empty.json()["ok"])
            self.assertEqual(r_empty.json()["conversation_id"], "conv-admin-1")
            self.assertNotIn(fake_secret, r_empty.text)

            with patch(
                "castrun.admin_server.create_manual_acceptance_conversation",
                return_value={
                    "ok": False,
                    "run_id": "run-acc-1",
                    "reason": "project_id_unresolved",
                    "error": f"cannot resolve {fake_secret}",
                    "target_workspace": str(root),
                    "target_project_label": "sample-app",
                    "target_project_id": None,
                },
            ) as mock_unres:
                r_unres = client.post(
                    "/api/runs/run-acc-1/acceptance-session",
                    json={"prompt": "override prompt"},
                    headers=csrf_headers,
                )
            self.assertEqual(r_unres.status_code, 200)
            mock_unres.assert_called_once_with(
                "run-acc-1",
                home_override=home,
                origin="antigravity",
                handoff_prompt="override prompt",
            )
            self.assertFalse(r_unres.json()["ok"])
            self.assertEqual(r_unres.json()["reason"], "project_id_unresolved")
            self.assertNotIn(fake_secret, r_unres.text)


if __name__ == "__main__":
    unittest.main()
