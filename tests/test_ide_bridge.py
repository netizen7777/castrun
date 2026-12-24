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


if __name__ == "__main__":
    unittest.main()
