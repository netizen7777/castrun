"""Tests for Monitor config, overlay diagnostics/auth, focus, and owner lease in MCP & IDE bridge."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from castrun.config import atomic_write_json
from castrun.ide_bridge import handle_request, serve_stdio
from castrun.models import PlanSpec, RouteDecision, TaskSpec
from castrun.monitor_config import DEFAULT_MONITOR_CONFIG, save_monitor_config
from castrun.store import RunStore

REPO_ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"

NEW_APP_TOOLS = (
    "app_get_monitor_config",
    "app_update_monitor_config",
    "app_reset_monitor_config",
    "app_get_overlay_diagnostics",
    "app_authorize_overlay_host",
    "app_consume_monitor_focus",
)


def _seed_run(home: Path, workspace: Path, run_id: str, *, origin: str = "cursor") -> None:
    store = RunStore(home_override=home, origin=origin)
    plan = PlanSpec(
        run_name=f"plan-{run_id}",
        tasks=[TaskSpec(id="t1", prompt="do work", workspace=str(workspace))],
    )
    route = RouteDecision(
        task_id="t1",
        track="personal",
        worker="cursor",
        model="auto",
        agy_pool=None,
        isolation="direct",
        reason="test",
        workspace_path=str(workspace),
        primary_repo=str(workspace),
        write_repos=["repo"],
    )
    store.init_run(run_id, plan, [route], status="completed")


def _write_focus(
    home: Path,
    origin: str,
    *,
    run_id: str | None = None,
    task_id: str | None = None,
    open_settings: bool = False,
    ts: float | None = None,
) -> Path:
    path = home / "state" / "monitor_focus.json"
    existing: dict = {}
    if path.is_file():
        existing = json.loads(path.read_text(encoding="utf-8"))
    existing[origin] = {
        "origin": origin,
        "run_id": run_id,
        "task_id": task_id,
        "open_settings": open_settings,
        "ts": time.time() if ts is None else ts,
    }
    atomic_write_json(path, existing)
    return path


@unittest.skipUnless(VENV_PYTHON.is_file(), "Requires .venv with mcp installed")
class TestMcpMonitorConfigAndOverlay(unittest.TestCase):
    def _build_handlers(self, home: Path, origin: str = "cursor"):
        from castrun.mcp_server import build_mcp_server

        server = build_mcp_server(home_override=home, origin=origin)
        list_handler = server._request_handlers["tools/list"].handler
        call_handler = server._request_handlers["tools/call"].handler
        return list_handler, call_handler

    def _call_tool(self, call_handler, name: str, arguments: dict | None = None):
        import mcp.types as types

        return asyncio.run(
            call_handler(
                SimpleNamespace(),
                types.CallToolRequestParams(name=name, arguments=arguments or {}),
            )
        )

    def test_six_new_app_only_tools_registered_with_visibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"
            list_handler, _ = self._build_handlers(home)
            res = asyncio.run(list_handler(SimpleNamespace(), None))
            tools = {tool.name: tool for tool in res.tools}
            for name in NEW_APP_TOOLS:
                self.assertIn(name, tools)
                meta = tools[name].meta
                self.assertIsInstance(meta, dict)
                self.assertEqual(meta["ui"]["visibility"], ["app"])

    def test_config_diagnostics_authorize_and_focus_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            _, call_handler = self._build_handlers(home, origin="cursor")

            # Get default config
            get_res = self._call_tool(call_handler, "app_get_monitor_config")
            self.assertFalse(get_res.is_error)
            self.assertEqual(
                get_res.structured_content["view"]["open_file_column"],
                DEFAULT_MONITOR_CONFIG["view"]["open_file_column"],
            )

            # Update via `patch` wrapper
            upd_res = self._call_tool(
                call_handler,
                "app_update_monitor_config",
                {"patch": {"view": {"hide_thinking": True, "open_file_column": "active"}}},
            )
            self.assertFalse(upd_res.is_error)
            self.assertTrue(upd_res.structured_content["view"]["hide_thinking"])
            self.assertEqual(upd_res.structured_content["view"]["open_file_column"], "active")

            # Update via direct group dict (compat mode)
            upd_direct = self._call_tool(
                call_handler,
                "app_update_monitor_config",
                {"capsule": {"hide_ide_statusbar_when_mounted": True}},
            )
            self.assertFalse(upd_direct.is_error)
            self.assertTrue(upd_direct.structured_content["capsule"]["hide_ide_statusbar_when_mounted"])
            # Earlier field preserved
            self.assertTrue(upd_direct.structured_content["view"]["hide_thinking"])

            # Non-dict `patch` fails cleanly
            bad_patch = self._call_tool(
                call_handler,
                "app_update_monitor_config",
                {"patch": "invalid"},
            )
            self.assertTrue(bad_patch.is_error)

            # Reset config
            reset_res = self._call_tool(call_handler, "app_reset_monitor_config")
            self.assertFalse(reset_res.is_error)
            self.assertFalse(reset_res.structured_content["view"]["hide_thinking"])
            self.assertFalse(reset_res.structured_content["capsule"]["hide_ide_statusbar_when_mounted"])

            # Diagnostics
            fake_diag = {"capsule_enabled": True, "admin_port": 28891, "daemon": {"running": False}, "hosts": []}
            with patch("castrun.mcp_server.get_overlay_diagnostics", return_value=fake_diag) as diag_mock:
                diag_res = self._call_tool(call_handler, "app_get_overlay_diagnostics")
            self.assertFalse(diag_res.is_error)
            self.assertEqual(diag_res.structured_content, fake_diag)
            self.assertEqual(diag_mock.call_args.kwargs["home_override"], home)

            # Authorize host + invalid host
            fake_auth = {"ok": True, "host": "cursor", "patched": True, "requires_restart": True}
            with patch("castrun.mcp_server.authorize_overlay_host", return_value=fake_auth) as auth_mock:
                auth_res = self._call_tool(call_handler, "app_authorize_overlay_host", {"host": "cursor"})
            self.assertFalse(auth_res.is_error)
            self.assertEqual(auth_res.structured_content, fake_auth)
            self.assertEqual(auth_mock.call_args.args[0], "cursor")
            self.assertEqual(auth_mock.call_args.kwargs["home_override"], home)

            bad_auth = self._call_tool(call_handler, "app_authorize_overlay_host", {"host": "  "})
            self.assertTrue(bad_auth.is_error)

            # Focus consume: unexpired consumed once, other origin untouched, expired cleared
            _write_focus(home, "cursor", run_id="run-focus-1", task_id="t1", open_settings=True)
            _write_focus(home, "antigravity", run_id="run-agy-1")
            focus_res = self._call_tool(call_handler, "app_consume_monitor_focus")
            self.assertFalse(focus_res.is_error)
            self.assertEqual(focus_res.structured_content["origin"], "cursor")
            self.assertEqual(focus_res.structured_content["focus"]["run_id"], "run-focus-1")
            self.assertEqual(focus_res.structured_content["focus"]["task_id"], "t1")
            self.assertTrue(focus_res.structured_content["focus"]["open_settings"])

            # Second consume returns None
            focus_again = self._call_tool(call_handler, "app_consume_monitor_focus")
            self.assertFalse(focus_again.is_error)
            self.assertIsNone(focus_again.structured_content["focus"])

            # Other origin still intact
            stored = json.loads((home / "state" / "monitor_focus.json").read_text(encoding="utf-8"))
            self.assertIn("antigravity", stored)

            # Expired focus returns None and is removed
            _write_focus(home, "cursor", run_id="run-stale", ts=time.time() - 120.0)
            expired_res = self._call_tool(call_handler, "app_consume_monitor_focus")
            self.assertFalse(expired_res.is_error)
            self.assertIsNone(expired_res.structured_content["focus"])
            stored_after = json.loads((home / "state" / "monitor_focus.json").read_text(encoding="utf-8"))
            self.assertNotIn("cursor", stored_after)

    def test_open_monitor_attaches_config_and_consumes_focus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            _seed_run(home, root, "run-older", origin="cursor")
            time.sleep(0.02)
            _seed_run(home, root, "run-newer", origin="cursor")
            save_monitor_config({"view": {"hide_thinking": True}}, home_override=home)
            _write_focus(home, "cursor", run_id="run-older", task_id="t1", open_settings=True)

            _, call_handler = self._build_handlers(home, origin="cursor")
            res = self._call_tool(call_handler, "open_monitor")
            self.assertFalse(res.is_error)
            sc = res.structured_content
            self.assertEqual(sc["selected_run_id"], "run-older")
            self.assertTrue(sc["monitor_config"]["view"]["hide_thinking"])
            self.assertEqual(sc["focus"]["run_id"], "run-older")
            self.assertTrue(sc["focus"]["open_settings"])

            # Focus was consumed; next open_monitor gets focus=None and picks latest run
            res2 = self._call_tool(call_handler, "open_monitor")
            self.assertFalse(res2.is_error)
            self.assertIsNone(res2.structured_content["focus"])
            self.assertEqual(res2.structured_content["selected_run_id"], "run-newer")

            # Explicit run_id takes precedence over focus
            _write_focus(home, "cursor", run_id="run-older")
            res3 = self._call_tool(call_handler, "open_monitor", {"run_id": "run-newer"})
            self.assertFalse(res3.is_error)
            self.assertEqual(res3.structured_content["selected_run_id"], "run-newer")
            self.assertEqual(res3.structured_content["focus"]["run_id"], "run-older")

    def test_mcp_serve_stdio_owner_lease_and_autostart_env(self) -> None:
        from castrun import mcp_server

        @asynccontextmanager
        async def _fake_stdio_server():
            yield object(), object()

        fake_server = MagicMock()
        fake_server.create_initialization_options.return_value = {}

        async def _fake_run(*_args, **_kwargs):
            return None

        fake_server.run = _fake_run

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"

            # Enabled -> registers on start and unregisters in finally
            env_on = {k: v for k, v in os.environ.items() if k != "CASTRUN_DISABLE_OVERLAY_AUTOSTART"}
            with (
                patch.dict(os.environ, env_on, clear=True),
                patch("castrun.mcp_server.build_mcp_server", return_value=fake_server),
                patch("castrun.mcp_server.stdio_server", _fake_stdio_server),
                patch("castrun.mcp_server.register_overlay_owner") as reg_mock,
                patch("castrun.mcp_server.unregister_overlay_owner") as unreg_mock,
            ):
                asyncio.run(mcp_server._serve_stdio(home_override=home, origin="cursor"))
            reg_mock.assert_called_once_with("mcp", os.getpid(), home_override=home, spawn_if_needed=True)
            unreg_mock.assert_called_once_with("mcp", os.getpid(), home_override=home)

            # Disabled via CASTRUN_DISABLE_OVERLAY_AUTOSTART=1 -> neither called
            with (
                patch.dict(os.environ, {"CASTRUN_DISABLE_OVERLAY_AUTOSTART": "1"}, clear=False),
                patch("castrun.mcp_server.build_mcp_server", return_value=fake_server),
                patch("castrun.mcp_server.stdio_server", _fake_stdio_server),
                patch("castrun.mcp_server.register_overlay_owner") as reg_mock,
                patch("castrun.mcp_server.unregister_overlay_owner") as unreg_mock,
            ):
                asyncio.run(mcp_server._serve_stdio(home_override=home, origin="cursor"))
            reg_mock.assert_not_called()
            unreg_mock.assert_not_called()


class TestIdeBridgeMonitorConfigAndControl(unittest.TestCase):
    def test_status_summary_includes_config_and_lightweight_mounted_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            save_monitor_config(
                {
                    "capsule": {"enabled": True, "hide_ide_statusbar_when_mounted": True},
                    "view": {"auto_open_on_new_run": True, "open_file_column": "active"},
                },
                home_override=home,
            )
            # Live daemon pid -> mounted_hosts returned (unknown host filtered)
            atomic_write_json(
                home / "overlay-status.json",
                {"pid": os.getpid(), "mounted_hosts": ["cursor", "unknown_host"]},
            )
            with patch(
                "castrun.ide_bridge.get_overlay_diagnostics",
                side_effect=AssertionError("status_summary must not trigger full diagnostics/probes"),
            ):
                t0 = time.monotonic()
                res = handle_request(
                    {"id": 1, "method": "status_summary", "params": {}},
                    home_override=home,
                    origin="cursor",
                )
                elapsed = time.monotonic() - t0
            self.assertTrue(res["ok"], res)
            self.assertLess(elapsed, 0.5)
            data = res["data"]
            self.assertEqual(
                data["monitor_config_summary"],
                {
                    "hide_ide_statusbar_when_mounted": True,
                    "auto_open_on_new_run": True,
                    "open_file_column": "active",
                    "capsule_enabled": True,
                    "language": "auto",
                },
            )
            self.assertEqual(data["overlay_mounted_hosts"], ["cursor"])

            # Dead daemon pid -> empty mounted_hosts
            atomic_write_json(
                home / "overlay-status.json",
                {"pid": 99999999, "mounted_hosts": ["cursor"]},
            )
            res_dead = handle_request(
                {"id": 2, "method": "status_summary", "params": {}},
                home_override=home,
                origin="cursor",
            )
            self.assertTrue(res_dead["ok"])
            self.assertEqual(res_dead["data"]["overlay_mounted_hosts"], [])

    def test_handle_request_new_config_overlay_focus_and_control_methods(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"

            # Config get / patch / direct / error / reset
            r_get = handle_request({"id": 1, "method": "app_get_monitor_config"}, home_override=home)
            self.assertTrue(r_get["ok"])
            self.assertEqual(r_get["data"]["schema_version"], 1)

            r_upd = handle_request(
                {
                    "id": 2,
                    "method": "app_update_monitor_config",
                    "params": {"patch": {"view": {"auto_open_on_new_run": True}}},
                },
                home_override=home,
            )
            self.assertTrue(r_upd["ok"])
            self.assertTrue(r_upd["data"]["view"]["auto_open_on_new_run"])

            r_upd_direct = handle_request(
                {
                    "id": 3,
                    "method": "app_update_monitor_config",
                    "params": {"office": {"dock": "bottom"}},
                },
                home_override=home,
            )
            self.assertTrue(r_upd_direct["ok"])
            self.assertEqual(r_upd_direct["data"]["office"]["dock"], "bottom")
            self.assertTrue(r_upd_direct["data"]["view"]["auto_open_on_new_run"])

            r_bad = handle_request(
                {"id": 4, "method": "app_update_monitor_config", "params": {"patch": 123}},
                home_override=home,
            )
            self.assertFalse(r_bad["ok"])

            r_reset = handle_request({"id": 5, "method": "app_reset_monitor_config"}, home_override=home)
            self.assertTrue(r_reset["ok"])
            self.assertFalse(r_reset["data"]["view"]["auto_open_on_new_run"])
            self.assertEqual(r_reset["data"]["office"]["dock"], "top")

            # Overlay diagnostics & authorize
            fake_diag = {"capsule_enabled": True, "hosts": []}
            with patch("castrun.ide_bridge.get_overlay_diagnostics", return_value=fake_diag):
                r_diag = handle_request({"id": 6, "method": "app_get_overlay_diagnostics"}, home_override=home)
            self.assertTrue(r_diag["ok"])
            self.assertEqual(r_diag["data"], fake_diag)

            fake_auth = {"ok": True, "host": "cursor", "patched": True, "requires_restart": True}
            with patch("castrun.ide_bridge.authorize_overlay_host", return_value=fake_auth) as auth_mock:
                r_auth = handle_request(
                    {"id": 7, "method": "app_authorize_overlay_host", "params": {"host": "cursor"}},
                    home_override=home,
                )
            self.assertTrue(r_auth["ok"])
            self.assertEqual(r_auth["data"], fake_auth)
            self.assertEqual(auth_mock.call_args.args[0], "cursor")

            r_auth_missing = handle_request(
                {"id": 8, "method": "app_authorize_overlay_host", "params": {}},
                home_override=home,
            )
            self.assertFalse(r_auth_missing["ok"])

            # Focus consume
            _write_focus(home, "codebuddy", run_id="run-cb-focus", task_id="t9")
            r_focus = handle_request(
                {"id": 9, "method": "app_consume_monitor_focus"},
                home_override=home,
                origin="codebuddy",
            )
            self.assertTrue(r_focus["ok"])
            self.assertEqual(r_focus["data"]["focus"]["run_id"], "run-cb-focus")

            r_focus_empty = handle_request(
                {"id": 10, "method": "app_consume_monitor_focus"},
                home_override=home,
                origin="codebuddy",
            )
            self.assertTrue(r_focus_empty["ok"])
            self.assertIsNone(r_focus_empty["data"]["focus"])

            # Control bar methods
            r_pause_bad = handle_request(
                {"id": 11, "method": "app_set_pause_writes", "params": {"paused": "yes"}},
                home_override=home,
            )
            self.assertFalse(r_pause_bad["ok"])

            r_pause = handle_request(
                {"id": 12, "method": "app_set_pause_writes", "params": {"paused": True, "reason": "hold"}},
                home_override=home,
                origin="cursor",
            )
            self.assertTrue(r_pause["ok"])
            self.assertTrue(r_pause["data"]["paused"])
            self.assertTrue(r_pause["data"]["pause_writes"]["paused"])
            self.assertEqual(r_pause["data"]["reason"], "hold")

            r_ctrl = handle_request(
                {"id": 13, "method": "app_get_control_state"},
                home_override=home,
                origin="cursor",
            )
            self.assertTrue(r_ctrl["ok"])
            self.assertTrue(r_ctrl["data"]["pause_writes"]["paused"])
            self.assertIsInstance(r_ctrl["data"]["active_locks"], list)
            self.assertIsInstance(r_ctrl["data"]["resource_locks"], list)

            fake_report = {"run_id": "r1", "restored": []}
            with patch("castrun.ide_bridge.DispatcherEngine") as engine_cls:
                engine_cls.return_value.rollback_run.return_value = fake_report
                r_rb = handle_request(
                    {
                        "id": 14,
                        "method": "app_rollback_run",
                        "params": {"run_id": "r1", "task_id": "t1", "repo": "repo-a"},
                    },
                    home_override=home,
                    origin="cursor",
                )
            self.assertTrue(r_rb["ok"])
            self.assertEqual(r_rb["data"], fake_report)
            engine_cls.assert_called_once_with(home_override=home, origin="cursor")
            engine_cls.return_value.rollback_run.assert_called_once_with(
                "r1", task_id="t1", repo="repo-a"
            )

    def test_ide_bridge_serve_stdio_owner_lease_and_autostart_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"

            env_on = {k: v for k, v in os.environ.items() if k != "CASTRUN_DISABLE_OVERLAY_AUTOSTART"}
            with (
                patch.dict(os.environ, env_on, clear=True),
                patch("castrun.ide_bridge.register_overlay_owner") as reg_mock,
                patch("castrun.ide_bridge.unregister_overlay_owner") as unreg_mock,
            ):
                rc = serve_stdio(io.StringIO(""), io.StringIO(""), home_override=home, origin="cursor")
            self.assertEqual(rc, 0)
            reg_mock.assert_called_once_with("ide_bridge", os.getpid(), home_override=home, spawn_if_needed=True)
            unreg_mock.assert_called_once_with("ide_bridge", os.getpid(), home_override=home)

            with (
                patch.dict(os.environ, {"CASTRUN_DISABLE_OVERLAY_AUTOSTART": "1"}, clear=False),
                patch("castrun.ide_bridge.register_overlay_owner") as reg_mock,
                patch("castrun.ide_bridge.unregister_overlay_owner") as unreg_mock,
            ):
                rc2 = serve_stdio(io.StringIO(""), io.StringIO(""), home_override=home, origin="cursor")
            self.assertEqual(rc2, 0)
            reg_mock.assert_not_called()
            unreg_mock.assert_not_called()

    def test_consume_monitor_focus_resolves_antigravity_workspace_from_sqlite_and_mermaid_bundle_loads(self) -> None:
        import sqlite3
        from castrun.ide_bridge import consume_monitor_focus, resolve_antigravity_workspace_folders
        from castrun.mcp_server import load_mermaid_bundle

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"
            ag_dir = Path(tmp) / "ag-data"
            ag_dir.mkdir(parents=True)
            db_path = ag_dir / "conversation_summaries.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE conversation_summaries ("
                "conversation_id TEXT PRIMARY KEY, "
                "project_id TEXT NOT NULL DEFAULT '', "
                "workspace_uris TEXT NOT NULL DEFAULT '', "
                "last_modified_time TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                (
                    "conv-1234-5678",
                    "proj-aaaa-bbbb",
                    '["file:///Users/demo/Projects/castrun"]',
                    "2026-12-23 00:00:00+00:00",
                ),
            )
            conn.commit()
            conn.close()

            self.assertEqual(
                resolve_antigravity_workspace_folders(conversation_id="conv-1234-5678", data_dir=ag_dir),
                ["/Users/demo/Projects/castrun"],
            )
            self.assertEqual(
                resolve_antigravity_workspace_folders(project_id="proj-aaaa-bbbb", data_dir=ag_dir),
                ["/Users/demo/Projects/castrun"],
            )

            focus_path = home / "state" / "monitor_focus.json"
            focus_path.parent.mkdir(parents=True, exist_ok=True)
            focus_path.write_text(
                json.dumps(
                    {
                        "antigravity": {
                            "origin": "antigravity",
                            "run_id": None,
                            "task_id": None,
                            "open_settings": True,
                            "conversation_id": "conv-1234-5678",
                            "project_id": "proj-aaaa-bbbb",
                            "project_label": "[castrun]demo-workspace",
                            "ts": time.time(),
                        }
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"ANTIGRAVITY_DATA_DIR": str(ag_dir)}):
                consumed = consume_monitor_focus(home, "antigravity")
            self.assertIsNotNone(consumed)
            assert consumed is not None
            self.assertTrue(consumed["open_settings"])
            self.assertEqual(consumed["workspace_folders"], ["/Users/demo/Projects/castrun"])

            bundle = load_mermaid_bundle()
            self.assertGreater(len(bundle), 1000)
            self.assertIn("__castrunMermaidApi", bundle)

    def test_antigravity_desktop_focus_isolation_and_sticky_context(self) -> None:
        import sqlite3
        from castrun.ide_bridge import (
            consume_monitor_focus,
            read_antigravity_desktop_context,
        )

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"
            ag_dir = Path(tmp) / "ag-data"
            ag_dir.mkdir(parents=True)
            db_path = ag_dir / "conversation_summaries.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE conversation_summaries ("
                "conversation_id TEXT PRIMARY KEY, "
                "project_id TEXT NOT NULL DEFAULT '', "
                "workspace_uris TEXT NOT NULL DEFAULT '', "
                "last_modified_time TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                (
                    "conv-sample-01",
                    "proj-sample",
                    '["file:///Users/demo/Projects/sample-app"]',
                    "2026-12-23 00:00:00+00:00",
                ),
            )
            conn.commit()
            conn.close()

            state_dir = home / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            (state_dir / "monitor_focus.json").write_text(
                json.dumps(
                    {
                        "antigravity_desktop": {
                            "origin": "antigravity",
                            "host_id": "antigravity_desktop",
                            "run_id": None,
                            "task_id": None,
                            "open_settings": False,
                            "conversation_id": "conv-sample-01",
                            "project_label": "sample-app",
                            "ts": time.time(),
                        }
                    }
                ),
                encoding="utf-8",
            )
            (state_dir / "antigravity_desktop_context.json").write_text(
                json.dumps(
                    {
                        "origin": "antigravity",
                        "host_id": "antigravity_desktop",
                        "conversation_id": "conv-sample-01",
                        "project_label": "sample-app",
                        "ts": time.time(),
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"ANTIGRAVITY_DATA_DIR": str(ag_dir)}):
                # Antigravity IDE bridge (origin="antigravity", no desktop focus_key) MUST NOT steal desktop focus
                ide_res = handle_request(
                    {"id": 1, "method": "app_consume_monitor_focus"},
                    home_override=home,
                    origin="antigravity",
                )
                self.assertTrue(ide_res["ok"])
                self.assertIsNone(ide_res["data"]["focus"])

                # MCP server (focus_key="antigravity_desktop") consumes it cleanly
                desktop_focus = consume_monitor_focus(
                    home,
                    "antigravity",
                    focus_key="antigravity_desktop",
                )
                self.assertIsNotNone(desktop_focus)
                assert desktop_focus is not None
                self.assertEqual(
                    desktop_focus["workspace_folders"],
                    ["/Users/demo/Projects/sample-app"],
                )

                # Sticky desktop context remains readable non-destructively across repeated opens
                ctx1 = read_antigravity_desktop_context(home)
                ctx2 = read_antigravity_desktop_context(home)
                self.assertIsNotNone(ctx1)
                self.assertIsNotNone(ctx2)
                assert ctx1 is not None and ctx2 is not None
                self.assertEqual(ctx1["workspace_folders"], ["/Users/demo/Projects/sample-app"])
                self.assertEqual(ctx2["workspace_folders"], ["/Users/demo/Projects/sample-app"])


if __name__ == "__main__":
    unittest.main()
