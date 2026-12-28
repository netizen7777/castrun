"""Tests for multi-worker timeline parsing and real MCP stdio handshake."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from castrun.models import PlanSpec, RouteDecision, TaskResult, TaskSpec
from castrun.store import RunStore
from castrun.timeline import (
    get_run_live_detail,
    get_task_artifacts,
    kill_run_process,
    list_runs,
    parse_task_timeline,
    resolve_workspace_filter,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"


class TestTimelineAndMcp(unittest.TestCase):
    def test_parse_timeline_for_all_three_workers_and_merge_deltas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ev_agy = root / "events.jsonl"
            ev_agy.write_text(
                "\n".join(
                    [
                        json.dumps({"event": "init", "conversation_id": "c1", "init": {"model": "gemini-flash", "cwd": "/tmp"}}),
                        json.dumps({"event": "step_update", "step_update": {"step_type": "thinking", "text_delta": "Step "}}),
                        json.dumps({"event": "step_update", "step_update": {"step_type": "thinking", "text_delta": "1"}}),
                        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "O"}}),
                        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "K"}}),
                        json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "OK"}}),
                    ]
                ),
                encoding="utf-8",
            )
            items_agy = parse_task_timeline([ev_agy])
            self.assertEqual([i["kind"] for i in items_agy], ["init", "thinking", "reply", "result"])
            self.assertEqual(items_agy[1]["detail"], "Step 1")
            self.assertEqual(items_agy[2]["detail"], "OK")

            ev_cb = root / "events.cb.jsonl"
            ev_cb.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "system", "subtype": "init", "session_id": "s1", "model": "fast-model"}),
                        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "src/a.ts"}}]}}),
                        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done"}]}}),
                        json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Done"}),
                    ]
                ),
                encoding="utf-8",
            )
            items_cb = parse_task_timeline([ev_cb])
            self.assertEqual([i["kind"] for i in items_cb], ["init", "tool", "reply", "result"])
            self.assertIn("Read", items_cb[1]["title"])
            self.assertIn("src/a.ts", items_cb[1]["detail"])

            ev_cur = root / "events.cur.jsonl"
            ev_cur.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "system", "subtype": "init", "session_id": "c2", "model": "model-high"}),
                        json.dumps({"type": "tool_call", "subtype": "started", "tool_call": {"editTool": {"args": {"path": "foo.vue"}}}}),
                        json.dumps({"type": "tool_call", "subtype": "completed", "tool_call": {"editTool": {"args": {"path": "foo.vue"}}}}),
                        json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "OK"}),
                    ]
                ),
                encoding="utf-8",
            )
            items_cur = parse_task_timeline([ev_cur])
            self.assertEqual([i["kind"] for i in items_cur], ["init", "tool", "result"])
            self.assertIn("foo.vue", items_cur[1]["detail"])

    def test_list_runs_live_detail_and_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            store = RunStore(home_override=home)
            plan = PlanSpec(run_name="demo-ui", tasks=[TaskSpec(id="t1", prompt="do x", workspace=tmp)])
            routes = [
                RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="cursor",
                    model="model-high",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=tmp,
                    primary_repo=tmp,
                    write_repos=["repo"],
                )
            ]
            manifest = store.init_run("run-ui-1", plan, routes, status="completed")
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=3.2,
                changed_files={"repo": ["a.py"]},
            )
            store.save_manifest(manifest)
            store.save_task_diff("run-ui-1", "t1", "diff --git a/a.py b/a.py\n+x=1\n")
            store.save_task_prompt("run-ui-1", "t1", "Prompt text")

            runs = list_runs(limit=10, home_override=home)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["run_id"], "run-ui-1")
            self.assertEqual(runs[0]["completed_count"], 1)

            detail = get_run_live_detail("run-ui-1", home_override=home)
            self.assertTrue(detail["tasks"][0]["has_diff"])
            self.assertEqual(detail["tasks"][0]["repo_roots"], {"repo": tmp})

            art = get_task_artifacts("run-ui-1", "t1", home_override=home)
            self.assertIn("+x=1", art["diff_patch"])
            self.assertEqual(art["prompt"], "Prompt text")

    @unittest.skipUnless(VENV_PYTHON.is_file(), "Requires .venv with mcp installed")
    def test_mcp_stdio_handshake_and_app_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            store = RunStore(home_override=home)
            plan = PlanSpec(run_name="mcp-smoke", tasks=[TaskSpec(id="t1", prompt="x", workspace=tmp)])
            routes = [
                RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="cursor",
                    model="model-high",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=tmp,
                    primary_repo=tmp,
                )
            ]
            store.init_run("run-mcp-1", plan, routes, status="completed")

            env = os.environ.copy()
            env["CASTRUN_HOME"] = str(home)
            env["PYTHONPATH"] = str(REPO_ROOT)
            env["CASTRUN_DISABLE_OVERLAY_AUTOSTART"] = "1"

            requests = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "unittest", "version": "1.0"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "resources/read",
                    "params": {"uri": "ui://castrun/monitor.html"},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "open_monitor", "arguments": {}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "app_list_runs", "arguments": {}},
                },
            ]
            stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
            proc = subprocess.Popen(
                [str(VENV_PYTHON), "-m", "castrun.mcp_server"],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(stdin_payload)
            proc.stdin.flush()

            responses: dict[int, dict[str, object]] = {}
            expected_ids = {1, 2, 3, 4, 5, 6}
            while not expected_ids.issubset(responses.keys()):
                line = proc.stdout.readline()
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                obj = json.loads(stripped)
                if "id" in obj:
                    responses[int(obj["id"])] = obj

            proc.stdin.close()
            stderr_out = proc.stderr.read() if proc.stderr else ""
            rc = proc.wait(timeout=10)
            self.assertEqual(rc, 0, msg=stderr_out)
            self.assertIn(1, responses)
            self.assertIn("resources", responses[1]["result"]["capabilities"])

            tools = {t["name"]: t for t in responses[2]["result"]["tools"]}
            self.assertEqual(tools["open_monitor"]["_meta"]["ui"]["resourceUri"], "ui://castrun/monitor.html")
            self.assertIn("workspace", tools["open_monitor"]["inputSchema"]["properties"])
            entrypoints = tools["open_monitor"]["_meta"]["com.google.antigravity/ui"]["entrypoints"]
            self.assertEqual([e["type"] for e in entrypoints], ["aux_pane", "global"])
            self.assertEqual(tools["app_list_runs"]["_meta"]["ui"]["visibility"], ["app"])
            self.assertIn("workspace_file", tools["app_list_runs"]["inputSchema"]["properties"])
            self.assertIn("workspace_folders", tools["app_list_runs"]["inputSchema"]["properties"])
            external = tools["app_list_external_sessions"]
            self.assertEqual(external["_meta"]["ui"]["visibility"], ["app"])
            self.assertIn("max_age_seconds", external["inputSchema"]["properties"])

            resources = responses[3]["result"]["resources"]
            self.assertEqual(resources[0]["uri"], "ui://castrun/monitor.html")
            self.assertEqual(resources[0]["mimeType"], "text/html;profile=mcp-app")
            self.assertEqual(resources[0]["_meta"]["ui"]["permissions"], {"clipboardWrite": {}})

            res_contents = responses[4]["result"]["contents"][0]
            self.assertEqual(res_contents["mimeType"], "text/html;profile=mcp-app")
            self.assertIn("CastRun Monitor", res_contents["text"])
            self.assertIn("<script>", res_contents["text"])
            self.assertEqual(res_contents["_meta"]["ui"]["permissions"], {"clipboardWrite": {}})

            open_res = responses[5]["result"]
            self.assertFalse(open_res["isError"])
            self.assertEqual(open_res["structuredContent"]["selected_run_id"], "run-mcp-1")
            self.assertIsNone(open_res["structuredContent"]["detail"])
            self.assertTrue(open_res["structuredContent"]["detail_deferred"])
            ws_ctx = open_res["structuredContent"]["workspace_context"]
            self.assertEqual(ws_ctx["workspace_folders"], [])
            self.assertEqual(ws_ctx["matched_project_keys"], [])
            self.assertIsNone(ws_ctx["workspace_label"])

            app_list = responses[6]["result"]
            self.assertEqual(app_list["structuredContent"]["runs"][0]["run_id"], "run-mcp-1")
            self.assertEqual(app_list["structuredContent"]["matched_project_keys"], [])
            self.assertIsNone(app_list["structuredContent"]["workspace_label"])

    @unittest.skipUnless(VENV_PYTHON.is_file(), "Requires .venv with mcp installed")
    def test_mcp_app_list_external_sessions_is_callable(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        import mcp.types as types

        from castrun.mcp_server import build_mcp_server

        sentinel = {"sessions": [{"session_id": "ext-1", "client": "cursor"}]}
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"
            with patch(
                "castrun.mcp_server.list_external_sessions",
                return_value=sentinel,
            ) as mocked:
                server = build_mcp_server(home_override=home, origin="cursor")
                call_handler = server._request_handlers["tools/call"].handler
                result = asyncio.run(
                    call_handler(
                        SimpleNamespace(),
                        types.CallToolRequestParams(
                            name="app_list_external_sessions",
                            arguments={"max_age_seconds": 600},
                        ),
                    )
                )
            self.assertFalse(result.is_error)
            self.assertEqual(result.structured_content["sessions"], sentinel["sessions"])
            self.assertEqual(mocked.call_args.kwargs["max_age_seconds"], 600)
            self.assertEqual(mocked.call_args.kwargs["origin"], "cursor")
            self.assertEqual(mocked.call_args.kwargs["home_override"], home)

    def test_list_runs_resolves_project_grouping_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws_dir = root / "ws-root"
            repo_a = ws_dir / "fe-admin"
            repo_b = root / "standalone-repo"
            ws_dir.mkdir(parents=True)
            repo_a.mkdir(parents=True)
            repo_b.mkdir(parents=True)

            ws_file = ws_dir / "sample-frontend.code-workspace"
            ws_file.write_text(
                json.dumps({"folders": [{"path": "fe-admin"}]}),
                encoding="utf-8",
            )

            from castrun.config import DEFAULT_CONFIG, save_config

            cfg = dict(DEFAULT_CONFIG)
            cfg["workspaces"] = {"sample-ws": {"path": str(ws_file), "track": "default"}}
            save_config(cfg, home_override=home)

            store = RunStore(home_override=home)

            # 1. Configured workspace alias
            plan1 = PlanSpec(run_name="r-alias", tasks=[TaskSpec(id="t1", prompt="x", workspace="sample-ws")])
            route1 = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(ws_file),
                primary_repo=str(repo_a),
                write_repos=["fe-admin"],
            )
            store.init_run("run-grp-1", plan1, [route1], status="completed")

            # 2. Direct sub-repo inside configured .code-workspace -> inherits sample-ws group
            plan2 = PlanSpec(run_name="r-subrepo", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(repo_a))])
            route2 = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(repo_a),
                primary_repo=str(repo_a),
                write_repos=["fe-admin"],
            )
            store.init_run("run-grp-2", plan2, [route2], status="completed")

            # 3. Unconfigured standalone repo -> grouped by directory name
            plan3 = PlanSpec(run_name="r-standalone", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(repo_b))])
            route3 = RouteDecision(
                task_id="t1",
                track="restricted",
                worker="codebuddy",
                model="fast-model",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(repo_b),
                primary_repo=str(repo_b),
                write_repos=["standalone-repo"],
            )
            store.init_run("run-grp-3", plan3, [route3], status="completed")

            runs_by_id = {r["run_id"]: r for r in list_runs(limit=10, home_override=home)}
            self.assertEqual(runs_by_id["run-grp-1"]["project_key"], "ws:sample-ws")
            self.assertEqual(runs_by_id["run-grp-1"]["project_label"], "sample-ws")
            self.assertEqual(runs_by_id["run-grp-1"]["repos"], ["fe-admin"])

            self.assertEqual(runs_by_id["run-grp-2"]["project_key"], "ws:sample-ws")
            self.assertEqual(runs_by_id["run-grp-2"]["project_label"], "sample-ws")

            self.assertEqual(runs_by_id["run-grp-3"]["project_label"], "standalone-repo")
            self.assertEqual(runs_by_id["run-grp-3"]["project_key"], str(repo_b))

            detail2 = get_run_live_detail("run-grp-2", home_override=home)
            self.assertEqual(detail2["project_label"], "sample-ws")

    def test_kill_run_process_archives_zombie_active_run_and_preserves_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            store = RunStore(home_override=home)

            zombie_plan = PlanSpec(run_name="zombie-queued", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))])
            zombie_route = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(root),
                primary_repo=str(root),
                write_repos=["repo"],
            )
            store.init_run("run-zombie-1", zombie_plan, [zombie_route], status="queued")

            res = kill_run_process("run-zombie-1", home_override=home)
            self.assertFalse(res["killed"])
            self.assertTrue(res["archived"])
            self.assertEqual(res["status"], "failed")

            runs = {r["run_id"]: r for r in list_runs(limit=10, home_override=home)}
            self.assertEqual(runs["run-zombie-1"]["status"], "failed")
            self.assertEqual(runs["run-zombie-1"]["failed_count"], 1)

            detail = get_run_live_detail("run-zombie-1", home_override=home)
            self.assertEqual(detail["tasks"][0]["status"], "failed")
            self.assertIn("not running", detail["tasks"][0]["error"])

            done_plan = PlanSpec(run_name="already-done", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))])
            done_manifest = store.init_run("run-done-1", done_plan, [zombie_route], status="completed")
            done_manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=1.0,
            )
            store.save_manifest(done_manifest)

            done_res = kill_run_process("run-done-1", home_override=home)
            self.assertFalse(done_res["killed"])
            self.assertFalse(done_res["archived"])
            self.assertEqual(done_res["status"], "completed")

    def test_resolve_workspace_filter_and_role_exposure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws_dir = root / "ws-root"
            repo_a = ws_dir / "fe-admin"
            repo_sub = repo_a / "packages" / "web"
            repo_dir_ws = root / "dir-ws"
            repo_unconf = root / "unconf-repo"
            ws_dir.mkdir(parents=True)
            repo_sub.mkdir(parents=True)
            repo_dir_ws.mkdir(parents=True)
            repo_unconf.mkdir(parents=True)

            ws_file = ws_dir / "sample-frontend.code-workspace"
            ws_file.write_text(json.dumps({"folders": [{"path": "fe-admin"}]}), encoding="utf-8")

            unconf_ws_file = root / "custom-ws.code-workspace"
            unconf_ws_file.write_text(json.dumps({"folders": [{"path": "unconf-repo"}]}), encoding="utf-8")

            from castrun.config import DEFAULT_CONFIG, save_config

            cfg = dict(DEFAULT_CONFIG)
            cfg["workspaces"] = {
                "sample-ws": {"path": str(ws_file), "track": "default"},
                "dirproj": {"path": str(repo_dir_ws), "track": "default"},
            }
            save_config(cfg, home_override=home)

            # Empty input
            empty = resolve_workspace_filter(None, None, cfg)
            self.assertEqual(empty, {"matched_project_keys": [], "matched_paths": [], "workspace_label": None})

            # Configured .code-workspace file
            by_file = resolve_workspace_filter(str(ws_file), None, cfg)
            self.assertEqual(by_file["matched_project_keys"], ["ws:sample-ws"])
            self.assertIn(str(ws_file), by_file["matched_paths"])
            self.assertIn(str(repo_a), by_file["matched_paths"])
            self.assertEqual(by_file["workspace_label"], "sample-ws")

            # Descendant folder inside configured .code-workspace
            by_sub = resolve_workspace_filter(None, [str(repo_sub)], cfg)
            self.assertEqual(by_sub["matched_project_keys"], ["ws:sample-ws"])
            self.assertIn(str(repo_sub), by_sub["matched_paths"])
            self.assertIn(str(ws_file), by_sub["matched_paths"])
            self.assertEqual(by_sub["workspace_label"], "sample-ws")

            # Configured directory workspace
            by_dir = resolve_workspace_filter(None, [str(repo_dir_ws)], cfg)
            self.assertEqual(by_dir["matched_project_keys"], ["ws:dirproj"])
            self.assertEqual(by_dir["matched_paths"], [str(repo_dir_ws)])
            self.assertEqual(by_dir["workspace_label"], "dirproj")

            # Unconfigured .code-workspace
            by_unconf_ws = resolve_workspace_filter(str(unconf_ws_file), None, cfg)
            self.assertEqual(by_unconf_ws["matched_project_keys"], [str(unconf_ws_file)])
            self.assertIn(str(unconf_ws_file), by_unconf_ws["matched_paths"])
            self.assertIn(str(repo_unconf), by_unconf_ws["matched_paths"])
            self.assertEqual(by_unconf_ws["workspace_label"], "custom-ws")

            # Unconfigured standalone folder via file:// URI
            by_uri = resolve_workspace_filter(None, [repo_unconf.as_uri()], cfg)
            self.assertEqual(by_uri["matched_project_keys"], [str(repo_unconf)])
            self.assertEqual(by_uri["matched_paths"], [str(repo_unconf)])
            self.assertEqual(by_uri["workspace_label"], "unconf-repo")

            # get_run_live_detail role & role_label exposure (route, task fallback, and empty)
            store = RunStore(home_override=home)
            plan = PlanSpec(
                run_name="roles-check",
                tasks=[
                    TaskSpec(
                        id="t-route",
                        prompt="a",
                        workspace="sample-ws",
                        role="builder",
                        depends_on=["t-none"],
                        resource_locks=["repo-write"],
                        read_only=False,
                    ),
                    TaskSpec(
                        id="t-task-only",
                        prompt="b",
                        workspace="sample-ws",
                        role="qa",
                        depends_on=[],
                        resource_locks=["browser"],
                        read_only=True,
                    ),
                    TaskSpec(id="t-none", prompt="c", workspace="sample-ws"),
                ],
            )
            routes = [
                RouteDecision(
                    task_id="t-route",
                    track="default",
                    worker="cursor",
                    model="model-medium",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(ws_file),
                    primary_repo=str(repo_a),
                    role="builder",
                    role_label="一线搬砖侠",
                ),
                RouteDecision(
                    task_id="t-task-only",
                    track="default",
                    worker="cursor",
                    model="model-medium",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(ws_file),
                    primary_repo=str(repo_a),
                ),
                RouteDecision(
                    task_id="t-none",
                    track="default",
                    worker="cursor",
                    model="model-medium",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(ws_file),
                    primary_repo=str(repo_a),
                ),
            ]
            store.init_run("run-roles-1", plan, routes, status="completed")
            detail = get_run_live_detail("run-roles-1", home_override=home)
            by_tid = {t["task_id"]: t for t in detail["tasks"]}
            self.assertEqual(by_tid["t-route"]["role"], "builder")
            self.assertEqual(by_tid["t-route"]["role_label"], "一线搬砖侠")
            self.assertEqual(by_tid["t-route"]["depends_on"], ["t-none"])
            self.assertEqual(by_tid["t-route"]["resource_locks"], ["repo-write"])
            self.assertIs(by_tid["t-route"]["read_only"], False)
            self.assertEqual(by_tid["t-task-only"]["role"], "qa")
            self.assertEqual(by_tid["t-task-only"]["role_label"], "找茬测开")
            self.assertEqual(by_tid["t-task-only"]["depends_on"], [])
            self.assertEqual(by_tid["t-task-only"]["resource_locks"], ["browser"])
            self.assertIs(by_tid["t-task-only"]["read_only"], True)
            self.assertIsNone(by_tid["t-none"]["role"])
            self.assertIsNone(by_tid["t-none"]["role_label"])
            self.assertEqual(by_tid["t-none"]["depends_on"], [])
            self.assertEqual(by_tid["t-none"]["resource_locks"], [])
            self.assertIs(by_tid["t-none"]["read_only"], False)

    def test_list_runs_active_tasks_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            store = RunStore(home_override=home)

            busy_plan = PlanSpec(
                run_name="busy",
                tasks=[
                    TaskSpec(
                        id="t-busy",
                        prompt="work",
                        workspace=str(root),
                        role="builder",
                        depends_on=["t-prev"],
                        resource_locks=["git"],
                        read_only=True,
                    )
                ],
            )
            busy_route = RouteDecision(
                task_id="t-busy",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(root),
                primary_repo=str(root),
                role="builder",
            )
            store.init_run("run-busy", busy_plan, [busy_route], status="running")
            store.save_task_status(
                "run-busy",
                "t-busy",
                {
                    "status": "running",
                    "worker": "cursor",
                    "model": "model-high",
                    "started_at": time.time() - 2,
                    "fallback_from": "antigravity:gemini",
                },
            )
            ev = store.task_dir("run-busy", "t-busy") / "events.jsonl"
            ev.write_text(
                "\n".join(
                    [
                        json.dumps({"event": "init", "init": {"model": "grok", "cwd": str(root)}}),
                        json.dumps(
                            {
                                "event": "step_update",
                                "step_update": {"step_type": "thinking", "text_delta": "look"},
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            done_plan = PlanSpec(
                run_name="done",
                tasks=[
                    TaskSpec(
                        id="t1",
                        prompt="x",
                        workspace=str(root),
                        role="qa",
                        depends_on=["t-prev"],
                    )
                ],
            )
            done_route = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(root),
                primary_repo=str(root),
                role="qa",
            )
            done_manifest = store.init_run("run-done", done_plan, [done_route], status="completed")
            done_manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=1.0,
            )
            store.save_manifest(done_manifest)
            # Historical runs must not need event files to stay empty.
            (store.task_dir("run-done", "t1")).mkdir(parents=True, exist_ok=True)
            (store.task_dir("run-done", "t1") / "events.jsonl").write_text(
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}) + "\n",
                encoding="utf-8",
            )

            runs = {r["run_id"]: r for r in list_runs(limit=10, home_override=home)}
            active = runs["run-busy"]["active_tasks"]
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["role"], "builder")
            self.assertEqual(active[0]["role_label"], "一线搬砖侠")
            self.assertEqual(active[0]["depends_on"], ["t-prev"])
            self.assertEqual(active[0]["resource_locks"], ["git"])
            self.assertIs(active[0]["read_only"], True)
            self.assertEqual(active[0]["status"], "running")
            self.assertEqual(active[0]["fallback_from"], "antigravity:gemini")
            self.assertIs(active[0]["elapsed_frozen"], False)
            self.assertEqual(active[0]["latest_kind"], "thinking")
            self.assertEqual(active[0]["latest_title"], "思考")
            self.assertEqual(runs["run-done"]["active_tasks"], [])

    def test_live_running_status_overrides_stale_skipped_result(self) -> None:
        from castrun.timeline import get_active_resource_locks

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            store = RunStore(home_override=home)
            plan = PlanSpec(
                run_name="stale-resume-ui",
                tasks=[
                    TaskSpec(id="t1", prompt="a", workspace=str(root)),
                    TaskSpec(
                        id="t2",
                        prompt="b",
                        workspace=str(root),
                        depends_on=["t1"],
                        resource_locks=["browser"],
                    ),
                    TaskSpec(
                        id="t3",
                        prompt="c",
                        workspace=str(root),
                        depends_on=["t2"],
                    ),
                    TaskSpec(
                        id="t_fail",
                        prompt="d",
                        workspace=str(root),
                    ),
                    TaskSpec(
                        id="t_real_skip",
                        prompt="e",
                        workspace=str(root),
                        depends_on=["t_fail"],
                    ),
                ],
            )
            routes = [
                RouteDecision(
                    task_id=tid,
                    track="default",
                    worker="antigravity",
                    model="gemini-4-neon-high",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(root),
                    primary_repo=str(root),
                )
                for tid in ("t1", "t2", "t3", "t_fail", "t_real_skip")
            ]
            manifest = store.init_run("run-stale-live", plan, routes, status="running")
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="antigravity",
                model="gemini-4-neon-high",
                duration_seconds=5.0,
            )
            for tid in ("t2", "t3", "t_real_skip"):
                manifest.results[tid] = TaskResult(
                    task_id=tid,
                    status="skipped",
                    worker="antigravity",
                    model="gemini-4-neon-high",
                    error="Skipped because an upstream dependency failed",
                )
            manifest.results["t_fail"] = TaskResult(
                task_id="t_fail",
                status="failed",
                worker="antigravity",
                model="gemini-4-neon-high",
                error="boom",
            )
            store.save_manifest(manifest)
            store.save_runner_pid("run-stale-live", os.getpid())
            store.save_task_status(
                "run-stale-live",
                "t2",
                {
                    "task_id": "t2",
                    "status": "running",
                    "worker": "antigravity",
                    "model": "gemini-4-neon-high",
                    "started_at": time.time() - 12.0,
                    "updated_at": time.time(),
                },
            )
            t2_dir = store.task_dir("run-stale-live", "t2")
            t2_dir.mkdir(parents=True, exist_ok=True)
            (t2_dir / "events.jsonl").write_text(
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {"step_type": "thinking", "text_delta": "working"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            runs = {r["run_id"]: r for r in list_runs(limit=10, home_override=home)}
            entry = runs["run-stale-live"]
            self.assertEqual(entry["completed_count"], 1)
            self.assertEqual(entry["failed_count"], 2)  # t_fail + t_real_skip only
            active_map = {t["task_id"]: t for t in entry["active_tasks"]}
            self.assertEqual(active_map["t1"]["status"], "completed")
            self.assertEqual(active_map["t2"]["status"], "running")
            self.assertEqual(active_map["t2"]["latest_kind"], "thinking")
            self.assertIsNotNone(active_map["t2"]["elapsed_seconds"])
            self.assertEqual(active_map["t3"]["status"], "pending")
            self.assertIsNone(active_map["t3"]["elapsed_seconds"])
            self.assertEqual(active_map["t_fail"]["status"], "failed")
            self.assertEqual(active_map["t_real_skip"]["status"], "skipped")

            detail = get_run_live_detail("run-stale-live", home_override=home)
            detail_map = {t["task_id"]: t for t in detail["tasks"]}
            self.assertEqual(detail_map["t2"]["status"], "running")
            self.assertIsNone(detail_map["t2"]["error"])
            self.assertEqual(detail_map["t3"]["status"], "pending")
            self.assertIsNone(detail_map["t3"]["error"])
            self.assertEqual(detail_map["t_real_skip"]["status"], "skipped")
            self.assertEqual(detail["active_resource_locks"], ["browser"])

            locks = get_active_resource_locks(home_override=home)
            self.assertEqual(
                [(lk["lock"], lk["run_id"], lk["task_id"]) for lk in locks],
                [("browser", "run-stale-live", "t2")],
            )

    def test_ide_bridge_app_list_runs_workspace_filter(self) -> None:
        from castrun.config import DEFAULT_CONFIG, save_config
        from castrun.ide_bridge import handle_request

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws_dir = root / "ws"
            repo_a = ws_dir / "repo-a"
            repo_other = root / "other"
            repo_a.mkdir(parents=True)
            repo_other.mkdir(parents=True)
            ws_file = ws_dir / "demo.code-workspace"
            ws_file.write_text(json.dumps({"folders": [{"path": "repo-a"}]}), encoding="utf-8")

            cfg = dict(DEFAULT_CONFIG)
            cfg["workspaces"] = {"demo": {"path": str(ws_file), "track": "default"}}
            save_config(cfg, home_override=home)

            store = RunStore(home_override=home)
            store.init_run(
                "run-a",
                PlanSpec(run_name="a", tasks=[TaskSpec(id="t1", prompt="x", workspace="demo")]),
                [
                    RouteDecision(
                        task_id="t1",
                        track="default",
                        worker="cursor",
                        model="model-medium",
                        agy_pool=None,
                        isolation="direct",
                        reason="test",
                        workspace_path=str(ws_file),
                        primary_repo=str(repo_a),
                    )
                ],
                status="completed",
            )
            store.init_run(
                "run-b",
                PlanSpec(run_name="b", tasks=[TaskSpec(id="t1", prompt="y", workspace=str(repo_other))]),
                [
                    RouteDecision(
                        task_id="t1",
                        track="default",
                        worker="cursor",
                        model="model-medium",
                        agy_pool=None,
                        isolation="direct",
                        reason="test",
                        workspace_path=str(repo_other),
                        primary_repo=str(repo_other),
                    )
                ],
                status="completed",
            )

            # Backward-compatible no workspace params
            res_empty = handle_request({"id": 1, "method": "app_list_runs", "params": {"limit": 10}}, home_override=home)
            self.assertTrue(res_empty["ok"])
            self.assertEqual(len(res_empty["data"]["runs"]), 2)
            self.assertEqual(res_empty["data"]["matched_project_keys"], [])
            self.assertEqual(res_empty["data"]["matched_paths"], [])
            self.assertIsNone(res_empty["data"]["workspace_label"])

            # With workspace_file + workspace_folders
            res_scoped = handle_request(
                {
                    "id": 2,
                    "method": "app_list_runs",
                    "params": {
                        "limit": 10,
                        "workspace_file": str(ws_file),
                        "workspace_folders": [str(repo_a)],
                    },
                },
                home_override=home,
            )
            self.assertTrue(res_scoped["ok"])
            self.assertEqual(len(res_scoped["data"]["runs"]), 2)
            self.assertEqual(res_scoped["data"]["matched_project_keys"], ["ws:demo"])
            self.assertIn(str(ws_file), res_scoped["data"]["matched_paths"])
            self.assertIn(str(repo_a), res_scoped["data"]["matched_paths"])
            self.assertEqual(res_scoped["data"]["workspace_label"], "demo")

    @unittest.skipUnless(VENV_PYTHON.is_file(), "Requires .venv with mcp installed")
    def test_mcp_open_monitor_workspace_precedence_and_roots_fallback(self) -> None:
        import asyncio
        from types import SimpleNamespace
        import mcp.types as types
        from castrun.config import DEFAULT_CONFIG, save_config
        from castrun.mcp_server import build_mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws_dir = root / "ws"
            repo_a = ws_dir / "fe"
            repo_b = root / "other-proj"
            repo_a.mkdir(parents=True)
            repo_b.mkdir(parents=True)
            ws_file = ws_dir / "sample-ws.code-workspace"
            ws_file.write_text(json.dumps({"folders": [{"path": "fe"}]}), encoding="utf-8")

            cfg = dict(DEFAULT_CONFIG)
            cfg["workspaces"] = {"sample-ws": {"path": str(ws_file), "track": "default"}}
            save_config(cfg, home_override=home)

            server = build_mcp_server(home_override=home)
            call_handler = server._request_handlers["tools/call"].handler

            # 1. No runs + list_roots succeeds
            ctx_roots = SimpleNamespace(
                session=SimpleNamespace(
                    client_capabilities=types.ClientCapabilities(roots=types.RootsCapability()),
                    list_roots=lambda: asyncio.sleep(
                        0, result=types.ListRootsResult(roots=[types.Root(uri=repo_a.as_uri())])
                    ),
                )
            )
            res_roots = asyncio.run(
                call_handler(ctx_roots, types.CallToolRequestParams(name="open_monitor", arguments={}))
            )
            self.assertFalse(res_roots.is_error)
            ctx1 = res_roots.structured_content["workspace_context"]
            self.assertEqual(ctx1["matched_project_keys"], ["ws:sample-ws"])
            self.assertEqual(ctx1["workspace_folders"], [str(repo_a)])
            self.assertEqual(ctx1["workspace_label"], "sample-ws")

            # 2. No runs + list_roots fails -> silently ignored
            async def _boom():
                raise RuntimeError("roots unsupported")

            ctx_fail = SimpleNamespace(
                session=SimpleNamespace(
                    client_capabilities=types.ClientCapabilities(roots=types.RootsCapability()),
                    list_roots=_boom,
                )
            )
            res_fail = asyncio.run(
                call_handler(ctx_fail, types.CallToolRequestParams(name="open_monitor", arguments={}))
            )
            self.assertFalse(res_fail.is_error)
            self.assertEqual(
                res_fail.structured_content["workspace_context"],
                {
                    "workspace_file": None,
                    "workspace_folders": [],
                    "matched_project_keys": [],
                    "matched_paths": [],
                    "workspace_label": None,
                },
            )

            # 3. Seed runs: run-1 belongs to sample-ws, run-2 belongs to other-proj
            store = RunStore(home_override=home)
            store.init_run(
                "run-1",
                PlanSpec(run_name="r1", tasks=[TaskSpec(id="t1", prompt="x", workspace="sample-ws")]),
                [
                    RouteDecision(
                        task_id="t1",
                        track="default",
                        worker="cursor",
                        model="model-medium",
                        agy_pool=None,
                        isolation="direct",
                        reason="test",
                        workspace_path=str(ws_file),
                        primary_repo=str(repo_a),
                    )
                ],
                status="completed",
            )
            store.init_run(
                "run-2",
                PlanSpec(run_name="r2", tasks=[TaskSpec(id="t1", prompt="y", workspace=str(repo_b))]),
                [
                    RouteDecision(
                        task_id="t1",
                        track="default",
                        worker="cursor",
                        model="model-medium",
                        agy_pool=None,
                        isolation="direct",
                        reason="test",
                        workspace_path=str(repo_b),
                        primary_repo=str(repo_b),
                    )
                ],
                status="completed",
            )

            # 3a. No workspace arg, explicit run_id="run-1" -> infers sample-ws
            res_run_id = asyncio.run(
                call_handler(ctx_fail, types.CallToolRequestParams(name="open_monitor", arguments={"run_id": "run-1"}))
            )
            self.assertFalse(res_run_id.is_error)
            ctx_run = res_run_id.structured_content["workspace_context"]
            self.assertEqual(ctx_run["workspace_file"], str(ws_file))
            self.assertEqual(ctx_run["matched_project_keys"], ["ws:sample-ws"])
            self.assertEqual(ctx_run["workspace_label"], "sample-ws")

            # 3b. No workspace arg, no run_id, host roots available -> uses host roots and picks its latest run
            # even when another project's run (run-2) is newer globally.
            run2_manifest_path = store.run_dir("run-2") / "manifest.json"
            run2_manifest = json.loads(run2_manifest_path.read_text(encoding="utf-8"))
            run2_manifest["updated_at"] = "2099-01-01T00:00:00Z"
            run2_manifest_path.write_text(json.dumps(run2_manifest), encoding="utf-8")
            res_roots_with_runs = asyncio.run(
                call_handler(ctx_roots, types.CallToolRequestParams(name="open_monitor", arguments={}))
            )
            self.assertFalse(res_roots_with_runs.is_error)
            self.assertEqual(res_roots_with_runs.structured_content["selected_run_id"], "run-1")
            ctx_roots_runs = res_roots_with_runs.structured_content["workspace_context"]
            self.assertEqual(ctx_roots_runs["matched_project_keys"], ["ws:sample-ws"])
            self.assertEqual(ctx_roots_runs["workspace_label"], "sample-ws")

            # 3b-2. No workspace arg, no run_id, host roots has 0 runs -> keeps workspace scope, no cross-project detail
            empty_proj = root / "empty-proj"
            empty_proj.mkdir(parents=True)
            ctx_empty_root = SimpleNamespace(
                session=SimpleNamespace(
                    client_capabilities=types.ClientCapabilities(roots=types.RootsCapability()),
                    list_roots=lambda: asyncio.sleep(
                        0, result=types.ListRootsResult(roots=[types.Root(uri=empty_proj.as_uri())])
                    ),
                )
            )
            res_empty_root = asyncio.run(
                call_handler(ctx_empty_root, types.CallToolRequestParams(name="open_monitor", arguments={}))
            )
            self.assertFalse(res_empty_root.is_error)
            self.assertIsNone(res_empty_root.structured_content["selected_run_id"])
            self.assertIsNone(res_empty_root.structured_content["detail"])
            self.assertEqual(res_empty_root.structured_content["workspace_context"]["workspace_label"], "empty-proj")

            # 3b-3. No workspace arg, no run_id, no roots -> picks latest run but does NOT lock workspace_context to it
            res_latest = asyncio.run(
                call_handler(ctx_fail, types.CallToolRequestParams(name="open_monitor", arguments={}))
            )
            self.assertFalse(res_latest.is_error)
            self.assertEqual(res_latest.structured_content["selected_run_id"], "run-2")
            self.assertEqual(
                res_latest.structured_content["workspace_context"],
                {
                    "workspace_file": None,
                    "workspace_folders": [],
                    "matched_project_keys": [],
                    "matched_paths": [],
                    "workspace_label": None,
                },
            )

            # 3c. Explicit workspace arg without run_id -> selects matching workspace run instead of newer other-proj
            res_ws_only = asyncio.run(
                call_handler(
                    ctx_fail,
                    types.CallToolRequestParams(
                        name="open_monitor",
                        arguments={"workspace": str(ws_file)},
                    ),
                )
            )
            self.assertFalse(res_ws_only.is_error)
            self.assertEqual(res_ws_only.structured_content["selected_run_id"], "run-1")
            self.assertEqual(res_ws_only.structured_content["workspace_context"]["workspace_label"], "sample-ws")

            # 3d. Explicit workspace arg with explicit run_id -> keeps run_id and overrides workspace_context
            res_explicit = asyncio.run(
                call_handler(
                    ctx_fail,
                    types.CallToolRequestParams(
                        name="open_monitor",
                        arguments={"run_id": "run-2", "workspace": str(ws_file)},
                    ),
                )
            )
            self.assertFalse(res_explicit.is_error)
            self.assertEqual(res_explicit.structured_content["selected_run_id"], "run-2")
            ctx_exp = res_explicit.structured_content["workspace_context"]
            self.assertEqual(ctx_exp["workspace_file"], str(ws_file))
            self.assertEqual(ctx_exp["workspace_folders"], [str(repo_a)])
            self.assertEqual(ctx_exp["matched_project_keys"], ["ws:sample-ws"])
            self.assertEqual(ctx_exp["workspace_label"], "sample-ws")

            # 4. app_list_runs with workspace_file / workspace_folders
            res_app = asyncio.run(
                call_handler(
                    ctx_fail,
                    types.CallToolRequestParams(
                        name="app_list_runs",
                        arguments={"workspace_file": str(ws_file), "workspace_folders": [str(repo_a)]},
                    ),
                )
            )
            self.assertFalse(res_app.is_error)
            self.assertEqual(res_app.structured_content["matched_project_keys"], ["ws:sample-ws"])
            self.assertEqual(res_app.structured_content["workspace_label"], "sample-ws")
            self.assertEqual(len(res_app.structured_content["runs"]), 2)

    @unittest.skipUnless(VENV_PYTHON.is_file(), "Requires .venv with mcp installed")
    def test_mcp_dual_origin_isolation_and_cli_origin(self) -> None:
        import asyncio
        from types import SimpleNamespace
        import mcp.types as types
        from castrun.mcp_server import build_mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"

            agy_store = RunStore(home_override=home, origin="antigravity")
            cb_store = RunStore(home_override=home, origin="codebuddy")

            agy_route = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(root),
                primary_repo=str(root),
            )
            agy_store.init_run(
                "run-agy-only",
                PlanSpec(run_name="agy-only", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))]),
                [agy_route],
                status="running",
            )
            agy_store.save_task_diff("run-agy-only", "t1", "diff --git a/agy.py b/agy.py\n+agy\n")

            cb_route = RouteDecision(
                task_id="t1",
                track="restricted",
                worker="codebuddy",
                model="fast-model",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(root),
                primary_repo=str(root),
            )
            cb_manifest = cb_store.init_run(
                "run-cb-only",
                PlanSpec(run_name="cb-only", tasks=[TaskSpec(id="t1", prompt="y", workspace=str(root))]),
                [cb_route],
                status="completed",
            )
            cb_manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="codebuddy",
                model="fast-model",
                duration_seconds=1.2,
            )
            cb_store.save_manifest(cb_manifest)
            cb_store.save_task_diff("run-cb-only", "t1", "diff --git a/cb.py b/cb.py\n+cb\n")

            server = build_mcp_server(home_override=home, origin="codebuddy")
            call_handler = server._request_handlers["tools/call"].handler
            ctx = SimpleNamespace(session=None)

            # open_monitor returns only codebuddy runs and carries origin="codebuddy"
            res_open = asyncio.run(
                call_handler(ctx, types.CallToolRequestParams(name="open_monitor", arguments={}))
            )
            self.assertFalse(res_open.is_error)
            self.assertEqual(res_open.structured_content["origin"], "codebuddy")
            self.assertEqual(res_open.structured_content["selected_run_id"], "run-cb-only")
            self.assertEqual([r["run_id"] for r in res_open.structured_content["runs"]], ["run-cb-only"])

            # app_list_runs returns only codebuddy runs and carries origin="codebuddy"
            res_app_list = asyncio.run(
                call_handler(ctx, types.CallToolRequestParams(name="app_list_runs", arguments={}))
            )
            self.assertFalse(res_app_list.is_error)
            self.assertEqual(res_app_list.structured_content["origin"], "codebuddy")
            self.assertEqual([r["run_id"] for r in res_app_list.structured_content["runs"]], ["run-cb-only"])

            # list_runs returns only codebuddy runs
            res_list = asyncio.run(
                call_handler(ctx, types.CallToolRequestParams(name="list_runs", arguments={}))
            )
            self.assertFalse(res_list.is_error)
            self.assertEqual([r["run_id"] for r in res_list.structured_content["runs"]], ["run-cb-only"])

            # Cross-origin lookups fail in codebuddy server
            for tool_name, arguments in (
                ("get_run_status", {"run_id": "run-agy-only"}),
                ("inspect_run", {"run_id": "run-agy-only"}),
                ("app_get_run_detail", {"run_id": "run-agy-only"}),
                ("app_get_handoff", {"run_id": "run-agy-only"}),
                ("app_kill_run", {"run_id": "run-agy-only"}),
            ):
                res_err = asyncio.run(
                    call_handler(ctx, types.CallToolRequestParams(name=tool_name, arguments=arguments))
                )
                self.assertTrue(res_err.is_error, f"{tool_name} should fail across origins")

            res_cross_diff = asyncio.run(
                call_handler(
                    ctx,
                    types.CallToolRequestParams(
                        name="app_get_task_diff",
                        arguments={"run_id": "run-agy-only", "task_id": "t1"},
                    ),
                )
            )
            self.assertFalse(res_cross_diff.is_error)
            self.assertEqual(res_cross_diff.structured_content["diff_patch"], "")

            # Own-origin inspection & artifacts succeed
            res_inspect = asyncio.run(
                call_handler(ctx, types.CallToolRequestParams(name="inspect_run", arguments={"run_id": "run-cb-only"}))
            )
            self.assertFalse(res_inspect.is_error)
            self.assertEqual(res_inspect.structured_content["run_id"], "run-cb-only")

            res_own_diff = asyncio.run(
                call_handler(
                    ctx,
                    types.CallToolRequestParams(
                        name="app_get_task_diff",
                        arguments={"run_id": "run-cb-only", "task_id": "t1"},
                    ),
                )
            )
            self.assertFalse(res_own_diff.is_error)
            self.assertIn("+cb", res_own_diff.structured_content["diff_patch"])

            # CLI --home + --origin stdio handshake
            env = os.environ.copy()
            env["PYTHONPATH"] = str(REPO_ROOT)
            env["CASTRUN_DISABLE_OVERLAY_AUTOSTART"] = "1"
            requests = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "unittest", "version": "1.0"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "open_monitor", "arguments": {}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "app_list_runs", "arguments": {}},
                },
            ]
            proc = subprocess.Popen(
                [
                    str(VENV_PYTHON),
                    "-m",
                    "castrun.mcp_server",
                    "--home",
                    str(home),
                    "--origin",
                    "codebuddy",
                ],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write("\n".join(json.dumps(r) for r in requests) + "\n")
            proc.stdin.flush()

            responses: dict[int, dict[str, object]] = {}
            while not {1, 2, 3}.issubset(responses.keys()):
                line = proc.stdout.readline()
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                obj = json.loads(stripped)
                if "id" in obj:
                    responses[int(obj["id"])] = obj

            proc.stdin.close()
            stderr_out = proc.stderr.read() if proc.stderr else ""
            rc = proc.wait(timeout=10)
            self.assertEqual(rc, 0, msg=stderr_out)
            self.assertEqual(responses[2]["result"]["structuredContent"]["origin"], "codebuddy")
            self.assertEqual(responses[2]["result"]["structuredContent"]["selected_run_id"], "run-cb-only")
            self.assertEqual(responses[3]["result"]["structuredContent"]["origin"], "codebuddy")
            self.assertEqual(
                [r["run_id"] for r in responses[3]["result"]["structuredContent"]["runs"]],
                ["run-cb-only"],
            )

    def test_timeline_i18n_title_keys_and_unclassified_project(self) -> None:
        from castrun.i18n import use_lang

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ev = root / "events.jsonl"
            ev.write_text(
                "\n".join(
                    [
                        "not-json-output",
                        json.dumps({"event": "init", "init": {"model": "gemini-flash", "cwd": "/tmp"}}),
                        json.dumps({"event": "step_update", "step_update": {"step_type": "thinking", "text_delta": "raw think"}}),
                        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "raw reply"}}),
                        json.dumps({"event": "step_update", "step_update": {"step_type": "run_command", "state": "running"}}),
                        json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}),
                        json.dumps({"event": "error", "error": {"message": "boom"}}),
                        json.dumps({"type": "system", "subtype": "compact"}),
                        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"path": "a.py"}}]}}),
                        json.dumps({"type": "tool_call", "subtype": "started", "tool_call": {"editTool": {"args": {"path": "b.py"}}}}),
                        json.dumps({"type": "acp_update", "update_type": "plan", "entries": [{"content": "step 1"}]}),
                        json.dumps({"type": "permission_denied", "kind": "write", "title": "Write", "reason": "read_only"}),
                    ]
                ),
                encoding="utf-8",
            )

            expected_keys = [
                ("output", {}, "输出", "Output"),
                ("session_start", {"model": "gemini-flash"}, "会话启动 (gemini-flash)", "Session started (gemini-flash)"),
                ("thinking", {}, "思考", "Thinking"),
                ("reply", {}, "回复", "Reply"),
                ("step", {"name": "run_command"}, "步骤: run_command", "Step: run_command"),
                ("result", {"status": "SUCCESS"}, "结果: SUCCESS", "Result: SUCCESS"),
                ("error", {}, "错误", "Error"),
                ("system", {"name": "compact"}, "系统: compact", "System: compact"),
                ("call_tool", {"name": "Read"}, "调用 Read", "Call Read"),
                ("tool", {"name": "editTool"}, "工具: editTool", "Tool: editTool"),
                ("plan_update", {}, "计划更新", "Plan update"),
                ("permission_blocked", {"name": "Write"}, "权限拦截: Write", "Permission blocked: Write"),
            ]

            with use_lang("zh-CN"):
                zh_items = parse_task_timeline([ev])
            with use_lang("en"):
                en_items = parse_task_timeline([ev])

            self.assertEqual(len(zh_items), len(expected_keys))
            self.assertEqual(len(en_items), len(expected_keys))
            for idx, (key, params, zh_title, en_title) in enumerate(expected_keys):
                self.assertEqual(zh_items[idx]["title_key"], key)
                self.assertEqual(zh_items[idx]["title_params"], params)
                self.assertEqual(zh_items[idx]["title"], zh_title)
                self.assertEqual(en_items[idx]["title_key"], key)
                self.assertEqual(en_items[idx]["title_params"], params)
                self.assertEqual(en_items[idx]["title"], en_title)

            # Raw Worker content must remain untouched across languages
            self.assertEqual(zh_items[0]["detail"], "not-json-output")
            self.assertEqual(en_items[0]["detail"], "not-json-output")
            self.assertEqual(zh_items[2]["detail"], "raw think")
            self.assertEqual(en_items[2]["detail"], "raw think")
            self.assertEqual(zh_items[3]["detail"], "raw reply")
            self.assertEqual(en_items[3]["detail"], "raw reply")

            # Unclassified project metadata
            home = root / ".castrun"
            store = RunStore(home_override=home)
            plan = PlanSpec(run_name="unclassified", tasks=[TaskSpec(id="t1", prompt="x", workspace="")])
            route = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path="",
                primary_repo="",
            )
            store.init_run("run-unclassified", plan, [route], status="completed")

            with use_lang("zh-CN"):
                zh_runs = list_runs(limit=10, home_override=home)
                zh_detail = get_run_live_detail("run-unclassified", home_override=home)
            with use_lang("en"):
                en_runs = list_runs(limit=10, home_override=home)
                en_detail = get_run_live_detail("run-unclassified", home_override=home)

            self.assertEqual(zh_runs[0]["project_key"], "unknown")
            self.assertEqual(zh_runs[0]["project_label_key"], "unclassified_project")
            self.assertEqual(zh_runs[0]["project_label"], "未分类项目")
            self.assertEqual(zh_detail["project_label_key"], "unclassified_project")
            self.assertEqual(zh_detail["project_label"], "未分类项目")

            self.assertEqual(en_runs[0]["project_key"], "unknown")
            self.assertEqual(en_runs[0]["project_label_key"], "unclassified_project")
            self.assertEqual(en_runs[0]["project_label"], "Unclassified project")
            self.assertEqual(en_detail["project_label_key"], "unclassified_project")
            self.assertEqual(en_detail["project_label"], "Unclassified project")

    @unittest.skipUnless(VENV_PYTHON.is_file(), "Requires .venv with mcp installed")
    def test_mcp_open_monitor_fast_deferred_detail_and_historical_run(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        import mcp.types as types

        from castrun.config import DEFAULT_CONFIG, save_config
        from castrun.mcp_server import build_mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            ws_dir = root / "ws"
            repo_old = ws_dir / "legacy-fe"
            repo_new = root / "new-proj"
            repo_old.mkdir(parents=True)
            repo_new.mkdir(parents=True)
            ws_file = ws_dir / "legacy.code-workspace"
            ws_file.write_text(json.dumps({"folders": [{"path": "legacy-fe"}]}), encoding="utf-8")

            cfg = dict(DEFAULT_CONFIG)
            cfg["workspaces"] = {"legacy-ws": {"path": str(ws_file), "track": "default"}}
            save_config(cfg, home_override=home)

            server = build_mcp_server(home_override=home)
            call_handler = server._request_handlers["tools/call"].handler
            ctx = SimpleNamespace(session=None)

            # 1. Empty store -> detail=None, detail_deferred=False, no get_run_live_detail call
            with patch(
                "castrun.mcp_server.get_run_live_detail",
                side_effect=AssertionError("open_monitor must not call get_run_live_detail"),
            ):
                res_empty = asyncio.run(
                    call_handler(ctx, types.CallToolRequestParams(name="open_monitor", arguments={}))
                )
            self.assertFalse(res_empty.is_error)
            self.assertIsNone(res_empty.structured_content["selected_run_id"])
            self.assertIsNone(res_empty.structured_content["detail"])
            self.assertFalse(res_empty.structured_content["detail_deferred"])
            self.assertEqual(res_empty.content[0].text, "Opened CastRun Monitor (no runs found yet).")

            # 2. Seed an old run outside the 30-run window + 31 newer runs
            store = RunStore(home_override=home)
            store.init_run(
                "run-old-outside-30",
                PlanSpec(run_name="old", tasks=[TaskSpec(id="t1", prompt="x", workspace="legacy-ws")]),
                [
                    RouteDecision(
                        task_id="t1",
                        track="default",
                        worker="cursor",
                        model="model-medium",
                        agy_pool=None,
                        isolation="direct",
                        reason="test",
                        workspace_path=str(ws_file),
                        primary_repo=str(repo_old),
                    )
                ],
                status="completed",
            )
            old_m_path = store.run_dir("run-old-outside-30") / "manifest.json"
            old_m = json.loads(old_m_path.read_text(encoding="utf-8"))
            old_m["updated_at"] = "2020-01-01T00:00:00Z"
            old_m_path.write_text(json.dumps(old_m), encoding="utf-8")

            for idx in range(31):
                rid = f"run-new-{idx:02d}"
                store.init_run(
                    rid,
                    PlanSpec(run_name=rid, tasks=[TaskSpec(id="t1", prompt="y", workspace=str(repo_new))]),
                    [
                        RouteDecision(
                            task_id="t1",
                            track="default",
                            worker="cursor",
                            model="model-medium",
                            agy_pool=None,
                            isolation="direct",
                            reason="test",
                            workspace_path=str(repo_new),
                            primary_repo=str(repo_new),
                        )
                    ],
                    status="completed",
                )
                m_path = store.run_dir(rid) / "manifest.json"
                m_obj = json.loads(m_path.read_text(encoding="utf-8"))
                m_obj["updated_at"] = f"2026-01-01T00:00:{idx:02d}Z"
                m_path.write_text(json.dumps(m_obj), encoding="utf-8")

            with patch(
                "castrun.mcp_server.get_run_live_detail",
                side_effect=AssertionError("open_monitor must not call get_run_live_detail"),
            ):
                # 2a. Default open -> picks newest run, detail=None, detail_deferred=True
                res_default = asyncio.run(
                    call_handler(ctx, types.CallToolRequestParams(name="open_monitor", arguments={}))
                )
                self.assertFalse(res_default.is_error)
                self.assertEqual(res_default.structured_content["selected_run_id"], "run-new-30")
                self.assertIsNone(res_default.structured_content["detail"])
                self.assertTrue(res_default.structured_content["detail_deferred"])
                self.assertEqual(
                    res_default.content[0].text,
                    "Opened CastRun Monitor for `run-new-30` (status=completed).",
                )
                self.assertNotIn(
                    "run-old-outside-30",
                    [r["run_id"] for r in res_default.structured_content["runs"]],
                )

                # 2b. Explicit historical run_id outside 30-run window -> validates via manifest & infers workspace
                res_old = asyncio.run(
                    call_handler(
                        ctx,
                        types.CallToolRequestParams(
                            name="open_monitor",
                            arguments={"run_id": "run-old-outside-30"},
                        ),
                    )
                )
                self.assertFalse(res_old.is_error)
                self.assertEqual(res_old.structured_content["selected_run_id"], "run-old-outside-30")
                self.assertIsNone(res_old.structured_content["detail"])
                self.assertTrue(res_old.structured_content["detail_deferred"])
                self.assertEqual(
                    res_old.content[0].text,
                    "Opened CastRun Monitor for `run-old-outside-30` (status=completed).",
                )
                ws_ctx = res_old.structured_content["workspace_context"]
                self.assertEqual(ws_ctx["workspace_file"], str(ws_file))
                self.assertEqual(ws_ctx["matched_project_keys"], ["ws:legacy-ws"])
                self.assertEqual(ws_ctx["workspace_label"], "legacy-ws")

                # 2c. Explicit missing run_id still errors
                res_missing = asyncio.run(
                    call_handler(
                        ctx,
                        types.CallToolRequestParams(
                            name="open_monitor",
                            arguments={"run_id": "run-does-not-exist"},
                        ),
                    )
                )
                self.assertTrue(res_missing.is_error)
                self.assertIn("open_monitor failed", res_missing.content[0].text)

                # 2d. Stale focus run_id falls back to default run cleanly
                focus_path = home / "state" / "monitor_focus.json"
                focus_path.parent.mkdir(parents=True, exist_ok=True)
                focus_path.write_text(
                    json.dumps(
                        {
                            "antigravity_desktop": {
                                "origin": "antigravity",
                                "run_id": "run-deleted-focus",
                                "task_id": None,
                                "open_settings": False,
                                "ts": time.time(),
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                res_focus_fb = asyncio.run(
                    call_handler(ctx, types.CallToolRequestParams(name="open_monitor", arguments={}))
                )
                self.assertFalse(res_focus_fb.is_error)
                self.assertEqual(res_focus_fb.structured_content["selected_run_id"], "run-new-30")
                self.assertIsNone(res_focus_fb.structured_content["detail"])
                self.assertTrue(res_focus_fb.structured_content["detail_deferred"])

    @unittest.skipUnless(VENV_PYTHON.is_file(), "Requires .venv with mcp installed")
    def test_mcp_app_load_katex_bundle_registration_and_loading(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        import mcp.types as types

        from castrun import mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            server = mcp_server.build_mcp_server(home_override=home)
            list_handler = server._request_handlers["tools/list"].handler
            call_handler = server._request_handlers["tools/call"].handler

            listed = asyncio.run(list_handler(SimpleNamespace(), None))
            tools = {t.name: t for t in listed.tools}
            self.assertIn("app_load_katex_bundle", tools)
            self.assertEqual(tools["app_load_katex_bundle"].meta["ui"]["visibility"], ["app"])

            # Fake packaged ui/katex.js to verify load_katex_bundle() mtime cache + tool call
            fake_pkg_dir = root / "pkg"
            (fake_pkg_dir / "ui").mkdir(parents=True)
            fake_katex = fake_pkg_dir / "ui" / "katex.js"
            fake_file = fake_pkg_dir / "mcp_server.py"
            fake_file.write_text("# stub\n", encoding="utf-8")

            with (
                patch.object(mcp_server, "__file__", str(fake_file)),
                patch.object(mcp_server, "_KATEX_CACHE", None),
            ):
                # Missing bundle -> ok=False, js=""
                res_missing = asyncio.run(
                    call_handler(
                        SimpleNamespace(),
                        types.CallToolRequestParams(name="app_load_katex_bundle", arguments={}),
                    )
                )
                self.assertFalse(res_missing.is_error)
                self.assertEqual(res_missing.structured_content, {"ok": False, "js": ""})

                # Present bundle -> ok=True, js=<bundle>
                fake_katex.write_text("window.__castrunKatexApi = { renderToString() {} };\n", encoding="utf-8")
                res_ok = asyncio.run(
                    call_handler(
                        SimpleNamespace(),
                        types.CallToolRequestParams(name="app_load_katex_bundle", arguments={}),
                    )
                )
                self.assertFalse(res_ok.is_error)
                self.assertTrue(res_ok.structured_content["ok"])
                self.assertIn("__castrunKatexApi", res_ok.structured_content["js"])

                # Cache hit returns identical text
                self.assertEqual(mcp_server.load_katex_bundle(), res_ok.structured_content["js"])

    def test_usage_summary_in_timeline_cli_and_audit(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch

        from castrun.audit import _has_token_usage
        from castrun.cli import main as cli_main
        from castrun.usage import has_token_usage

        self.assertIs(_has_token_usage, has_token_usage)
        self.assertTrue(_has_token_usage({"reasoning_tokens": 12}))
        self.assertFalse(_has_token_usage({"thinking_tokens": True}))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            store = RunStore(home_override=home, origin="cursor")
            plan = PlanSpec(
                run_name="usage-summary-demo",
                tasks=[
                    TaskSpec(id="t1", prompt="a", workspace=str(root)),
                    TaskSpec(id="t2", prompt="b", workspace=str(root)),
                ],
            )
            routes = [
                RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="codebuddy",
                    model="fast-model",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(root),
                    primary_repo=str(root),
                ),
                RouteDecision(
                    task_id="t2",
                    track="default",
                    worker="cursor",
                    model="model-high",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(root),
                    primary_repo=str(root),
                ),
            ]
            manifest = store.init_run("run-usage-1", plan, routes, status="completed", origin="cursor")
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="codebuddy",
                model="fast-model",
                duration_seconds=5.0,
                attempts=[
                    {
                        "worker": "codebuddy",
                        "model": "fast-model",
                        "ok": False,
                        "duration_seconds": 1.5,
                        "usage": {"input_tokens": 100, "output_tokens": 20},
                    },
                    {
                        "worker": "codebuddy",
                        "model": "fast-model",
                        "ok": True,
                        "duration_seconds": 3.5,
                        "usage": {
                            "input_tokens": 400,
                            "cache_read_input_tokens": 50,
                            "output_tokens": 80,
                            "reasoning_tokens": 30,
                            "total_cost_usd": 0.05,
                            "usage_source": "codebuddy_session_jsonl",
                        },
                    },
                ],
                usage={
                    "input_tokens": 500,
                    "cache_read_input_tokens": 50,
                    "output_tokens": 100,
                    "thinking_tokens": 40,
                    "reasoning_tokens": 30,
                    "total_cost_usd": 0.05,
                    "num_turns": 2,
                    "usage_source": "codebuddy_session_jsonl",
                },
            )
            manifest.results["t2"] = TaskResult(
                task_id="t2",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=2.0,
                usage={"acp_unavailable": True, "duration_ms": 2000, "num_turns": 1},
            )
            store.save_manifest(manifest)

            # 1. list_runs carries lightweight usage_summary
            runs = list_runs(limit=10, home_override=home, origin="cursor")
            self.assertEqual(len(runs), 1)
            ls_summary = runs[0]["usage_summary"]
            self.assertEqual(
                set(ls_summary.keys()),
                {"has_usage", "tasks_with_usage", "tasks_total", "totals"},
            )
            self.assertTrue(ls_summary["has_usage"])
            self.assertEqual(ls_summary["tasks_with_usage"], 1)
            self.assertEqual(ls_summary["tasks_total"], 2)
            self.assertEqual(ls_summary["totals"]["input_tokens"], 500)
            self.assertEqual(ls_summary["totals"]["output_tokens"], 100)
            self.assertEqual(ls_summary["totals"]["thinking_tokens"], 40)
            self.assertEqual(ls_summary["totals"]["reasoning_tokens"], 30)
            self.assertEqual(ls_summary["totals"]["total_tokens"], 720)

            # 2. get_run_live_detail carries full usage_summary including by_worker
            detail = get_run_live_detail("run-usage-1", home_override=home, origin="cursor")
            det_summary = detail["usage_summary"]
            self.assertTrue(det_summary["has_usage"])
            self.assertEqual(det_summary["tasks_with_usage"], 1)
            self.assertEqual(det_summary["tasks_total"], 2)
            self.assertEqual(det_summary["tasks_unavailable"], 1)
            self.assertEqual(len(det_summary["by_worker"]), 2)
            self.assertEqual(det_summary["by_worker"][0]["worker"], "codebuddy")
            self.assertEqual(det_summary["by_worker"][0]["total_tokens"], 720)

            # 3. CLI inspect & status render run summary, extras, and per-attempt tokens
            with patch.dict(os.environ, {"CASTRUN_HOME": str(home)}, clear=False):
                out_zh = io.StringIO()
                with redirect_stdout(out_zh):
                    rc_zh = cli_main(["inspect", "run-usage-1", "--origin", "cursor", "--lang", "zh-CN"])
                self.assertEqual(rc_zh, 0)
                txt_zh = out_zh.getvalue()
                self.assertIn("Run Token 汇总：total=720", txt_zh)
                self.assertIn("覆盖=1/2", txt_zh)
                self.assertIn("thinking=40", txt_zh)
                self.assertIn("reasoning=30", txt_zh)
                self.assertIn("source=codebuddy_session_jsonl", txt_zh)
                self.assertIn("FAIL 1.5s | in=100 out=20", txt_zh)
                self.assertIn("OK 3.5s | in=400 cache_read=50 out=80 reasoning=30 cost=$0.05 source=codebuddy_session_jsonl", txt_zh)

                out_en = io.StringIO()
                with redirect_stdout(out_en):
                    rc_en = cli_main(["inspect", "run-usage-1", "--origin", "cursor", "--lang", "en"])
                self.assertEqual(rc_en, 0)
                txt_en = out_en.getvalue()
                self.assertIn("Run token summary: total=720", txt_en)
                self.assertIn("coverage=1/2", txt_en)

                out_json = io.StringIO()
                with redirect_stdout(out_json):
                    rc_json = cli_main(["inspect", "run-usage-1", "--origin", "cursor", "--json"])
                self.assertEqual(rc_json, 0)
                parsed_inspect = json.loads(out_json.getvalue())
                self.assertEqual(parsed_inspect["usage_summary"]["totals"]["total_tokens"], 720)

                out_st = io.StringIO()
                with redirect_stdout(out_st):
                    rc_st = cli_main(["status", "run-usage-1", "--origin", "cursor", "--lang", "en"])
                self.assertEqual(rc_st, 0)
                self.assertIn("Token summary: total=720", out_st.getvalue())
                self.assertIn("coverage=1/2", out_st.getvalue())

                # Run without usage omits the status summary line
                empty_plan = PlanSpec(run_name="no-usage", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))])
                empty_route = RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="cursor",
                    model="model-high",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(root),
                    primary_repo=str(root),
                )
                store.init_run("run-no-usage", empty_plan, [empty_route], status="queued", origin="cursor")
                out_st_empty = io.StringIO()
                with redirect_stdout(out_st_empty):
                    rc_empty = cli_main(["status", "run-no-usage", "--origin", "cursor", "--lang", "en"])
                self.assertEqual(rc_empty, 0)
                self.assertNotIn("Token summary:", out_st_empty.getvalue())

    def test_mcp_acceptance_session_and_enriched_handoff(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch
        import mcp.types as types
        from castrun.mcp_server import _tool_definitions, build_mcp_server

        # 1. app_create_acceptance_session tool definition is app-only with required run_id and optional prompt
        tools = {t.name: t for t in _tool_definitions()}
        self.assertIn("app_create_acceptance_session", tools)
        tool_def = tools["app_create_acceptance_session"]
        self.assertEqual(tool_def.meta, {"ui": {"visibility": ["app"]}})
        self.assertEqual(tool_def.input_schema["required"], ["run_id"])
        self.assertIn("run_id", tool_def.input_schema["properties"])
        self.assertIn("prompt", tool_def.input_schema["properties"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "sample-app"
            root.mkdir()
            home = Path(tmp).resolve() / ".castrun"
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
            manifest.antigravity_project_id = "proj-sample-123"
            store.save_manifest(manifest)

            server = build_mcp_server(home_override=home, origin="antigravity")
            call_handler = server._request_handlers["tools/call"].handler
            ctx = SimpleNamespace(session=None)

            # 2. app_get_handoff preserves run_id/handoff_prompt and adds target metadata (redacted)
            fake_secret = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
            with patch(
                "castrun.mcp_server.resolve_run_handoff_target",
                return_value={
                    "target_workspace": str(root),
                    "target_project_label": f"sample-app {fake_secret}",
                    "target_project_id": "proj-sample-123",
                },
            ) as mock_target:
                res_handoff = asyncio.run(
                    call_handler(
                        ctx,
                        types.CallToolRequestParams(
                            name="app_get_handoff",
                            arguments={"run_id": "run-acc-1"},
                        ),
                    )
                )
            self.assertFalse(res_handoff.is_error)
            mock_target.assert_called_once_with(
                "run-acc-1",
                home_override=home,
                origin="antigravity",
            )
            sc = res_handoff.structured_content
            self.assertEqual(sc["run_id"], "run-acc-1")
            self.assertIn("run-acc-1", sc["handoff_prompt"])
            self.assertEqual(sc["target_workspace"], str(root))
            self.assertEqual(sc["target_project_id"], "proj-sample-123")
            self.assertNotIn(fake_secret, sc["target_project_label"])

            # 3. app_create_acceptance_session success + optional prompt + secret redaction
            with patch(
                "castrun.mcp_server.create_manual_acceptance_conversation",
                return_value={
                    "ok": True,
                    "run_id": "run-acc-1",
                    "conversation_id": "conv-1",
                    "project_id": "proj-sample-123",
                    "target_workspace": str(root),
                    "target_project_label": f"label {fake_secret}",
                    "target_project_id": "proj-sample-123",
                },
            ) as mock_create:
                res_ok = asyncio.run(
                    call_handler(
                        ctx,
                        types.CallToolRequestParams(
                            name="app_create_acceptance_session",
                            arguments={"run_id": "run-acc-1", "prompt": "custom prompt"},
                        ),
                    )
                )
            self.assertFalse(res_ok.is_error)
            mock_create.assert_called_once_with(
                "run-acc-1",
                home_override=home,
                origin="antigravity",
                handoff_prompt="custom prompt",
            )
            self.assertTrue(res_ok.structured_content["ok"])
            self.assertEqual(res_ok.structured_content["conversation_id"], "conv-1")
            self.assertNotIn(fake_secret, json.dumps(res_ok.structured_content))
            self.assertNotIn(fake_secret, res_ok.content[0].text)

            # 4. Structured ok=False (e.g. project_id_unresolved) returns non-error structured payload
            with patch(
                "castrun.mcp_server.create_manual_acceptance_conversation",
                return_value={
                    "ok": False,
                    "run_id": "run-acc-1",
                    "reason": "project_id_unresolved",
                    "error": f"unresolved {fake_secret}",
                    "target_workspace": str(root),
                    "target_project_label": "sample-app",
                    "target_project_id": None,
                },
            ):
                res_unres = asyncio.run(
                    call_handler(
                        ctx,
                        types.CallToolRequestParams(
                            name="app_create_acceptance_session",
                            arguments={"run_id": "run-acc-1"},
                        ),
                    )
                )
            self.assertFalse(res_unres.is_error)
            self.assertFalse(res_unres.structured_content["ok"])
            self.assertEqual(res_unres.structured_content["reason"], "project_id_unresolved")
            self.assertNotIn(fake_secret, res_unres.structured_content["error"])

            # 5. Invalid run_id and non-string prompt return tool error
            res_bad_id = asyncio.run(
                call_handler(
                    ctx,
                    types.CallToolRequestParams(
                        name="app_create_acceptance_session",
                        arguments={"run_id": "../evil"},
                    ),
                )
            )
            self.assertTrue(res_bad_id.is_error)

            res_bad_prompt = asyncio.run(
                call_handler(
                    ctx,
                    types.CallToolRequestParams(
                        name="app_create_acceptance_session",
                        arguments={"run_id": "run-acc-1", "prompt": 123},
                    ),
                )
            )
            self.assertTrue(res_bad_prompt.is_error)


if __name__ == "__main__":
    unittest.main()
