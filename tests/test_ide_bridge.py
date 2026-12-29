"""Tests for the zero-dependency IDE stdio bridge."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun import __version__
from castrun.ide_bridge import ACTIVE_STATUSES, handle_request, serve_stdio
from castrun.models import PlanSpec, RouteDecision, TaskResult, TaskSpec
from castrun.store import RunStore

REPO_ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"


def _route(task_id: str, workspace: str) -> RouteDecision:
    return RouteDecision(
        task_id=task_id,
        track="personal",
        worker="cursor",
        model="auto",
        agy_pool=None,
        isolation="direct",
        reason="test",
        workspace_path=workspace,
        primary_repo=workspace,
        write_repos=["repo"],
    )


def _seed_runs(home: Path, workspace: str) -> tuple[str, str]:
    store = RunStore(home_override=home)
    running_id = "run-bridge-running"
    completed_id = "run-bridge-done"

    running_plan = PlanSpec(
        run_name="demo-running",
        tasks=[TaskSpec(id="t-run", prompt="keep going", workspace=workspace)],
    )
    store.init_run(running_id, running_plan, [_route("t-run", workspace)], status="running")

    done_plan = PlanSpec(
        run_name="demo-done",
        tasks=[TaskSpec(id="t-done", prompt="finish", workspace=workspace, context_files=["docs/spec.md"])],
    )
    manifest = store.init_run(completed_id, done_plan, [_route("t-done", workspace)], status="completed")
    manifest.results["t-done"] = TaskResult(
        task_id="t-done",
        status="completed",
        worker="cursor",
        model="model-high",
        duration_seconds=1.5,
        changed_files={"repo": ["a.py"]},
        verify_exit_code=0,
    )
    store.save_manifest(manifest)
    store.save_task_diff(completed_id, "t-done", "diff --git a/a.py b/a.py\n+hello\n")
    return running_id, completed_id


def _exchange(home: Path, requests: list[dict]) -> list[dict]:
    payload = "".join(json.dumps(req, ensure_ascii=False) + "\n" for req in requests)
    stdout = io.StringIO()
    code = serve_stdio(io.StringIO(payload), stdout, home_override=home)
    if code != 0:
        raise AssertionError(f"serve_stdio exited {code}")
    frames: list[dict] = []
    for line in stdout.getvalue().splitlines():
        if not line.strip():
            continue
        frames.append(json.loads(line))
    return frames


class TestIdeBridge(unittest.TestCase):
    def test_active_statuses_match_monitor(self) -> None:
        self.assertEqual(ACTIVE_STATUSES, frozenset({"queued", "running", "pending"}))

    def test_six_methods_against_temp_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            running_id, completed_id = _seed_runs(home, str(root))

            frames = _exchange(
                home,
                [
                    {"id": 1, "method": "status_summary", "params": {}},
                    {"id": 2, "method": "app_list_runs", "params": {"limit": 30}},
                    {"id": 3, "method": "app_get_run_detail", "params": {"run_id": running_id}},
                    {
                        "id": 4,
                        "method": "app_get_task_diff",
                        "params": {"run_id": completed_id, "task_id": "t-done"},
                    },
                    {"id": 5, "method": "app_get_handoff", "params": {"run_id": completed_id}},
                    {"id": 6, "method": "app_kill_run", "params": {"run_id": running_id}},
                    {"id": 7, "method": "app_kill_run", "params": {"run_id": completed_id}},
                ],
            )
            self.assertEqual(len(frames), 7)
            for idx, frame in enumerate(frames, start=1):
                self.assertEqual(frame["id"], idx)
                self.assertTrue(frame["ok"], frame)
                self.assertIn("data", frame)

            summary = frames[0]["data"]
            self.assertEqual(summary["active_count"], 1)
            self.assertEqual(summary["total_runs"], 2)
            self.assertEqual(
                [row["run_id"] for row in summary["active_runs"]],
                [running_id],
            )
            active = summary["active_runs"][0]
            self.assertEqual(active["run_name"], "demo-running")
            self.assertEqual(active["status"], "running")
            self.assertEqual(active["completed_count"], 0)
            self.assertEqual(active["task_count"], 1)
            self.assertIsInstance(summary["latest_run"], dict)
            self.assertIn(summary["latest_run"]["run_id"], {running_id, completed_id})
            self.assertIn("run_name", summary["latest_run"])
            self.assertIn("status", summary["latest_run"])

            listed = {row["run_id"] for row in frames[1]["data"]["runs"]}
            self.assertEqual(listed, {running_id, completed_id})

            detail = frames[2]["data"]
            self.assertEqual(detail["run_id"], running_id)
            self.assertEqual(detail["status"], "running")
            self.assertEqual(detail["run_name"], "demo-running")
            self.assertEqual(detail["tasks"][0]["task_id"], "t-run")

            diff = frames[3]["data"]
            self.assertEqual(diff["run_id"], completed_id)
            self.assertEqual(diff["task_id"], "t-done")
            self.assertIn("+hello", diff["diff_patch"])

            handoff = frames[4]["data"]
            self.assertEqual(handoff["run_id"], completed_id)
            self.assertIn(completed_id, handoff["handoff_prompt"])
            self.assertIn("demo-done", handoff["handoff_prompt"])

            killed = frames[5]["data"]
            self.assertEqual(killed["run_id"], running_id)
            self.assertFalse(killed["killed"])
            self.assertTrue(killed["archived"])
            self.assertEqual(killed["status"], "failed")

            terminal = frames[6]["data"]
            self.assertEqual(terminal["run_id"], completed_id)
            self.assertFalse(terminal["killed"])
            self.assertFalse(terminal["archived"])
            self.assertEqual(terminal["status"], "completed")

    @unittest.skipUnless(VENV_PYTHON.is_file(), "Requires project .venv python")
    def test_malformed_unknown_missing_then_eof_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            _seed_runs(home, str(root))

            script = "\n".join(
                [
                    "{not-json",
                    "",
                    json.dumps({"id": 2, "method": "no_such_method", "params": {}}),
                    json.dumps({"id": 3, "method": "app_get_run_detail", "params": {}}),
                    json.dumps({"id": 4, "method": "status_summary", "params": {}}),
                ]
            ) + "\n"
            env = os.environ.copy()
            env["PYTHONPATH"] = str(REPO_ROOT)
            proc = subprocess.run(
                [str(VENV_PYTHON), "-m", "castrun.ide_bridge", "--home", str(home)],
                input=script,
                capture_output=True,
                text=True,
                cwd=str(REPO_ROOT),
                env=env,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            raw_lines = [line for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(len(raw_lines), 4, proc.stdout)
            frames = []
            for line in raw_lines:
                parsed = json.loads(line)
                self.assertIsInstance(parsed, dict)
                frames.append(parsed)

            self.assertFalse(frames[0]["ok"])
            self.assertTrue(frames[0].get("error"))
            self.assertEqual(frames[1]["id"], 2)
            self.assertFalse(frames[1]["ok"])
            self.assertTrue(frames[1].get("error"))
            self.assertEqual(frames[2]["id"], 3)
            self.assertFalse(frames[2]["ok"])
            self.assertTrue(frames[2].get("error"))
            self.assertEqual(frames[3]["id"], 4)
            self.assertTrue(frames[3]["ok"])
            self.assertEqual(frames[3]["data"]["active_count"], 1)
            self.assertEqual(frames[3]["data"]["total_runs"], 2)
            self.assertNotIn("Traceback", proc.stdout)

    def test_dual_origin_isolation_for_handle_request_serve_stdio_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"

            agy_store = RunStore(home_override=home, origin="antigravity")
            cb_store = RunStore(home_override=home, origin="codebuddy")

            agy_plan = PlanSpec(run_name="agy-run", tasks=[TaskSpec(id="t-agy", prompt="x", workspace=str(root))])
            agy_manifest = agy_store.init_run("run-agy-1", agy_plan, [_route("t-agy", str(root))], status="running")
            agy_store.save_manifest(agy_manifest)
            agy_store.save_task_diff("run-agy-1", "t-agy", "diff --git a/agy.py b/agy.py\n+agy\n")

            cb_plan = PlanSpec(run_name="cb-run", tasks=[TaskSpec(id="t-cb", prompt="y", workspace=str(root))])
            cb_manifest = cb_store.init_run("run-cb-1", cb_plan, [_route("t-cb", str(root))], status="completed")
            cb_manifest.results["t-cb"] = TaskResult(
                task_id="t-cb",
                status="completed",
                worker="codebuddy",
                model="fast-model",
                duration_seconds=1.0,
            )
            cb_store.save_manifest(cb_manifest)
            cb_store.save_task_diff("run-cb-1", "t-cb", "diff --git a/cb.py b/cb.py\n+cb\n")

            # handle_request isolation for antigravity
            agy_summary = handle_request({"id": 1, "method": "status_summary", "params": {}}, home_override=home, origin="antigravity")
            self.assertTrue(agy_summary["ok"])
            self.assertEqual(agy_summary["data"]["origin"], "antigravity")
            self.assertEqual(agy_summary["data"]["total_runs"], 1)
            self.assertEqual(agy_summary["data"]["active_count"], 1)
            self.assertEqual(agy_summary["data"]["latest_run"]["run_id"], "run-agy-1")

            agy_list = handle_request({"id": 2, "method": "app_list_runs", "params": {"limit": 10}}, home_override=home, origin="antigravity")
            self.assertTrue(agy_list["ok"])
            self.assertEqual(agy_list["data"]["origin"], "antigravity")
            self.assertEqual([r["run_id"] for r in agy_list["data"]["runs"]], ["run-agy-1"])

            # Cross-origin lookup is blocked
            cross_detail = handle_request(
                {"id": 3, "method": "app_get_run_detail", "params": {"run_id": "run-agy-1"}},
                home_override=home,
                origin="codebuddy",
            )
            self.assertFalse(cross_detail["ok"])

            cross_handoff = handle_request(
                {"id": 4, "method": "app_get_handoff", "params": {"run_id": "run-agy-1"}},
                home_override=home,
                origin="codebuddy",
            )
            self.assertFalse(cross_handoff["ok"])

            cross_kill = handle_request(
                {"id": 5, "method": "app_kill_run", "params": {"run_id": "run-agy-1"}},
                home_override=home,
                origin="codebuddy",
            )
            self.assertFalse(cross_kill["ok"])

            cross_diff = handle_request(
                {"id": 6, "method": "app_get_task_diff", "params": {"run_id": "run-agy-1", "task_id": "t-agy"}},
                home_override=home,
                origin="codebuddy",
            )
            self.assertTrue(cross_diff["ok"])
            self.assertEqual(cross_diff["data"]["diff_patch"], "")

            # serve_stdio isolation for codebuddy
            payload = "".join(
                json.dumps(req, ensure_ascii=False) + "\n"
                for req in [
                    {"id": 10, "method": "status_summary", "params": {}},
                    {"id": 11, "method": "app_list_runs", "params": {"limit": 10}},
                    {"id": 12, "method": "app_get_run_detail", "params": {"run_id": "run-cb-1"}},
                    {"id": 13, "method": "app_get_task_diff", "params": {"run_id": "run-cb-1", "task_id": "t-cb"}},
                    {"id": 14, "method": "app_get_handoff", "params": {"run_id": "run-cb-1"}},
                ]
            )
            stdout = io.StringIO()
            rc = serve_stdio(io.StringIO(payload), stdout, home_override=home, origin="codebuddy")
            self.assertEqual(rc, 0)
            frames = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
            self.assertEqual(len(frames), 5)
            self.assertEqual(frames[0]["data"]["origin"], "codebuddy")
            self.assertEqual(frames[0]["data"]["total_runs"], 1)
            self.assertEqual(frames[0]["data"]["active_count"], 0)
            self.assertEqual(frames[0]["data"]["latest_run"]["run_id"], "run-cb-1")
            self.assertEqual(frames[1]["data"]["origin"], "codebuddy")
            self.assertEqual([r["run_id"] for r in frames[1]["data"]["runs"]], ["run-cb-1"])
            self.assertEqual(frames[2]["data"]["run_id"], "run-cb-1")
            self.assertIn("+cb", frames[3]["data"]["diff_patch"])
            self.assertIn("run-cb-1", frames[4]["data"]["handoff_prompt"])

            if VENV_PYTHON.is_file():
                env = os.environ.copy()
                env["PYTHONPATH"] = str(REPO_ROOT)
                proc = subprocess.run(
                    [
                        str(VENV_PYTHON),
                        "-m",
                        "castrun.ide_bridge",
                        "--home",
                        str(home),
                        "--origin",
                        "codebuddy",
                    ],
                    input=json.dumps({"id": 20, "method": "app_list_runs", "params": {}}) + "\n",
                    capture_output=True,
                    text=True,
                    cwd=str(REPO_ROOT),
                    env=env,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                cli_frame = json.loads(proc.stdout.strip())
                self.assertTrue(cli_frame["ok"])
                self.assertEqual(cli_frame["data"]["origin"], "codebuddy")
                self.assertEqual([r["run_id"] for r in cli_frame["data"]["runs"]], ["run-cb-1"])

    def test_app_list_external_sessions_returns_session_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"
            sentinel = {"sessions": [{"session_id": "ext-bridge"}]}
            with patch(
                "castrun.ide_bridge.list_external_sessions",
                return_value=sentinel,
            ) as mocked:
                res = handle_request(
                    {"id": 9, "method": "app_list_external_sessions", "params": {"max_age_seconds": 90}},
                    home_override=home,
                    origin="antigravity",
                )
            self.assertEqual(res["id"], 9)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["data"]["sessions"], sentinel["sessions"])
            self.assertEqual(mocked.call_args.kwargs["max_age_seconds"], 90)
            self.assertEqual(mocked.call_args.kwargs["origin"], "antigravity")
            self.assertEqual(mocked.call_args.kwargs["home_override"], home)

    def test_handle_request_redacts_secrets_in_payload_and_errors(self) -> None:
        fake_key = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
        with patch(
            "castrun.ide_bridge.list_external_sessions",
            return_value={"sessions": [{"session_id": "s1", "title": f"token {fake_key}"}]},
        ):
            res = handle_request({"id": 10, "method": "app_list_external_sessions"})
        self.assertTrue(res["ok"])
        self.assertNotIn(fake_key, json.dumps(res))

        with patch(
            "castrun.ide_bridge.list_external_sessions",
            side_effect=RuntimeError(f"boom {fake_key}"),
        ):
            err_res = handle_request({"id": 11, "method": "app_list_external_sessions"})
        self.assertFalse(err_res["ok"])
        self.assertNotIn(fake_key, err_res["error"])

    def test_app_get_control_state_returns_runtime_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"
            res = handle_request(
                {"id": 12, "method": "app_get_control_state", "params": {}},
                home_override=home,
                origin="antigravity",
            )
        self.assertEqual(res["id"], 12)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["runtime_version"], __version__)
        self.assertIn("pause_writes", res["data"])
        self.assertIn("active_locks", res["data"])
        self.assertIn("resource_locks", res["data"])

    def test_app_create_acceptance_session_and_enriched_handoff(self) -> None:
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
            manifest.antigravity_project_id = "proj-bridge-1"
            store.save_manifest(manifest)

            fake_secret = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"

            # 1. app_get_handoff preserves run_id/handoff_prompt and adds target metadata (redacted)
            with patch(
                "castrun.ide_bridge.resolve_run_handoff_target",
                return_value={
                    "target_workspace": str(root),
                    "target_project_label": f"sample-app {fake_secret}",
                    "target_project_id": "proj-bridge-1",
                },
            ) as mock_target:
                res_handoff = handle_request(
                    {"id": 21, "method": "app_get_handoff", "params": {"run_id": "run-acc-1"}},
                    home_override=home,
                    origin="antigravity",
                )
            self.assertTrue(res_handoff["ok"], res_handoff)
            mock_target.assert_called_once_with(
                "run-acc-1",
                home_override=home,
                origin="antigravity",
            )
            data = res_handoff["data"]
            self.assertEqual(data["run_id"], "run-acc-1")
            self.assertIn("run-acc-1", data["handoff_prompt"])
            self.assertEqual(data["target_workspace"], str(root))
            self.assertEqual(data["target_project_id"], "proj-bridge-1")
            self.assertNotIn(fake_secret, data["target_project_label"])

            # 2. Missing run_id or non-string prompt -> ok=False
            res_missing = handle_request(
                {"id": 22, "method": "app_create_acceptance_session", "params": {}},
                home_override=home,
                origin="antigravity",
            )
            self.assertFalse(res_missing["ok"])
            self.assertIn("run_id", res_missing["error"])

            res_bad_prompt = handle_request(
                {"id": 23, "method": "app_create_acceptance_session", "params": {"run_id": "run-acc-1", "prompt": 42}},
                home_override=home,
                origin="antigravity",
            )
            self.assertFalse(res_bad_prompt["ok"])

            # 3. Valid RPC call forwards arguments and redacts secrets
            with patch(
                "castrun.ide_bridge.create_manual_acceptance_conversation",
                return_value={
                    "ok": True,
                    "run_id": "run-acc-1",
                    "conversation_id": "conv-bridge-1",
                    "project_id": "proj-bridge-1",
                    "target_workspace": str(root),
                    "target_project_label": f"label {fake_secret}",
                    "target_project_id": "proj-bridge-1",
                },
            ) as mock_create:
                res_ok = handle_request(
                    {
                        "id": 24,
                        "method": "app_create_acceptance_session",
                        "params": {"run_id": "run-acc-1", "prompt": "bridge prompt"},
                    },
                    home_override=home,
                    origin="antigravity",
                )
            self.assertTrue(res_ok["ok"], res_ok)
            mock_create.assert_called_once_with(
                "run-acc-1",
                home_override=home,
                origin="antigravity",
                handoff_prompt="bridge prompt",
            )
            self.assertTrue(res_ok["data"]["ok"])
            self.assertEqual(res_ok["data"]["conversation_id"], "conv-bridge-1")
            self.assertNotIn(fake_secret, json.dumps(res_ok))

            # 4. Structured ok=False result is returned cleanly with redaction
            with patch(
                "castrun.ide_bridge.create_manual_acceptance_conversation",
                return_value={
                    "ok": False,
                    "run_id": "run-acc-1",
                    "reason": "ls_unreachable",
                    "error": f"ls down {fake_secret}",
                    "target_workspace": str(root),
                    "target_project_label": "sample-app",
                    "target_project_id": "proj-bridge-1",
                },
            ):
                res_fail = handle_request(
                    {
                        "id": 25,
                        "method": "app_create_acceptance_session",
                        "params": {"run_id": "run-acc-1"},
                    },
                    home_override=home,
                    origin="antigravity",
                )
            self.assertTrue(res_fail["ok"], res_fail)
            self.assertFalse(res_fail["data"]["ok"])
            self.assertEqual(res_fail["data"]["reason"], "ls_unreachable")
            self.assertNotIn(fake_secret, res_fail["data"]["error"])


class TestAntigravityProjectResolver(unittest.TestCase):
    @staticmethod
    def _create_summaries_db(data_dir: Path, rows: list[tuple[str, str, str, str, float]]) -> Path:
        import sqlite3

        db_path = data_dir / "conversation_summaries.db"
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE conversation_summaries (
                    conversation_id TEXT PRIMARY KEY,
                    project_id TEXT,
                    workspace_uris TEXT,
                    source TEXT,
                    last_modified_time REAL
                )
                """
            )
            conn.executemany(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()
        finally:
            conn.close()
        return db_path

    def test_is_valid_antigravity_project_id_filters_placeholders(self) -> None:
        from castrun.ide_bridge import (
            INVALID_ANTIGRAVITY_PROJECT_IDS,
            is_valid_antigravity_project_id,
        )

        self.assertIn("default-cli-project", INVALID_ANTIGRAVITY_PROJECT_IDS)
        self.assertIn("outside-of-project", INVALID_ANTIGRAVITY_PROJECT_IDS)
        self.assertFalse(is_valid_antigravity_project_id(None))
        self.assertFalse(is_valid_antigravity_project_id(""))
        self.assertFalse(is_valid_antigravity_project_id("   "))
        self.assertFalse(is_valid_antigravity_project_id("default-cli-project"))
        self.assertFalse(is_valid_antigravity_project_id("Default-CLI-Project"))
        self.assertFalse(is_valid_antigravity_project_id(" outside-of-project "))
        self.assertTrue(is_valid_antigravity_project_id("proj-sample-app"))

    def test_resolve_antigravity_project_id_filters_cli_and_placeholders(self) -> None:
        from castrun.ide_bridge import resolve_antigravity_project_id

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data_dir = root / "ag-data"
            data_dir.mkdir()
            ws = root / "sample-app"
            ws.mkdir()
            ws_uri = json.dumps([ws.as_uri()])

            self._create_summaries_db(
                data_dir,
                [
                    ("c-cli", "proj-from-cli", ws_uri, "CORTEX_TRAJECTORY_SOURCE_CLI", 900.0),
                    ("c-def", "default-cli-project", ws_uri, "CORTEX_TRAJECTORY_SOURCE_DESKTOP", 800.0),
                    ("c-out", "outside-of-project", ws_uri, "CORTEX_TRAJECTORY_SOURCE_DESKTOP", 700.0),
                    ("c-ok", "proj-desktop-valid", ws_uri, "CORTEX_TRAJECTORY_SOURCE_DESKTOP", 500.0),
                ],
            )
            self.assertEqual(
                resolve_antigravity_project_id(str(ws), data_dir=data_dir),
                "proj-desktop-valid",
            )

    def test_resolve_antigravity_project_id_ranking_tiers_and_mtime_tiebreak(self) -> None:
        from castrun.ide_bridge import resolve_antigravity_project_id

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data_dir = root / "ag-data"
            data_dir.mkdir()
            parent_dir = root / "org"
            target_dir = parent_dir / "sample-app"
            sub_dir = target_dir / "packages" / "web"
            other_a = parent_dir / "other-a"
            other_b = parent_dir / "other-b"
            for d in (sub_dir, other_a, other_b):
                d.mkdir(parents=True)

            # 1) Tier 3 (exact single-folder) beats Tier 2 (multi-folder) and Tier 1 (parent/child),
            #    and breaks ties by last_modified_time DESC.
            self._create_summaries_db(
                data_dir,
                [
                    ("c-tier1", "proj-parent", json.dumps([parent_dir.as_uri()]), "DESKTOP", 999.0),
                    ("c-tier2", "proj-multi", json.dumps([target_dir.as_uri(), other_a.as_uri()]), "DESKTOP", 998.0),
                    ("c-tier3-old", "proj-single-old", json.dumps([target_dir.as_uri()]), "DESKTOP", 100.0),
                    ("c-tier3-new", "proj-single-new", json.dumps([target_dir.as_uri()]), "DESKTOP", 200.0),
                ],
            )
            self.assertEqual(
                resolve_antigravity_project_id(str(target_dir), data_dir=data_dir),
                "proj-single-new",
            )

            # 2) Tier 2 prefers fewer extra folders over newer mtime with more extra folders.
            (data_dir / "conversation_summaries.db").unlink()
            self._create_summaries_db(
                data_dir,
                [
                    ("c-tier1", "proj-parent", json.dumps([parent_dir.as_uri()]), "DESKTOP", 999.0),
                    (
                        "c-tier2-3folders",
                        "proj-multi-3",
                        json.dumps([target_dir.as_uri(), other_a.as_uri(), other_b.as_uri()]),
                        "DESKTOP",
                        900.0,
                    ),
                    (
                        "c-tier2-2folders",
                        "proj-multi-2",
                        json.dumps([target_dir.as_uri(), other_a.as_uri()]),
                        "DESKTOP",
                        100.0,
                    ),
                ],
            )
            self.assertEqual(
                resolve_antigravity_project_id(str(target_dir), data_dir=data_dir),
                "proj-multi-2",
            )

            # 3) Tier 1 prefers longest matched prefix (closer parent/child).
            (data_dir / "conversation_summaries.db").unlink()
            self._create_summaries_db(
                data_dir,
                [
                    ("c-shallow", "proj-root", json.dumps([root.as_uri()]), "DESKTOP", 900.0),
                    ("c-deeper", "proj-target", json.dumps([target_dir.as_uri()]), "DESKTOP", 100.0),
                ],
            )
            self.assertEqual(
                resolve_antigravity_project_id(str(sub_dir), data_dir=data_dir),
                "proj-target",
            )

    def test_resolve_antigravity_project_id_missing_db_or_unmatched(self) -> None:
        from castrun.ide_bridge import resolve_antigravity_project_id

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.assertIsNone(resolve_antigravity_project_id("/Users/demo/sample-app", data_dir=root))


if __name__ == "__main__":
    unittest.main()
