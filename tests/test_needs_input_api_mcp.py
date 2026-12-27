"""Unit tests for Phase 3 needs_input & reply_task across Timeline, Admin HTTP/SSE, MCP, and IDE Bridge."""

from __future__ import annotations

import asyncio
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from starlette.testclient import TestClient

from castrun import admin_server, ide_bridge, security
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.models import PlanSpec, QuestionOption, RouteDecision, TaskQuestion, TaskResult, TaskSpec
from castrun.store import RunStore
from castrun.timeline import (
    get_run_live_detail,
    kill_run_process,
    list_runs,
    parse_task_timeline,
)

FAKE_SECRET = "sk-proj-fakeSecretValueForRedactionTest1234567890"


def _make_route(task_id: str, workspace: str, worker: str = "cursor", model: str = "auto") -> RouteDecision:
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
    context: str = "Found both JWT and session middleware.",
    asked_at: str = "2026-12-27T10:00:00Z",
    allow_free_text: bool = True,
    answer: str | None = None,
    selected_option: str | None = None,
    replied_at: str | None = None,
    replied_by: str | None = None,
) -> TaskQuestion:
    return TaskQuestion(
        ask_id=ask_id,
        round=round_num,
        question=question,
        context=context,
        options=[
            QuestionOption(id="1", label="JWT bearer", recommended=True),
            QuestionOption(id="2", label="Cookie session", recommended=False),
        ],
        allow_free_text=allow_free_text,
        asked_at=asked_at,
        answer=answer,
        selected_option=selected_option,
        replied_at=replied_at,
        replied_by=replied_by,
    )


def _seed_needs_input_run(
    home: Path,
    workspace: Path,
    *,
    run_id: str = "run-ask-1",
    run_name: str = "auth-migration",
    origin: str = "antigravity",
    run_status: str = "needs_input",
    question: TaskQuestion | None = None,
    ask_history: list[TaskQuestion] | None = None,
    ask_count: int = 1,
    extra_completed_task: bool = False,
    runner_pid: int | None = None,
    read_only: bool = False,
) -> RunStore:
    store = RunStore(home_override=home, origin=origin)
    tasks = [
        TaskSpec(
            id="t1",
            prompt="implement auth flow",
            workspace=str(workspace),
            write_repos=[] if read_only else ["sample-app"],
            read_only=read_only,
            allow_ask=True,
            max_asks=3,
        )
    ]
    routes = [_make_route("t1", str(workspace))]
    if extra_completed_task:
        tasks.append(
            TaskSpec(
                id="t2",
                prompt="write docs",
                workspace=str(workspace),
                read_only=True,
            )
        )
        routes.append(_make_route("t2", str(workspace)))

    plan = PlanSpec(run_name=run_name, tasks=tasks)
    manifest = store.init_run(run_id, plan, routes, status=run_status, origin=origin)

    q = question if question is not None else _make_question()
    history = list(ask_history or [])
    manifest.results["t1"] = TaskResult(
        task_id="t1",
        status="needs_input",
        worker="cursor",
        model="auto",
        session_id="sess-ask-1",
        duration_seconds=4.5,
        pending_question=q,
        ask_history=history,
        ask_count=ask_count,
    )
    if extra_completed_task:
        manifest.results["t2"] = TaskResult(
            task_id="t2",
            status="completed",
            worker="cursor",
            model="auto",
            duration_seconds=1.2,
        )
    store.save_manifest(manifest)
    store.save_task_status(
        run_id,
        "t1",
        {
            "task_id": "t1",
            "status": "needs_input",
            "worker": "cursor",
            "model": "auto",
            "started_at": time.time() - 10,
            "updated_at": time.time(),
            "pending_question": q.to_dict(),
            "ask_count": ask_count,
        },
    )
    store.append_task_event(
        run_id,
        "t1",
        {
            "type": "needs_input",
            "task_id": "t1",
            **q.to_dict(),
            "__timestamp": q.asked_at,
        },
    )
    if runner_pid is not None:
        store.save_runner_pid(run_id, runner_pid)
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


class TestTimelineNeedsInput(unittest.TestCase):
    def test_parse_task_timeline_needs_input_and_user_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ev_ask = root / "events-ask.jsonl"
            ev_ask.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "needs_input",
                                "task_id": "t1",
                                "ask_id": "ask-1",
                                "round": 1,
                                "question": f"Rotate token {FAKE_SECRET}?",
                                "context": "Found in config",
                                "asked_at": "2026-12-27T10:00:00Z",
                                "__timestamp": "2026-12-27T10:00:00Z",
                            }
                        ),
                        json.dumps(
                            {
                                "type": "user_reply",
                                "task_id": "t1",
                                "ask_id": "ask-1",
                                "round": 1,
                                "answer": f"Use new key {FAKE_SECRET}",
                                "selected_option": "1",
                                "replied_by": "web",
                                "replied_at": "2026-12-27T10:01:00Z",
                                "__timestamp": "2026-12-27T10:01:00Z",
                            }
                        ),
                        json.dumps(
                            {
                                "type": "user_reply",
                                "task_id": "t1",
                                "ask_id": "ask-2",
                                "round": 2,
                                "abort": True,
                                "replied_by": "mcp",
                                "replied_at": "2026-12-27T10:02:00Z",
                                "__timestamp": "2026-12-27T10:02:00Z",
                            }
                        ),
                    ]
                ),
                encoding="utf-8",
            )

            items_en = parse_task_timeline([ev_ask], lang="en")
            self.assertEqual(len(items_en), 3)

            self.assertEqual(items_en[0]["kind"], "needs_input")
            self.assertEqual(items_en[0]["title_key"], "needs_input")
            self.assertEqual(items_en[0]["title"], "Needs input")
            self.assertNotIn(FAKE_SECRET, items_en[0]["detail"])
            self.assertIn("Rotate token", items_en[0]["detail"])

            self.assertEqual(items_en[1]["kind"], "reply")
            self.assertEqual(items_en[1]["title_key"], "user_reply")
            self.assertEqual(items_en[1]["title"], "User reply")
            self.assertNotIn(FAKE_SECRET, items_en[1]["detail"])
            self.assertIn("Use new key", items_en[1]["detail"])

            self.assertEqual(items_en[2]["kind"], "reply")
            self.assertEqual(items_en[2]["title_key"], "user_reply")
            self.assertIn("aborted", items_en[2]["detail"].lower())

            items_zh = parse_task_timeline([ev_ask], lang="zh-CN")
            self.assertEqual(items_zh[0]["title"], "等待回复")
            self.assertEqual(items_zh[1]["title"], "用户回复")

    def test_list_runs_needs_input_summary_redaction_and_non_zombie(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws = root / "sample-app"
            ws.mkdir()
            save_config(DEFAULT_CONFIG, home_override=home)

            q = _make_question(
                question=f"Confirm endpoint using {FAKE_SECRET}?",
                asked_at="2026-12-27T10:05:00Z",
            )
            _seed_needs_input_run(
                home,
                ws,
                run_id="run-paused-1",
                run_name="paused-job",
                origin="antigravity",
                run_status="needs_input",
                question=q,
                runner_pid=999999,
            )

            with patch("castrun.timeline._is_pid_alive", return_value=False):
                runs = list_runs(limit=10, home_override=home, origin="antigravity")
                self.assertEqual(len(runs), 1)
                row = runs[0]
                self.assertEqual(row["status"], "needs_input")
                self.assertEqual(row["failed_count"], 0)
                self.assertEqual(row["needs_input_count"], 1)
                self.assertEqual(len(row["needs_input_tasks"]), 1)
                item = row["needs_input_tasks"][0]
                self.assertEqual(item["task_id"], "t1")
                self.assertEqual(item["asked_at"], "2026-12-27T10:05:00Z")
                self.assertIn("Confirm endpoint", item["question"])
                self.assertNotIn(FAKE_SECRET, item["question"])

                # Dead PID on a needs_input run must NOT be falsely archived as zombie failed
                kill_res = kill_run_process("run-paused-1", home_override=home, origin="antigravity")
                self.assertFalse(kill_res["killed"])
                self.assertFalse(kill_res["archived"])
                self.assertEqual(kill_res["status"], "needs_input")

    def test_get_run_live_detail_exposes_pending_question_ask_history_and_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws = root / "sample-app"
            ws.mkdir()
            save_config(DEFAULT_CONFIG, home_override=home)

            prev_q = _make_question(
                ask_id="ask-1",
                round_num=1,
                question=f"First question with {FAKE_SECRET}",
                answer="Use JWT",
                selected_option="1",
                replied_at="2026-12-27T10:01:00Z",
                replied_by="web",
            )
            cur_q = _make_question(
                ask_id="ask-2",
                round_num=2,
                question=f"Second question with {FAKE_SECRET}",
                asked_at="2026-12-27T10:02:00Z",
            )
            _seed_needs_input_run(
                home,
                ws,
                run_id="run-detail-1",
                origin="antigravity",
                question=cur_q,
                ask_history=[prev_q],
                ask_count=2,
                extra_completed_task=True,
            )

            detail = get_run_live_detail("run-detail-1", home_override=home, origin="antigravity")
            self.assertEqual(detail["needs_input_count"], 1)
            by_id = {t["task_id"]: t for t in detail["tasks"]}

            t1 = by_id["t1"]
            self.assertEqual(t1["status"], "needs_input")
            self.assertEqual(t1["ask_count"], 2)
            self.assertIsInstance(t1["pending_question"], dict)
            self.assertEqual(t1["pending_question"]["ask_id"], "ask-2")
            self.assertNotIn(FAKE_SECRET, t1["pending_question"]["question"])
            self.assertEqual(len(t1["ask_history"]), 1)
            self.assertEqual(t1["ask_history"][0]["ask_id"], "ask-1")
            self.assertNotIn(FAKE_SECRET, t1["ask_history"][0]["question"])

            t2 = by_id["t2"]
            self.assertIsNone(t2["pending_question"])
            self.assertEqual(t2["ask_history"], [])
            self.assertEqual(t2["ask_count"], 0)


class TestAdminNeedsInputApi(unittest.TestCase):
    def test_reply_security_loopback_origin_and_csrf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            app = admin_server.create_admin_app(home_override=home, origin="antigravity")

            bad_host_client = TestClient(app)
            self.assertEqual(
                bad_host_client.post("/api/runs/run-1/tasks/t1/reply", json={"answer": "ok"}).status_code,
                403,
            )

            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf = {"X-CSRF-Token": app.state.csrf_token}

            # Non-loopback Origin rejected
            for bad_origin in ("https://evil.example.com", "null", "file:///etc/passwd"):
                r = client.post(
                    "/api/runs/run-1/tasks/t1/reply",
                    json={"answer": "ok"},
                    headers={**csrf, "Origin": bad_origin},
                )
                self.assertEqual(r.status_code, 403)

            # Missing or invalid CSRF rejected
            self.assertEqual(
                client.post("/api/runs/run-1/tasks/t1/reply", json={"answer": "ok"}).status_code,
                403,
            )
            self.assertEqual(
                client.post(
                    "/api/runs/run-1/tasks/t1/reply",
                    json={"answer": "ok"},
                    headers={"X-CSRF-Token": "invalid-token"},
                ).status_code,
                403,
            )

    def test_reply_error_mapping_400_404_409_and_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws = root / "sample-app"
            ws.mkdir()
            save_config(DEFAULT_CONFIG, home_override=home)

            _seed_needs_input_run(
                home,
                ws,
                run_id="run-http-1",
                run_name="http-ask",
                origin="antigravity",
                extra_completed_task=True,
            )

            app = admin_server.create_admin_app(
                home_override=home,
                origin="antigravity",
                sse_poll_interval=0.05,
            )
            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf = {"X-CSRF-Token": app.state.csrf_token}

            # 400: invalid JSON / non-object JSON
            self.assertEqual(
                client.post(
                    "/api/runs/run-http-1/tasks/t1/reply",
                    content="{broken",
                    headers={**csrf, "Content-Type": "application/json"},
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/api/runs/run-http-1/tasks/t1/reply",
                    json=["not-object"],
                    headers=csrf,
                ).status_code,
                400,
            )

            # 400: invalid run_id / task_id
            self.assertEqual(
                client.post(
                    "/api/runs/bad!run/tasks/t1/reply",
                    json={"answer": "yes"},
                    headers=csrf,
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/api/runs/run-http-1/tasks/bad!task/reply",
                    json={"answer": "yes"},
                    headers=csrf,
                ).status_code,
                400,
            )

            # 400: empty answer + option_id / unknown option_id
            self.assertEqual(
                client.post(
                    "/api/runs/run-http-1/tasks/t1/reply",
                    json={},
                    headers=csrf,
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/api/runs/run-http-1/tasks/t1/reply",
                    json={"option_id": "999"},
                    headers=csrf,
                ).status_code,
                400,
            )

            # 404: run not found / task not found
            self.assertEqual(
                client.post(
                    "/api/runs/run-missing/tasks/t1/reply",
                    json={"answer": "yes"},
                    headers=csrf,
                ).status_code,
                404,
            )
            self.assertEqual(
                client.post(
                    "/api/runs/run-http-1/tasks/t-missing/reply",
                    json={"answer": "yes"},
                    headers=csrf,
                ).status_code,
                404,
            )

            # 409: task not in needs_input
            self.assertEqual(
                client.post(
                    "/api/runs/run-http-1/tasks/t2/reply",
                    json={"answer": "yes"},
                    headers=csrf,
                ).status_code,
                409,
            )

            # 409: PermissionError when pause_writes is active for writable task
            security.set_writes_paused(True, reason="maintenance", home_override=home)
            try:
                r_paused = client.post(
                    "/api/runs/run-http-1/tasks/t1/reply",
                    json={"option_id": "1"},
                    headers=csrf,
                )
                self.assertEqual(r_paused.status_code, 409)
            finally:
                security.set_writes_paused(False, reason="", home_override=home)

            # 200: success with detach=True, replied_by="web", secret redaction, and broadcaster.notify()
            fake_proc = MagicMock(pid=42424)
            with (
                patch("castrun.engine.subprocess.Popen", return_value=fake_proc) as mock_popen,
                patch.object(app.state.broadcaster, "notify", wraps=app.state.broadcaster.notify) as mock_notify,
            ):
                r_ok = client.post(
                    "/api/runs/run-http-1/tasks/t1/reply",
                    json={"option_id": "1", "answer": f"Use {FAKE_SECRET}", "escalate": True},
                    headers=csrf,
                )
                self.assertEqual(r_ok.status_code, 200, r_ok.text)
                body = r_ok.json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["run_id"], "run-http-1")
                self.assertEqual(body["task_id"], "t1")
                self.assertEqual(body["action"], "spawned_resume_run")
                self.assertEqual(body["selected_option"], "1")
                self.assertNotIn(FAKE_SECRET, body["answer"])
                mock_popen.assert_called_once()
                mock_notify.assert_called_once()

            store = RunStore(home_override=home, origin="antigravity")
            pending_reply = store.load_pending_reply("run-http-1", "t1")
            self.assertIsNotNone(pending_reply)
            assert pending_reply is not None
            self.assertEqual(pending_reply["replied_by"], "web")
            self.assertTrue(pending_reply["escalate"])

    def test_capsule_and_sse_state_aggregate_needs_input_and_notify_on_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws = root / "sample-app"
            ws.mkdir()
            save_config(DEFAULT_CONFIG, home_override=home)

            q_agy = _make_question(
                question=f"Deploy with {FAKE_SECRET}?",
                asked_at="2026-12-27T11:00:00Z",
            )
            _seed_needs_input_run(
                home,
                ws,
                run_id="run-agy-ask",
                run_name="agy-ask-job",
                origin="antigravity",
                question=q_agy,
            )
            _seed_needs_input_run(
                home,
                ws,
                run_id="run-cur-ask",
                run_name="cur-ask-job",
                origin="cursor",
                question=_make_question(question="Cursor question?", asked_at="2026-12-27T11:05:00Z"),
            )

            app = admin_server.create_admin_app(
                home_override=home,
                origin="antigravity",
                sse_poll_interval=0.05,
            )
            client = TestClient(app, base_url="http://127.0.0.1:28891")
            csrf = {"X-CSRF-Token": app.state.csrf_token}

            # Capsule endpoint aggregates needs_input with origin isolation & redaction
            r_cap = client.get("/api/monitor/capsule?origin=antigravity")
            self.assertEqual(r_cap.status_code, 200)
            cap = r_cap.json()
            self.assertEqual(cap["needs_input_count"], 1)
            self.assertEqual(len(cap["needs_input_tasks"]), 1)
            cap_item = cap["needs_input_tasks"][0]
            self.assertEqual(cap_item["run_id"], "run-agy-ask")
            self.assertEqual(cap_item["run_name"], "agy-ask-job")
            self.assertEqual(cap_item["task_id"], "t1")
            self.assertEqual(cap_item["asked_at"], "2026-12-27T11:00:00Z")
            self.assertIn("Deploy with", cap_item["question"])
            self.assertNotIn(FAKE_SECRET, cap_item["question"])

            # /api/state includes aggregated needs_input_count & needs_input_tasks
            r_state = client.get("/api/state?origin=antigravity")
            self.assertEqual(r_state.status_code, 200)
            st = r_state.json()
            self.assertEqual(st["needs_input_count"], 1)
            self.assertEqual(st["needs_input_tasks"][0]["run_id"], "run-agy-ask")

            # SSE state stream initially emits needs_input_count=1 and updates immediately on abort reply
            def _abort_later() -> None:
                time.sleep(0.12)
                c = TestClient(app, base_url="http://127.0.0.1:28891")
                resp = c.post(
                    "/api/runs/run-agy-ask/tasks/t1/reply",
                    json={"abort": True},
                    headers=csrf,
                )
                assert resp.status_code == 200, resp.text

            t = threading.Thread(target=_abort_later, daemon=True)
            t.start()
            try:
                r_sse = client.get("/api/events?origin=antigravity&max_events=2&interval=0.05")
            finally:
                t.join(timeout=3)

            self.assertEqual(r_sse.status_code, 200)
            events = _parse_sse_events(r_sse.text)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0][0], "state")
            self.assertEqual(events[0][1]["needs_input_count"], 1)
            self.assertEqual(events[0][1]["needs_input_tasks"][0]["run_id"], "run-agy-ask")
            self.assertEqual(events[1][0], "state")
            self.assertEqual(events[1][1]["needs_input_count"], 0)
            self.assertEqual(events[1][1]["needs_input_tasks"], [])


class TestMcpNeedsInput(unittest.TestCase):
    def _call_tool(self, server, name: str, arguments: dict):
        handler = server._request_handlers["tools/call"].handler
        import mcp.types as types

        return asyncio.run(
            handler(
                SimpleNamespace(),
                types.CallToolRequestParams(name=name, arguments=arguments),
            )
        )

    def _list_tools(self, server):
        handler = server._request_handlers["tools/list"].handler
        return asyncio.run(handler(SimpleNamespace(), None)).tools

    def test_mcp_tool_definitions_and_guardrail_description(self) -> None:
        from castrun.mcp_server import build_mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"
            server = build_mcp_server(home_override=home, origin="antigravity")
            tools = {t.name: t for t in self._list_tools(server)}

            self.assertIn("reply_task", tools)
            reply_tool = tools["reply_task"]
            # Host-facing tool must NOT be app-only
            meta = getattr(reply_tool, "meta", None) or {}
            self.assertNotEqual((meta.get("ui") or {}).get("visibility"), ["app"])
            self.assertEqual(reply_tool.input_schema.get("required"), ["run_id"])
            for prop in ("run_id", "task_id", "answer", "option_id", "abort", "escalate", "origin"):
                self.assertIn(prop, reply_tool.input_schema["properties"])
            desc = reply_tool.description or ""
            self.assertIn("严禁擅自代答", desc)
            self.assertIn("原样展示", desc)

            self.assertIn("app_reply_task", tools)
            app_reply_tool = tools["app_reply_task"]
            app_meta = getattr(app_reply_tool, "meta", None) or {}
            self.assertEqual(app_meta.get("ui", {}).get("visibility"), ["app"])
            self.assertEqual(app_reply_tool.input_schema.get("required"), ["run_id", "task_id"])
            for prop in ("run_id", "task_id", "answer", "option_id", "abort", "escalate", "origin"):
                self.assertIn(prop, app_reply_tool.input_schema["properties"])

    def test_mcp_status_inspect_detail_and_reply_tools(self) -> None:
        from castrun.mcp_server import build_mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws = root / "sample-app"
            ws.mkdir()
            save_config(DEFAULT_CONFIG, home_override=home)

            prev_q = _make_question(
                ask_id="ask-1",
                round_num=1,
                question=f"History secret {FAKE_SECRET}",
                answer="ok",
                replied_at="2026-12-27T10:00:00Z",
                replied_by="cli",
            )
            cur_q = _make_question(
                ask_id="ask-2",
                round_num=2,
                question=f"Pending secret {FAKE_SECRET}",
                asked_at="2026-12-27T10:05:00Z",
            )
            _seed_needs_input_run(
                home,
                ws,
                run_id="run-mcp-ask",
                origin="antigravity",
                question=cur_q,
                ask_history=[prev_q],
                ask_count=2,
                extra_completed_task=True,
            )

            server = build_mcp_server(home_override=home, origin="antigravity")

            # 1. get_run_status (lite payload)
            st_res = self._call_tool(server, "get_run_status", {"run_id": "run-mcp-ask"})
            self.assertFalse(st_res.is_error)
            st_data = st_res.structured_content
            self.assertEqual(st_data["needs_input_count"], 1)
            tasks_by_id = {t["task_id"]: t for t in st_data["tasks"]}
            self.assertIn("pending_question", tasks_by_id["t1"])
            self.assertNotIn(FAKE_SECRET, tasks_by_id["t1"]["pending_question"]["question"])
            self.assertNotIn("pending_question", tasks_by_id["t2"])

            # 2. inspect_run includes redacted pending_question & ask_history
            ins_res = self._call_tool(server, "inspect_run", {"run_id": "run-mcp-ask", "task_id": "t1"})
            self.assertFalse(ins_res.is_error)
            ins_task_res = ins_res.structured_content["tasks"][0]["result"]
            self.assertEqual(ins_task_res["pending_question"]["ask_id"], "ask-2")
            self.assertNotIn(FAKE_SECRET, ins_task_res["pending_question"]["question"])
            self.assertEqual(len(ins_task_res["ask_history"]), 1)
            self.assertNotIn(FAKE_SECRET, ins_task_res["ask_history"][0]["question"])

            # 3. app_get_run_detail includes redacted pending_question & ask_history & needs_input_count
            det_res = self._call_tool(server, "app_get_run_detail", {"run_id": "run-mcp-ask"})
            self.assertFalse(det_res.is_error)
            det_data = det_res.structured_content
            self.assertEqual(det_data["needs_input_count"], 1)
            det_t1 = {t["task_id"]: t for t in det_data["tasks"]}["t1"]
            self.assertEqual(det_t1["pending_question"]["ask_id"], "ask-2")
            self.assertNotIn(FAKE_SECRET, det_t1["pending_question"]["question"])
            self.assertEqual(len(det_t1["ask_history"]), 1)

            # 4. reply_task delegates to DispatcherEngine.reply_task(replied_by="mcp", detach=True)
            sentinel = {
                "ok": True,
                "run_id": "run-mcp-ask",
                "task_id": "t1",
                "action": "spawned_resume_run",
                "answer": f"Use {FAKE_SECRET}",
            }
            with patch("castrun.mcp_server.DispatcherEngine") as mock_engine_cls:
                mock_engine = mock_engine_cls.return_value
                mock_engine.reply_task.return_value = sentinel

                r1 = self._call_tool(
                    server,
                    "reply_task",
                    {
                        "run_id": "run-mcp-ask",
                        "option_id": "1",
                        "escalate": True,
                        "origin": "cursor",
                    },
                )
                self.assertFalse(r1.is_error)
                self.assertNotIn(FAKE_SECRET, r1.structured_content["answer"])
                mock_engine_cls.assert_called_once_with(home_override=home, origin="cursor")
                mock_engine.reply_task.assert_called_once_with(
                    "run-mcp-ask",
                    None,
                    answer=None,
                    option_id="1",
                    abort=False,
                    escalate=True,
                    replied_by="mcp",
                    detach=True,
                )

            # 5. app_reply_task requires task_id and delegates with replied_by="mcp", detach=True
            r_missing_tid = self._call_tool(
                server,
                "app_reply_task",
                {"run_id": "run-mcp-ask", "answer": "yes"},
            )
            self.assertTrue(r_missing_tid.is_error)

            with patch("castrun.mcp_server.DispatcherEngine") as mock_engine_cls:
                mock_engine = mock_engine_cls.return_value
                mock_engine.reply_task.return_value = sentinel

                r2 = self._call_tool(
                    server,
                    "app_reply_task",
                    {
                        "run_id": "run-mcp-ask",
                        "task_id": "t1",
                        "answer": "Go ahead",
                        "abort": False,
                        "escalate": False,
                    },
                )
                self.assertFalse(r2.is_error)
                self.assertNotIn(FAKE_SECRET, r2.structured_content["answer"])
                mock_engine_cls.assert_called_once_with(home_override=home, origin="antigravity")
                mock_engine.reply_task.assert_called_once_with(
                    "run-mcp-ask",
                    "t1",
                    answer="Go ahead",
                    option_id=None,
                    abort=False,
                    escalate=False,
                    replied_by="mcp",
                    detach=True,
                )


class TestIdeBridgeNeedsInput(unittest.TestCase):
    def test_ide_bridge_required_params_and_app_reply_task(self) -> None:
        self.assertEqual(ide_bridge._REQUIRED_PARAMS.get("app_reply_task"), ("run_id", "task_id"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws = root / "sample-app"
            ws.mkdir()
            save_config(DEFAULT_CONFIG, home_override=home)
            _seed_needs_input_run(home, ws, run_id="run-ide-1", origin="cursor")

            # Missing task_id rejected
            missing = ide_bridge.handle_request(
                {"id": 1, "method": "app_reply_task", "params": {"run_id": "run-ide-1"}},
                home_override=home,
                origin="cursor",
            )
            self.assertFalse(missing["ok"])
            self.assertIn("task_id", missing["error"])

            # Real engine call via serve_stdio with subprocess.Popen mocked
            fake_proc = MagicMock(pid=51515)
            req_payload = (
                json.dumps(
                    {
                        "id": 2,
                        "method": "app_reply_task",
                        "params": {
                            "run_id": "run-ide-1",
                            "task_id": "t1",
                            "option_id": "2",
                            "answer": f"Prefer session {FAKE_SECRET}",
                            "escalate": True,
                        },
                    }
                )
                + "\n"
            )
            stdout = io.StringIO()
            with patch("castrun.engine.subprocess.Popen", return_value=fake_proc) as mock_popen:
                rc = ide_bridge.serve_stdio(
                    io.StringIO(req_payload),
                    stdout,
                    home_override=home,
                    origin="cursor",
                )
            self.assertEqual(rc, 0)
            mock_popen.assert_called_once()
            frame = json.loads(stdout.getvalue().strip())
            self.assertEqual(frame["id"], 2)
            self.assertTrue(frame["ok"], frame)
            self.assertEqual(frame["data"]["action"], "spawned_resume_run")
            self.assertEqual(frame["data"]["selected_option"], "2")
            self.assertNotIn(FAKE_SECRET, frame["data"]["answer"])

            store = RunStore(home_override=home, origin="cursor")
            pending_reply = store.load_pending_reply("run-ide-1", "t1")
            self.assertIsNotNone(pending_reply)
            assert pending_reply is not None
            self.assertEqual(pending_reply["replied_by"], "ide")
            self.assertTrue(pending_reply["escalate"])


if __name__ == "__main__":
    unittest.main()
