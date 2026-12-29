"""Tests for macOS notification, Antigravity auto-handoff API, --detach fix, status, and watch."""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from castrun.audit import audit_conversation
from castrun.cli import (
    HANDOFF_LARGE_DIFF_BYTES,
    HANDOFF_LARGE_DIFF_FILES,
    HANDOFF_LARGE_DIFF_LINES,
    build_handoff,
    main as cli_main,
)
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.i18n import use_lang
from castrun.models import PlanSpec, RouteDecision, RunManifest, TaskResult, TaskSpec
from castrun.notify import (
    create_acceptance_conversation,
    notify_run_complete,
    parse_chat_id,
    resolve_origin,
    send_macos_notification,
)
from castrun.store import RunStore
from castrun.timeline import get_run_live_detail, get_task_artifacts, list_runs
from castrun.worktree import WorktreeManager

_CHAT_ID = "4d13ac0e-f3ae-41a3-9ecf-6fbe51eff75b"


class _MockLSHandler(http.server.BaseHTTPRequestHandler):
    captured: list[dict[str, object]] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        _MockLSHandler.captured.append(
            {
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": json.loads(body),
            }
        )
        resp = json.dumps({"conversation": {"id": "conv-auto-999"}}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class TestNotifyAndDetach(unittest.TestCase):
    def test_send_macos_notification_disable_and_argv(self) -> None:
        with patch.dict(os.environ, {"CASTRUN_DISABLE_NOTIFY": "1"}):
            ok, err = send_macos_notification("t", "s", "m")
            self.assertFalse(ok)
            self.assertEqual(err, "disabled")

        with (
            patch.dict(os.environ, {}, clear=False),
            patch("castrun.notify.sys.platform", "darwin"),
            patch("castrun.notify.subprocess.run") as mock_run,
        ):
            os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
            mock_run.return_value = subprocess.CompletedProcess([], 0, "", "")
            ok, err = send_macos_notification('Title "A"', "Sub", "Msg\nLine2", sound="Glass")
            self.assertTrue(ok)
            self.assertIsNone(err)
            called_argv = mock_run.call_args.args[0]
            self.assertEqual(called_argv[0], "osascript")
            self.assertEqual(called_argv[3:], ['Title "A"', "Sub", "Msg\nLine2", "Glass"])

    def test_create_acceptance_conversation_bypasses_proxy(self) -> None:
        _MockLSHandler.captured = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            manifest = RunManifest(
                run_id="run-123",
                run_name="demo-run",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=PlanSpec(run_name="demo-run", tasks=[]),
            )
            env_patch = {
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}",
                "ANTIGRAVITY_CSRF_TOKEN": "csrf-secret",
                "ANTIGRAVITY_PROJECT_ID": "proj-xyz",
                # Intentionally broken proxy to confirm loopback bypass
                "HTTP_PROXY": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                with use_lang("zh-CN"):
                    conv_id, err = create_acceptance_conversation(manifest, "请验收 run-123", DEFAULT_CONFIG)
                with use_lang("en"):
                    conv_id_en, err_en = create_acceptance_conversation(manifest, "Please review run-123", DEFAULT_CONFIG)
            self.assertIsNone(err)
            self.assertIsNone(err_en)
            self.assertEqual(conv_id, "conv-auto-999")
            self.assertEqual(conv_id_en, "conv-auto-999")
            self.assertEqual(len(_MockLSHandler.captured), 2)
            req = _MockLSHandler.captured[0]
            self.assertEqual(req["path"], "/product.v1.ConversationService/CreateConversation")
            headers = req["headers"]
            assert isinstance(headers, dict)
            self.assertEqual(headers.get("connect-protocol-version"), "1")
            self.assertEqual(headers.get("x-antigravity-csrf-token"), "csrf-secret")
            body = req["body"]
            assert isinstance(body, dict)
            self.assertEqual(body["title"], "验收: demo-run (run-123)")
            self.assertEqual(body["projectId"], "proj-xyz")
            self.assertEqual(body["model"], "flash")
            self.assertEqual(body["prompt"], [{"text": "请验收 run-123"}])
            en_body = _MockLSHandler.captured[1]["body"]
            assert isinstance(en_body, dict)
            self.assertEqual(en_body["title"], "Acceptance: demo-run (run-123)")
        finally:
            server.shutdown()
            server.server_close()

    def test_notify_run_complete_bilingual_banner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(home_override=Path(tmp).resolve() / ".castrun")
            plan = PlanSpec(
                run_name="bilingual-demo",
                tasks=[TaskSpec(id="t1", prompt="x", workspace=tmp)],
            )
            manifest = RunManifest(
                run_id="run-bi",
                run_name="bilingual-demo",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=plan,
                origin="antigravity",
                results={
                    "t1": TaskResult(
                        task_id="t1",
                        status="completed",
                        worker="cursor",
                        model="auto",
                        duration_seconds=4.2,
                        changed_files={"repo": ["a.py", "b.py"]},
                    )
                },
            )
            with (
                patch("castrun.notify.create_acceptance_conversation", return_value=("conv-bi", None)),
                patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner,
            ):
                with use_lang("zh-CN"):
                    notify_run_complete(manifest, "请验收", DEFAULT_CONFIG, True, store)
                zh_call = banner.call_args.kwargs
                self.assertEqual(zh_call["title"], "CastRun 任务完成")
                self.assertEqual(zh_call["subtitle"], "bilingual-demo (completed)")
                self.assertEqual(
                    zh_call["message"],
                    "完成 1/1，失败 0，改动 2 文件，耗时 4.2s｜已自动新建验收会话",
                )

                with use_lang("en"):
                    notify_run_complete(manifest, "Please review", DEFAULT_CONFIG, True, store)
                en_call = banner.call_args.kwargs
                self.assertEqual(en_call["title"], "CastRun Task Complete")
                self.assertEqual(en_call["subtitle"], "bilingual-demo (completed)")
                self.assertEqual(
                    en_call["message"],
                    "Completed 1/1, failed 0, 2 file(s) changed, 4.2s | Auto-created acceptance session",
                )

            manifest.origin = "cursor"
            created = subprocess.CompletedProcess(["agent", "create-chat"], 0, stdout=f"{_CHAT_ID}\n", stderr="")
            with (
                patch("castrun.notify.subprocess.run", return_value=created),
                patch("castrun.notify.subprocess.Popen"),
                patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner,
            ):
                os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                with use_lang("en"):
                    notify_run_complete(manifest, "Please review", DEFAULT_CONFIG, True, store)
                self.assertIn(
                    "Opened acceptance session in Cursor",
                    banner.call_args.kwargs["message"],
                )
            with (
                patch("castrun.notify.subprocess.run", return_value=created),
                patch("castrun.notify.subprocess.Popen", side_effect=OSError("boom")),
                patch("castrun.notify.send_macos_notification", return_value=(True, None)),
            ):
                with use_lang("en"):
                    rec_en = notify_run_complete(manifest, "Please review", DEFAULT_CONFIG, True, store)
                self.assertEqual(rec_en["auto_conversation_error"], "Failed to launch acceptance process: boom")
                with use_lang("zh-CN"):
                    rec_zh = notify_run_complete(manifest, "请验收", DEFAULT_CONFIG, True, store)
                self.assertEqual(rec_zh["auto_conversation_error"], "验收进程启动失败: boom")

    def test_build_handoff_running_vs_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            store = RunStore(home_override=home)
            plan = PlanSpec(
                run_name="handoff-demo",
                tasks=[TaskSpec(id="t1", prompt="x", workspace=tmp, context_files=["/tmp/ctx.md"])],
            )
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
            manifest = store.init_run("r-1", plan, routes, status="queued")
            with patch.dict(os.environ, {"CASTRUN_HOME": str(home)}):
                running_txt = build_handoff("r-1")
                self.assertIn("未完成则等待", running_txt)

                manifest.status = "completed"
                manifest.results["t1"] = TaskResult(
                    task_id="t1",
                    status="completed",
                    worker="cursor",
                    model="model-high",
                    duration_seconds=12.5,
                    changed_files={"repo": ["a.ts"]},
                    verify_exit_code=0,
                )
                store.save_manifest(manifest)
                done_txt = build_handoff("r-1")
                expected_suffix = "" if manifest.origin in ("", "unknown") else f" --origin {manifest.origin}"
                self.assertIn(f"直接运行 `castrun inspect r-1{expected_suffix}`", done_txt)
                self.assertNotIn("未完成则等待", done_txt)
                self.assertIn("改动 1 文件", done_txt)
                self.assertIn("--escalate", done_txt)

                manifest.origin = "cursor"
                store.save_manifest(manifest)
                cursor_txt = build_handoff("r-1")
                self.assertIn(
                    '返工：`castrun resume r-1 <task_id> --prompt "..." --origin cursor`。',
                    cursor_txt,
                )
                self.assertIn("直接运行 `castrun inspect r-1 --origin cursor`", cursor_txt)
                self.assertNotIn("--escalate", cursor_txt)

                manifest.origin = "antigravity"
                store.save_manifest(manifest)
                agy_txt = build_handoff("r-1")
                self.assertIn("直接运行 `castrun inspect r-1 --origin antigravity`", agy_txt)
                self.assertIn("--escalate", agy_txt)

                manifest.origin = "unknown"
                store.save_manifest(manifest)
                unknown_txt = build_handoff("r-1")
                self.assertIn("直接运行 `castrun inspect r-1`", unknown_txt)
                self.assertNotIn("--origin unknown", unknown_txt)

    def test_manifest_origin_defaults_empty_when_missing(self) -> None:
        manifest = RunManifest(
            run_id="run-old",
            run_name="old",
            status="completed",
            created_at="2026-11-26T00:00:00Z",
            updated_at="2026-11-26T00:00:01Z",
            plan=PlanSpec(run_name="old", tasks=[]),
            origin="cursor",
        )
        data = manifest.to_dict()
        self.assertEqual(data["origin"], "cursor")
        del data["origin"]
        self.assertEqual(RunManifest.from_dict(data).origin, "")

    def test_resolve_origin_prefers_antigravity_then_explicit(self) -> None:
        both = {
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1",
            "ANTIGRAVITY_CSRF_TOKEN": "t",
            "CURSOR_AGENT": "1",
            "CURSOR_CONVERSATION_ID": "caller",
        }
        self.assertEqual(resolve_origin(None, both), "antigravity")
        self.assertEqual(resolve_origin("cursor", both), "cursor")
        self.assertEqual(resolve_origin(None, {"CURSOR_CONVERSATION_ID": "caller"}), "cursor")
        self.assertEqual(resolve_origin(None, {}), "unknown")
        self.assertEqual(parse_chat_id(f"noise\n{_CHAT_ID}\n"), _CHAT_ID)

    def test_cursor_origin_does_not_call_antigravity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            workspace = str(Path(tmp).resolve())
            store = RunStore(home_override=home)
            manifest = RunManifest(
                run_id="run-cursor",
                run_name="cursor-demo",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=PlanSpec(run_name="cursor-demo", tasks=[]),
                routes=[
                    RouteDecision(
                        task_id="t1",
                        track="restricted",
                        worker="codebuddy",
                        model="fast-model",
                        agy_pool=None,
                        isolation="direct",
                        reason="test",
                        workspace_path=workspace,
                        primary_repo=workspace,
                    )
                ],
                origin="cursor",
            )
            env = {
                "CURSOR_CONVERSATION_ID": "caller-chat",
                "CURSOR_REQUEST_ID": "req-1",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9",
                "ANTIGRAVITY_CSRF_TOKEN": "csrf",
            }
            created = subprocess.CompletedProcess(
                ["agent", "create-chat"],
                0,
                stdout=f"{_CHAT_ID}\n",
                stderr="",
            )
            with (
                patch.dict(os.environ, env, clear=False),
                patch("castrun.notify.subprocess.run", return_value=created) as create_chat,
                patch("castrun.notify.subprocess.Popen") as popen,
                patch("castrun.notify.urllib.request.build_opener") as opener,
                patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner,
            ):
                os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                record = notify_run_complete(
                    manifest=manifest,
                    handoff_prompt="请验收",
                    config=DEFAULT_CONFIG,
                    is_detached=True,
                    store=store,
                )
            self.assertFalse(opener.called)
            self.assertEqual(create_chat.call_args.args[0], ["agent", "create-chat"])
            self.assertNotIn("CURSOR_CONVERSATION_ID", create_chat.call_args.kwargs["env"])
            argv = popen.call_args.args[0]
            self.assertEqual(argv[:5], ["agent", "--resume", _CHAT_ID, "-p", "--trust"])
            self.assertEqual(argv[5:7], ["--workspace", workspace])
            self.assertEqual(argv[-1], "请验收")
            self.assertNotIn("CURSOR_CONVERSATION_ID", popen.call_args.kwargs["env"])
            self.assertNotIn("CURSOR_REQUEST_ID", popen.call_args.kwargs["env"])
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            self.assertEqual(record["origin"], "cursor")
            self.assertEqual(record["auto_conversation_id"], _CHAT_ID)
            self.assertIsNone(record["auto_conversation_error"])
            self.assertIn("已在 Cursor 开验收会话", banner.call_args.kwargs["message"])

    def test_unknown_origin_skips_acceptance_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(home_override=Path(tmp).resolve() / ".castrun")
            manifest = RunManifest(
                run_id="run-unknown",
                run_name="unknown-demo",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=PlanSpec(run_name="unknown-demo", tasks=[]),
                origin="unknown",
            )
            with (
                patch("castrun.notify.subprocess.run") as create_chat,
                patch("castrun.notify.urllib.request.build_opener") as opener,
                patch("castrun.notify.send_macos_notification", return_value=(True, None)),
            ):
                record = notify_run_complete(
                    manifest=manifest,
                    handoff_prompt="请验收",
                    config=DEFAULT_CONFIG,
                    is_detached=True,
                    store=store,
                )
            self.assertFalse(create_chat.called)
            self.assertFalse(opener.called)
            self.assertEqual(record["origin"], "unknown")
            self.assertIsNone(record["auto_conversation_id"])
            self.assertIsNone(record["auto_conversation_error"])

    def test_antigravity_origin_keeps_existing_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(home_override=Path(tmp).resolve() / ".castrun")
            manifest = RunManifest(
                run_id="run-agy",
                run_name="agy-demo",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=PlanSpec(run_name="agy-demo", tasks=[]),
                origin="antigravity",
            )
            with (
                patch(
                    "castrun.notify.create_acceptance_conversation",
                    return_value=("conv-1", None),
                ) as create,
                patch("castrun.notify.create_cursor_acceptance_conversation") as cursor,
                patch("castrun.notify.send_macos_notification", return_value=(True, None)) as banner,
            ):
                record = notify_run_complete(
                    manifest=manifest,
                    handoff_prompt="请验收",
                    config=DEFAULT_CONFIG,
                    is_detached=True,
                    store=store,
                )
            create.assert_called_once()
            cursor.assert_not_called()
            self.assertEqual(record["auto_conversation_id"], "conv-1")
            self.assertIn("已自动新建验收会话", banner.call_args.kwargs["message"])
            self.assertNotIn("已在 Cursor", banner.call_args.kwargs["message"])

    def test_detach_forwards_origin_to_child(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)
            plan_file = root / "plan.json"
            plan_file.write_text(
                json.dumps(
                    {
                        "run_name": "detach-origin",
                        "tasks": [{"id": "t1", "workspace": str(repo), "worker": "cursor", "prompt": "noop"}],
                    }
                ),
                encoding="utf-8",
            )
            fake = MagicMock()
            fake.pid = 4242
            fake.poll.return_value = None
            real_popen = subprocess.Popen

            def _popen(cmd: list[str], *args: object, **kwargs: object) -> object:
                if isinstance(cmd, list) and "--detached-child" in cmd:
                    return fake
                return real_popen(cmd, *args, **kwargs)  # type: ignore[arg-type]

            buf = io.StringIO()
            with (
                patch.dict(
                    os.environ,
                    {
                        "CASTRUN_HOME": str(home),
                        "CASTRUN_SUBAGENT": "0",
                        "CASTRUN_WORKER": "0",
                    },
                    clear=False,
                ),
                patch("castrun.cli.subprocess.Popen", side_effect=_popen) as popen,
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.cli.time.sleep"),
                contextlib.redirect_stdout(buf),
            ):
                rc = cli_main(["run", str(plan_file), "--detach", "--run-id", "det-origin", "--origin", "cursor"])
            self.assertEqual(rc, 0, msg=buf.getvalue())
            argv = popen.call_args.args[0]
            self.assertIn("--origin", argv)
            self.assertEqual(argv[argv.index("--origin") + 1], "cursor")
            saved = json.loads((home / "runs" / "cursor" / "det-origin" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["origin"], "cursor")

    def test_detach_subprocess_imports_package_and_records_pid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)

            plan_file = root / "plan.json"
            plan_file.write_text(
                json.dumps(
                    {
                        "run_name": "detach-import-check",
                        "tasks": [
                            {
                                "id": "t1",
                                "workspace": str(repo),
                                "worker": "cursor",
                                "prompt": "noop",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["CASTRUN_HOME"] = str(home)
            env["CASTRUN_DISABLE_NOTIFY"] = "1"
            env["CASTRUN_SUBAGENT"] = "0"
            env["CASTRUN_WORKER"] = "0"
            env.pop("PYTHONPATH", None)
            # Put broken PATH first? No, ensure `agent` fails fast inside child if not needed, or let child run
            # Wait: let's inject a fake `agent` in PATH that exits in 1.2s so child stays alive >0.35s and finishes cleanly!
            fake_bin = root / "bin"
            fake_bin.mkdir()
            fake_agy = fake_bin / "agy"
            fake_agy.write_text("#!/bin/sh\necho offline >&2\nexit 1\n", encoding="utf-8")
            fake_agy.chmod(0o755)
            fake_agent = fake_bin / "agent"
            fake_agent.write_text(
                "#!/bin/sh\nsleep 1\n"
                "echo '{\"type\":\"system\",\"subtype\":\"init\",\"session_id\":\"s-det\"}'\n"
                "echo '{\"type\":\"result\",\"subtype\":\"success\",\"is_error\":false,\"result\":\"OK\",\"session_id\":\"s-det\"}'\n",
                encoding="utf-8",
            )
            fake_agent.chmod(0o755)
            repo_root = Path(__file__).resolve().parents[1]
            cli_bin = fake_bin / "castrun"
            cli_bin.write_text(
                f"#!/bin/sh\nexport PYTHONPATH={shlex.quote(str(repo_root))}\n"
                f"exec {shlex.quote(sys.executable)} -m castrun.cli \"$@\"\n",
                encoding="utf-8",
            )
            cli_bin.chmod(0o755)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

            proc = subprocess.run(
                [str(cli_bin), "run", str(plan_file), "--detach", "--run-id", "det-1"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            out = json.loads(proc.stdout)
            det_origin = resolve_origin(None)
            expected_suffix = "" if det_origin == "unknown" else f" --origin {det_origin}"
            self.assertEqual(out["run_id"], "det-1")
            self.assertGreater(out["pid"], 0)
            self.assertEqual(out["status_cmd"], f"castrun status det-1{expected_suffix}")
            self.assertEqual(out["watch_cmd"], f"castrun watch det-1{expected_suffix}")
            self.assertEqual(out["handoff_cmd"], f"castrun handoff det-1{expected_suffix}")
            self.assertTrue((home / "runs" / det_origin / "det-1" / "runner.pid").is_file())

            # Watch until fake agent finishes (~1s)
            watch_proc = subprocess.run(
                [str(cli_bin), "watch", "det-1", "--interval", "0.5"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(watch_proc.returncode, 0, msg=watch_proc.stdout + watch_proc.stderr)
            self.assertIn("执行已结束，状态：completed", watch_proc.stdout)
            log_txt = (home / "runs" / det_origin / "det-1" / "runner.log").read_text(encoding="utf-8")
            self.assertNotIn("ModuleNotFoundError", log_txt)

    def test_status_reads_live_status_and_dead_pid_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            store = RunStore(home_override=home)
            plan = PlanSpec(
                run_name="live-status",
                tasks=[TaskSpec(id="t1", prompt="x", workspace=tmp)],
            )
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
            store.init_run("r-live", plan, routes, status="running")
            store.save_runner_pid("r-live", 999999)
            store.save_task_status(
                "r-live",
                "t1",
                {
                    "task_id": "t1",
                    "status": "running",
                    "worker": "cursor",
                    "model": "model-high",
                    "started_at": time.time() - 5.0,
                },
            )
            ev_path = store.task_dir("r-live", "t1") / "events.jsonl"
            ev_path.write_text(
                '{"type":"assistant","message":{"content":[{"type":"text","text":"Editing foo.ts"}]}}\n',
                encoding="utf-8",
            )
            (store.run_dir("r-live") / "runner.log").write_text("Traceback: boom\n", encoding="utf-8")

            buf = io.StringIO()
            with (
                patch.dict(os.environ, {"CASTRUN_HOME": str(home)}),
                contextlib.redirect_stdout(buf),
            ):
                rc = cli_main(["status", "r-live"])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("running | cursor (model-high)", out)
            self.assertIn("reply: Editing foo.ts", out)
            self.assertIn("dead", out)
            self.assertIn("Traceback: boom", out)

    def test_origin_buckets_strictly_isolate_runs_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            agy_store = RunStore(home_override=home, origin="antigravity")
            cb_store = RunStore(home_override=home, origin="codebuddy")

            agy_plan = PlanSpec(
                run_name="agy-work",
                tasks=[TaskSpec(id="t-agy", prompt="agy task", workspace=str(root))],
            )
            agy_routes = [
                RouteDecision(
                    task_id="t-agy",
                    track="default",
                    worker="antigravity",
                    model="gemini-flash",
                    agy_pool="gemini",
                    isolation="direct",
                    reason="test",
                    workspace_path=str(root),
                    primary_repo=str(root),
                )
            ]
            agy_manifest = agy_store.init_run("run-agy-iso", agy_plan, agy_routes, status="completed")
            agy_res = TaskResult(
                task_id="t-agy",
                status="completed",
                worker="antigravity",
                model="gemini-flash",
                usage={"input_tokens": 1200, "output_tokens": 300},
            )
            agy_manifest.results["t-agy"] = agy_res
            agy_store.save_task_summary("run-agy-iso", agy_res)
            agy_store.save_task_diff("run-agy-iso", "t-agy", "--- a/x\n+++ b/x\n")
            agy_store.save_manifest(agy_manifest)

            cb_plan = PlanSpec(
                run_name="cb-work",
                tasks=[TaskSpec(id="t-cb", prompt="cb task", workspace=str(root))],
            )
            cb_routes = [
                RouteDecision(
                    task_id="t-cb",
                    track="self",
                    worker="codebuddy",
                    model="fast-model",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(root),
                    primary_repo=str(root),
                )
            ]
            cb_manifest = cb_store.init_run("run-cb-iso", cb_plan, cb_routes, status="completed")
            cb_res = TaskResult(
                task_id="t-cb",
                status="completed",
                worker="codebuddy",
                model="fast-model",
                usage={"input_tokens": 5500, "output_tokens": 900},
            )
            cb_manifest.results["t-cb"] = cb_res
            cb_store.save_task_summary("run-cb-iso", cb_res)
            cb_store.save_task_diff("run-cb-iso", "t-cb", "--- a/y\n+++ b/y\n")
            cb_store.save_manifest(cb_manifest)

            # Verify bucketed paths on disk (including WorktreeManager)
            self.assertEqual(agy_manifest.origin, "antigravity")
            self.assertEqual(cb_manifest.origin, "codebuddy")
            self.assertTrue((home / "runs" / "antigravity" / "run-agy-iso" / "manifest.json").is_file())
            self.assertTrue((home / "runs" / "codebuddy" / "run-cb-iso" / "manifest.json").is_file())
            self.assertEqual(
                WorktreeManager(home_override=home, origin="codebuddy").worktree_path(
                    "run-cb-iso", "t-cb", "repo"
                ),
                home / "runs" / "codebuddy" / "run-cb-iso" / "worktrees" / "t-cb" / "repo",
            )
            self.assertEqual([d.name for d in agy_store.iter_run_dirs()], ["run-agy-iso"])
            self.assertEqual([d.name for d in cb_store.iter_run_dirs()], ["run-cb-iso"])

            # Verify list_runs strict isolation
            agy_runs = list_runs(home_override=home, origin="antigravity")
            cb_runs = list_runs(home_override=home, origin="codebuddy")
            self.assertEqual([r["run_id"] for r in agy_runs], ["run-agy-iso"])
            self.assertEqual([r["run_id"] for r in cb_runs], ["run-cb-iso"])

            # Verify get_run_live_detail & get_task_artifacts strict isolation
            self.assertEqual(
                get_run_live_detail("run-agy-iso", home_override=home, origin="antigravity")["run_id"],
                "run-agy-iso",
            )
            self.assertEqual(
                get_run_live_detail("run-cb-iso", home_override=home, origin="codebuddy")["run_id"],
                "run-cb-iso",
            )
            with self.assertRaises(FileNotFoundError):
                get_run_live_detail("run-cb-iso", home_override=home, origin="antigravity")
            with self.assertRaises(FileNotFoundError):
                get_run_live_detail("run-agy-iso", home_override=home, origin="codebuddy")
            self.assertEqual(
                get_task_artifacts("run-cb-iso", "t-cb", home_override=home, origin="antigravity")[
                    "diff_patch"
                ],
                "",
            )
            self.assertIn(
                "+++ b/y",
                get_task_artifacts("run-cb-iso", "t-cb", home_override=home, origin="codebuddy")[
                    "diff_patch"
                ],
            )

            # Verify audit_conversation strict isolation
            brain_dir = root / "brain"
            logs = brain_dir / "conv-iso" / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            (logs / "transcript.jsonl").write_text(
                json.dumps(
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "model": "m",
                        "input_tokens": 100,
                        "cache_read_tokens": 0,
                        "output_tokens": 10,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            agy_audit = audit_conversation(
                "conv-iso", brain_dir=brain_dir, home_override=home, origin="antigravity"
            )
            cb_audit = audit_conversation(
                "conv-iso", brain_dir=brain_dir, home_override=home, origin="codebuddy"
            )
            self.assertEqual([w["run_id"] for w in agy_audit["external_workers"]], ["run-agy-iso"])
            self.assertEqual([w["run_id"] for w in cb_audit["external_workers"]], ["run-cb-iso"])

    def test_engine_run_plan_switches_origin_bucket_when_passed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)

            plan = PlanSpec(
                run_name="origin-switch",
                tasks=[TaskSpec(id="t1", prompt="noop", workspace=str(repo), worker="cursor")],
            )
            fake_proc = MagicMock(
                is_error=False,
                stalled=False,
                rate_limited=False,
                session_id="s-1",
                exit_code=0,
                duration_seconds=0.1,
                response_text="ok",
                error_message=None,
                usage={},
            )

            async def _fake_exec(*args: object, **kwargs: object) -> object:
                return fake_proc

            engine = DispatcherEngine(home_override=home, origin="antigravity")
            with (
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            ):
                manifest = engine.run_plan(plan, run_id="run-switch-1", origin="cursor")

            self.assertEqual(engine.origin, "cursor")
            self.assertEqual(engine.store.origin, "cursor")
            self.assertEqual(engine.wt_manager.origin, "cursor")
            self.assertEqual(manifest.origin, "cursor")
            self.assertTrue((home / "runs" / "cursor" / "run-switch-1" / "manifest.json").is_file())
            self.assertFalse((home / "runs" / "antigravity" / "run-switch-1" / "manifest.json").exists())

    def test_cli_missing_run_suggests_other_origin_bucket(self) -> None:
        from castrun.cli import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            store = RunStore(home_override=home, origin="antigravity")
            plan = PlanSpec(
                run_name="cross-bucket-hint",
                tasks=[TaskSpec(id="t1", prompt="x", workspace=tmp)],
            )
            store.init_run("run-agy-only", plan, [], status="completed")

            clean_env = {"CASTRUN_HOME": str(home), "CASTRUN_ORIGIN": "unknown"}
            err_buf = io.StringIO()
            with (
                patch.dict(os.environ, clean_env, clear=False),
                patch("sys.stderr", err_buf),
            ):
                rc = cli_main(["status", "run-agy-only"])
            self.assertEqual(rc, 1)
            err_txt = err_buf.getvalue()
            self.assertIn("antigravity", err_txt)
            self.assertIn("castrun status run-agy-only --origin antigravity", err_txt)

    def test_build_handoff_qa_artifacts_summary_and_zero_regression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            store = RunStore(home_override=home, origin="antigravity")

            # 1. No QA tasks -> no QA section emitted (zero regression)
            plain_plan = PlanSpec(
                run_name="plain-no-qa",
                tasks=[TaskSpec(id="impl", role="builder", prompt="code", workspace=tmp)],
            )
            plain_manifest = store.init_run("r-no-qa", plain_plan, [], status="completed", origin="antigravity")
            plain_manifest.results["impl"] = TaskResult(
                task_id="impl",
                status="completed",
                worker="cursor",
                model="auto",
                duration_seconds=8.0,
                changed_files={"app": ["src/index.ts"]},
                verify_exit_code=0,
            )
            store.save_manifest(plain_manifest)
            plain_txt = build_handoff("r-no-qa", home_override=home, origin="antigravity")
            self.assertNotIn("QA 验收产物", plain_txt)

            # 2. Successful QA task -> QA section with report.md, screenshot dir, normal review hint
            ok_plan = PlanSpec(
                run_name="with-qa-ok",
                tasks=[
                    TaskSpec(id="impl", role="builder", prompt="code", workspace=tmp),
                    TaskSpec(id="qa-verify", role="qa", prompt="verify", workspace=tmp, depends_on=["impl"]),
                ],
            )
            ok_manifest = store.init_run("r-qa-ok", ok_plan, [], status="completed", origin="antigravity")
            ok_manifest.results["impl"] = TaskResult(
                task_id="impl",
                status="completed",
                worker="cursor",
                model="auto",
                duration_seconds=10.0,
                changed_files={"app": ["src/index.ts"]},
                verify_exit_code=0,
            )
            ok_manifest.results["qa-verify"] = TaskResult(
                task_id="qa-verify",
                status="completed",
                worker="antigravity",
                model="gemini-flash",
                duration_seconds=24.5,
                response_summary="L0+L1 验收通过，无阻塞、0 个缺陷。",
                changed_files={
                    "app": [
                        ".qa-artifacts/20261221-login/report.md",
                        ".qa-artifacts/20261221-login/screenshots/01-home.png",
                    ]
                },
                verify_exit_code=0,
            )
            store.save_manifest(ok_manifest)
            ok_txt = build_handoff("r-qa-ok", home_override=home, origin="antigravity")
            self.assertIn("**QA 验收产物**", ok_txt)
            self.assertIn("`qa-verify`: 状态 `completed`，耗时 24.5s", ok_txt)
            self.assertIn("app:.qa-artifacts/20261221-login/report.md", ok_txt)
            self.assertIn("app:.qa-artifacts/20261221-login/screenshots/", ok_txt)
            self.assertIn("复核提示：请查阅上述 `report.md` 及截屏目录确认页面验收结果。", ok_txt)
            self.assertNotIn("拆分修复任务", ok_txt)

            # 3. Blocked / failed QA task (and detection via .qa-artifacts/ in changed_files even without role="qa")
            blocked_plan = PlanSpec(
                run_name="with-qa-blocked",
                tasks=[TaskSpec(id="e2e-check", prompt="browser check", workspace=tmp)],
            )
            blocked_manifest = store.init_run(
                "r-qa-blocked", blocked_plan, [], status="completed_with_errors", origin="antigravity"
            )
            blocked_manifest.results["e2e-check"] = TaskResult(
                task_id="e2e-check",
                status="verify_failed",
                worker="antigravity",
                model="gemini-flash",
                duration_seconds=15.2,
                response_summary="遇到登录门禁阻塞，另发现缺陷 D01。",
                changed_files={
                    "app": [
                        ".qa-artifacts/20261221-login/report.md",
                        ".qa-artifacts/20261221-login/blocked.png",
                    ]
                },
                verify_exit_code=1,
            )
            store.save_manifest(blocked_manifest)
            blocked_txt = build_handoff("r-qa-blocked", home_override=home, origin="antigravity")
            self.assertIn("**QA 验收产物**", blocked_txt)
            self.assertIn("`e2e-check`: 状态 `verify_failed`，耗时 15.2s", blocked_txt)
            self.assertIn("app:.qa-artifacts/20261221-login/report.md", blocked_txt)
            self.assertIn("app:.qa-artifacts/20261221-login/", blocked_txt)
            self.assertIn("查看 `report.md` 中的阻塞说明，或按缺陷编号", blocked_txt)

            # 4. Completed QA task whose summary reports defects still surfaces fix-split prompt
            defect_manifest = store.init_run(
                "r-qa-defect", ok_plan, [], status="completed", origin="antigravity"
            )
            defect_manifest.results["qa-verify"] = TaskResult(
                task_id="qa-verify",
                status="completed",
                worker="antigravity",
                model="gemini-flash",
                duration_seconds=19.0,
                response_summary="页面验收完成，发现缺陷 D01（按钮重叠）与 D02（分页失效）。",
                changed_files={"app": [".qa-artifacts/20261221-list/report.md"]},
                verify_exit_code=0,
            )
            store.save_manifest(defect_manifest)
            defect_txt = build_handoff("r-qa-defect", home_override=home, origin="antigravity")
            self.assertIn("**QA 验收产物**", defect_txt)
            self.assertIn("按缺陷编号", defect_txt)


class _AuthFailLSHandler(http.server.BaseHTTPRequestHandler):
    status_code: int = 401
    echo_csrf: bool = False
    hits: int = 0

    def do_POST(self) -> None:  # noqa: N802
        _AuthFailLSHandler.hits += 1
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        token = self.headers.get("x-antigravity-csrf-token", "")
        msg = f"unauthorized token={token}" if _AuthFailLSHandler.echo_csrf else "unauthorized"
        body = msg.encode("utf-8")
        self.send_response(_AuthFailLSHandler.status_code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class TestAntigravityHubDiscoveryAndRouting(unittest.TestCase):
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

    def test_discover_live_antigravity_hub_endpoints_filters_dead_and_sorts(self) -> None:
        from castrun.notify import discover_live_antigravity_hub_endpoints

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp).resolve()
            daemon_dir = data_dir / "daemon"
            daemon_dir.mkdir(parents=True)

            # Dead PID -> skipped
            (daemon_dir / "hub_dead.json").write_text(
                json.dumps({"pid": 1111, "httpPort": 41001, "csrfToken": "tok-dead", "subclientType": "hub"}),
                encoding="utf-8",
            )
            # Invalid port -> skipped
            (daemon_dir / "hub_badport.json").write_text(
                json.dumps({"pid": 2222, "httpPort": 0, "csrfToken": "tok-bad", "subclientType": "hub"}),
                encoding="utf-8",
            )
            # Alive non-hub (newer mtime) -> should rank below hub
            non_hub = daemon_dir / "hub_sidecar.json"
            non_hub.write_text(
                json.dumps({"pid": 2222, "httpPort": 41002, "csrfToken": "tok-side", "subclientType": "cli"}),
                encoding="utf-8",
            )
            # Alive hub older
            hub_old = daemon_dir / "hub_old.json"
            hub_old.write_text(
                json.dumps({"pid": 3333, "httpPort": 41003, "csrfToken": "tok-old", "subclientType": "hub"}),
                encoding="utf-8",
            )
            # Alive hub newer
            hub_new = daemon_dir / "hub_new.json"
            hub_new.write_text(
                json.dumps({"pid": 4444, "httpPort": 41004, "csrfToken": "tok-new", "subclientType": "hub"}),
                encoding="utf-8",
            )
            os.utime(hub_old, (1000.0, 1000.0))
            os.utime(hub_new, (2000.0, 2000.0))
            os.utime(non_hub, (3000.0, 3000.0))

            alive_pids = {2222, 3333, 4444}
            with patch("castrun.notify.platform_utils.pid_alive", side_effect=lambda p: p in alive_pids):
                endpoints = discover_live_antigravity_hub_endpoints(data_dir=data_dir)

            self.assertEqual(
                endpoints,
                [
                    ("127.0.0.1:41004", "tok-new"),
                    ("127.0.0.1:41003", "tok-old"),
                    ("127.0.0.1:41002", "tok-side"),
                ],
            )

    def test_resolve_run_antigravity_project_id_rejects_mismatched_env_project(self) -> None:
        from castrun.notify import resolve_run_antigravity_project_id

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data_dir = root / "ag-data"
            data_dir.mkdir()
            ws_a = root / "sample-app-a"
            ws_b = root / "sample-app-b"
            ws_a.mkdir()
            ws_b.mkdir()

            # DB only knows proj-other -> ws_b
            self._create_summaries_db(
                data_dir,
                [("c-b", "proj-other", json.dumps([ws_b.as_uri()]), "DESKTOP", 500.0)],
            )

            manifest = RunManifest(
                run_id="run-ws-a",
                run_name="app-a",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=PlanSpec(run_name="app-a", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(ws_a))]),
                routes=[
                    RouteDecision(
                        task_id="t1",
                        track="default",
                        worker="cursor",
                        model="auto",
                        agy_pool=None,
                        isolation="direct",
                        reason="test",
                        workspace_path=str(ws_a),
                        primary_repo=str(ws_a),
                    )
                ],
                origin="antigravity",
            )

            # Mismatched env project (belongs to ws_b, while run is for ws_a) must be rejected
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-other"}, clear=False):
                resolved = resolve_run_antigravity_project_id(manifest, data_dir=data_dir)
            self.assertIsNone(resolved)

            # Explicit valid project_id takes precedence
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-other"}, clear=False):
                resolved_explicit = resolve_run_antigravity_project_id(
                    manifest, explicit_project_id="proj-explicit", data_dir=data_dir
                )
            self.assertEqual(resolved_explicit, "proj-explicit")

            # Placeholder env project_id is rejected even when manifest has no routes
            empty_manifest = RunManifest(
                run_id="run-empty",
                run_name="empty",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=PlanSpec(run_name="empty", tasks=[]),
            )
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "default-cli-project"}, clear=False):
                self.assertIsNone(resolve_run_antigravity_project_id(empty_manifest, data_dir=data_dir))

    def test_create_acceptance_conversation_falls_back_from_stale_env_to_live_hub(self) -> None:
        _MockLSHandler.captured = []
        live_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
        live_port = live_server.server_address[1]
        live_th = threading.Thread(target=live_server.serve_forever, daemon=True)
        live_th.start()

        # Reserve and close a port to guarantee connection refused for stale env endpoint
        dead_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
        dead_port = dead_server.server_address[1]
        dead_server.server_close()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                data_dir = Path(tmp).resolve()
                daemon_dir = data_dir / "daemon"
                daemon_dir.mkdir(parents=True)
                (daemon_dir / "hub_live.json").write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "httpPort": live_port,
                            "csrfToken": "live-hub-csrf-secret",
                            "subclientType": "hub",
                        }
                    ),
                    encoding="utf-8",
                )
                manifest = RunManifest(
                    run_id="run-fallback",
                    run_name="demo-fallback",
                    status="completed",
                    created_at="2026-11-26T00:00:00Z",
                    updated_at="2026-11-26T00:00:01Z",
                    plan=PlanSpec(run_name="demo-fallback", tasks=[]),
                )
                env_patch = {
                    "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{dead_port}",
                    "ANTIGRAVITY_CSRF_TOKEN": "stale-csrf-secret",
                    "ANTIGRAVITY_PROJECT_ID": "proj-fallback",
                }
                with patch.dict(os.environ, env_patch, clear=False):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    conv_id, err = create_acceptance_conversation(
                        manifest, "Please review", DEFAULT_CONFIG, data_dir=data_dir
                    )
                self.assertIsNone(err)
                self.assertEqual(conv_id, "conv-auto-999")
                self.assertEqual(len(_MockLSHandler.captured), 1)
                headers = _MockLSHandler.captured[0]["headers"]
                assert isinstance(headers, dict)
                self.assertEqual(headers.get("x-antigravity-csrf-token"), "live-hub-csrf-secret")
        finally:
            live_server.shutdown()
            live_server.server_close()

    def test_create_acceptance_conversation_retries_401_and_never_leaks_csrf(self) -> None:
        _AuthFailLSHandler.status_code = 401
        _AuthFailLSHandler.echo_csrf = True
        _AuthFailLSHandler.hits = 0
        auth_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _AuthFailLSHandler)
        auth_port = auth_server.server_address[1]
        auth_th = threading.Thread(target=auth_server.serve_forever, daemon=True)
        auth_th.start()

        _MockLSHandler.captured = []
        live_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
        live_port = live_server.server_address[1]
        live_th = threading.Thread(target=live_server.serve_forever, daemon=True)
        live_th.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                data_dir = Path(tmp).resolve()
                daemon_dir = data_dir / "daemon"
                daemon_dir.mkdir(parents=True)
                manifest = RunManifest(
                    run_id="run-401",
                    run_name="demo-401",
                    status="completed",
                    created_at="2026-11-26T00:00:00Z",
                    updated_at="2026-11-26T00:00:01Z",
                    plan=PlanSpec(run_name="demo-401", tasks=[]),
                )

                # Case A: 401 on env endpoint retries live hub and succeeds
                (daemon_dir / "hub_live.json").write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "httpPort": live_port,
                            "csrfToken": "live-csrf-token-999",
                            "subclientType": "hub",
                        }
                    ),
                    encoding="utf-8",
                )
                with patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{auth_port}",
                        "ANTIGRAVITY_CSRF_TOKEN": "bad-csrf-token-12345",
                        "ANTIGRAVITY_PROJECT_ID": "proj-ok",
                    },
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    conv_id, err = create_acceptance_conversation(
                        manifest, "Review", DEFAULT_CONFIG, data_dir=data_dir
                    )
                self.assertEqual(_AuthFailLSHandler.hits, 1)
                self.assertIsNone(err)
                self.assertEqual(conv_id, "conv-auto-999")

                # Case B: all endpoints 401 -> error never leaks csrfToken
                (daemon_dir / "hub_live.json").unlink()
                with patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{auth_port}",
                        "ANTIGRAVITY_CSRF_TOKEN": "super-secret-csrf-xyz",
                        "ANTIGRAVITY_PROJECT_ID": "proj-ok",
                    },
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    conv_id_fail, err_fail = create_acceptance_conversation(
                        manifest, "Review", DEFAULT_CONFIG, data_dir=data_dir
                    )
                self.assertIsNone(conv_id_fail)
                self.assertIsNotNone(err_fail)
                self.assertNotIn("super-secret-csrf-xyz", err_fail or "")

                # Case C: non-auth HTTP 500 stops immediately without trying fallback
                _AuthFailLSHandler.status_code = 500
                _MockLSHandler.captured = []
                (daemon_dir / "hub_live.json").write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "httpPort": live_port,
                            "csrfToken": "live-csrf-token-999",
                            "subclientType": "hub",
                        }
                    ),
                    encoding="utf-8",
                )
                with patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{auth_port}",
                        "ANTIGRAVITY_CSRF_TOKEN": "secret-csrf-500",
                        "ANTIGRAVITY_PROJECT_ID": "proj-ok",
                    },
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    conv_id_500, err_500 = create_acceptance_conversation(
                        manifest, "Review", DEFAULT_CONFIG, data_dir=data_dir
                    )
                self.assertIsNone(conv_id_500)
                self.assertIn("HTTP 500", err_500 or "")
                self.assertNotIn("secret-csrf-500", err_500 or "")
                self.assertEqual(len(_MockLSHandler.captured), 0)
        finally:
            auth_server.shutdown()
            auth_server.server_close()
            live_server.shutdown()
            live_server.server_close()

    def test_manual_acceptance_conversation_success_and_unresolved(self) -> None:
        from castrun.notify import (
            create_manual_acceptance_conversation,
            resolve_run_handoff_target,
        )

        _MockLSHandler.captured = []
        live_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
        live_port = live_server.server_address[1]
        live_th = threading.Thread(target=live_server.serve_forever, daemon=True)
        live_th.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                home = root / ".castrun"
                data_dir = root / "ag-data"
                daemon_dir = data_dir / "daemon"
                daemon_dir.mkdir(parents=True)
                (daemon_dir / "hub_live.json").write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "httpPort": live_port,
                            "csrfToken": "manual-csrf-secret",
                            "subclientType": "hub",
                        }
                    ),
                    encoding="utf-8",
                )

                ws_mapped = root / "sample-app"
                ws_unmapped = root / "unmapped-app"
                ws_mapped.mkdir()
                ws_unmapped.mkdir()
                self._create_summaries_db(
                    data_dir,
                    [("c-1", "proj-sample-app", json.dumps([ws_mapped.as_uri()]), "DESKTOP", 500.0)],
                )

                store = RunStore(home_override=home, origin="antigravity")
                plan_ok = PlanSpec(
                    run_name="mapped-run",
                    tasks=[TaskSpec(id="t1", prompt="x", workspace=str(ws_mapped))],
                )
                route_ok = RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="cursor",
                    model="auto",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(ws_mapped),
                    primary_repo=str(ws_mapped),
                )
                with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": ""}, clear=False):
                    store.init_run("run-mapped", plan_ok, [route_ok], status="completed", origin="antigravity")

                plan_unmapped = PlanSpec(
                    run_name="unmapped-run",
                    tasks=[TaskSpec(id="t1", prompt="x", workspace=str(ws_unmapped))],
                )
                route_unmapped = RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="cursor",
                    model="auto",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(ws_unmapped),
                    primary_repo=str(ws_unmapped),
                )
                with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": ""}, clear=False):
                    store.init_run(
                        "run-unmapped", plan_unmapped, [route_unmapped], status="completed", origin="antigravity"
                    )

                # 1) resolve_run_handoff_target for mapped run
                target_ok = resolve_run_handoff_target(
                    "run-mapped", home_override=home, origin="antigravity", data_dir=data_dir
                )
                self.assertEqual(target_ok["target_workspace"], str(ws_mapped))
                self.assertEqual(target_ok["target_project_label"], "sample-app")
                self.assertEqual(target_ok["target_project_id"], "proj-sample-app")

                # 2) create_manual_acceptance_conversation succeeds via live hub even without env LS
                with patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": "",
                        "ANTIGRAVITY_CSRF_TOKEN": "",
                        "ANTIGRAVITY_PROJECT_ID": "proj-wrong-env",
                    },
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    res_ok = create_manual_acceptance_conversation(
                        "run-mapped",
                        home_override=home,
                        origin="antigravity",
                        handoff_prompt="Manual review prompt",
                        data_dir=data_dir,
                    )
                self.assertTrue(res_ok["ok"], res_ok)
                self.assertEqual(res_ok["run_id"], "run-mapped")
                self.assertEqual(res_ok["conversation_id"], "conv-auto-999")
                self.assertEqual(res_ok["project_id"], "proj-sample-app")
                self.assertEqual(res_ok["target_project_id"], "proj-sample-app")
                self.assertEqual(len(_MockLSHandler.captured), 1)
                body = _MockLSHandler.captured[0]["body"]
                assert isinstance(body, dict)
                self.assertEqual(body["projectId"], "proj-sample-app")

                # 3) Unmapped run must NOT fall back to ANTIGRAVITY_PROJECT_ID and must NOT call LS
                _MockLSHandler.captured = []
                with patch.dict(
                    os.environ,
                    {"ANTIGRAVITY_PROJECT_ID": "proj-unrelated-env"},
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    res_unmapped = create_manual_acceptance_conversation(
                        "run-unmapped",
                        home_override=home,
                        origin="antigravity",
                        handoff_prompt="Should not send",
                        data_dir=data_dir,
                    )
                self.assertFalse(res_unmapped["ok"])
                self.assertEqual(res_unmapped["reason"], "project_id_unresolved")
                self.assertIsNone(res_unmapped["target_project_id"])
                self.assertEqual(res_unmapped["target_workspace"], str(ws_unmapped))
                self.assertEqual(len(_MockLSHandler.captured), 0)
        finally:
            live_server.shutdown()
            live_server.server_close()

    def test_manual_acceptance_conversation_ls_unreachable_vs_other_errors(self) -> None:
        from castrun.notify import create_manual_acceptance_conversation

        dead_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
        dead_port = dead_server.server_address[1]
        dead_server.server_close()

        _AuthFailLSHandler.status_code = 403
        _AuthFailLSHandler.echo_csrf = True
        _AuthFailLSHandler.hits = 0
        auth_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _AuthFailLSHandler)
        auth_port = auth_server.server_address[1]
        auth_th = threading.Thread(target=auth_server.serve_forever, daemon=True)
        auth_th.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                home = root / ".castrun"
                data_dir = root / "ag-data"
                data_dir.mkdir(parents=True)
                ws_mapped = root / "sample-app"
                ws_mapped.mkdir()
                self._create_summaries_db(
                    data_dir,
                    [("c-1", "proj-sample-app", json.dumps([ws_mapped.as_uri()]), "DESKTOP", 500.0)],
                )

                store = RunStore(home_override=home, origin="antigravity")
                plan_ok = PlanSpec(
                    run_name="mapped-run",
                    tasks=[TaskSpec(id="t1", prompt="x", workspace=str(ws_mapped))],
                )
                route_ok = RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="cursor",
                    model="auto",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(ws_mapped),
                    primary_repo=str(ws_mapped),
                )
                store.init_run("run-mapped", plan_ok, [route_ok], status="completed", origin="antigravity")

                # 1) No live LS endpoints at all -> ls_unreachable
                with patch.dict(
                    os.environ,
                    {"ANTIGRAVITY_LS_ADDRESS": "", "ANTIGRAVITY_CSRF_TOKEN": ""},
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    res_no_ep = create_manual_acceptance_conversation(
                        "run-mapped",
                        home_override=home,
                        origin="antigravity",
                        handoff_prompt="Review",
                        data_dir=data_dir,
                    )
                self.assertFalse(res_no_ep["ok"])
                self.assertEqual(res_no_ep["reason"], "ls_unreachable")
                self.assertEqual(res_no_ep["target_project_id"], "proj-sample-app")

                # 2) All candidate endpoints fail with connection refused -> ls_unreachable
                with patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{dead_port}",
                        "ANTIGRAVITY_CSRF_TOKEN": "dead-csrf-secret",
                    },
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    res_conn = create_manual_acceptance_conversation(
                        "run-mapped",
                        home_override=home,
                        origin="antigravity",
                        handoff_prompt="Review",
                        data_dir=data_dir,
                    )
                self.assertFalse(res_conn["ok"])
                self.assertEqual(res_conn["reason"], "ls_unreachable")
                self.assertNotIn("dead-csrf-secret", res_conn["error"])

                # 3) All candidate endpoints fail with HTTP 403 -> ls_unreachable
                with patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{auth_port}",
                        "ANTIGRAVITY_CSRF_TOKEN": "csrf-403-secret",
                    },
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    res_403 = create_manual_acceptance_conversation(
                        "run-mapped",
                        home_override=home,
                        origin="antigravity",
                        handoff_prompt="Review",
                        data_dir=data_dir,
                    )
                self.assertFalse(res_403["ok"])
                self.assertEqual(res_403["reason"], "ls_unreachable")
                self.assertNotIn("csrf-403-secret", res_403["error"])

                # 4) Non-auth HTTP 500 -> create_conversation_failed
                _AuthFailLSHandler.status_code = 500
                with patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{auth_port}",
                        "ANTIGRAVITY_CSRF_TOKEN": "csrf-500-secret",
                    },
                    clear=False,
                ):
                    os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                    res_500 = create_manual_acceptance_conversation(
                        "run-mapped",
                        home_override=home,
                        origin="antigravity",
                        handoff_prompt="Review",
                        data_dir=data_dir,
                    )
                self.assertFalse(res_500["ok"])
                self.assertEqual(res_500["reason"], "create_conversation_failed")
                self.assertIn("HTTP 500", res_500["error"])
                self.assertNotIn("csrf-500-secret", res_500["error"])

                # 5) CASTRUN_DISABLE_NOTIFY=1 -> disabled
                with patch.dict(os.environ, {"CASTRUN_DISABLE_NOTIFY": "1"}, clear=False):
                    res_disabled = create_manual_acceptance_conversation(
                        "run-mapped",
                        home_override=home,
                        origin="antigravity",
                        handoff_prompt="Review",
                        data_dir=data_dir,
                    )
                self.assertFalse(res_disabled["ok"])
                self.assertEqual(res_disabled["reason"], "disabled")
        finally:
            auth_server.shutdown()
            auth_server.server_close()

    def test_manifest_antigravity_project_id_legacy_and_round_trip(self) -> None:
        manifest = RunManifest(
            run_id="run-pid-rt",
            run_name="pid-demo",
            status="queued",
            created_at="2026-11-26T00:00:00Z",
            updated_at="2026-11-26T00:00:01Z",
            plan=PlanSpec(run_name="pid-demo", tasks=[]),
            origin="antigravity",
            antigravity_project_id="proj-persisted-123",
        )
        data = manifest.to_dict()
        self.assertEqual(data["antigravity_project_id"], "proj-persisted-123")
        self.assertEqual(RunManifest.from_dict(data).antigravity_project_id, "proj-persisted-123")

        # Legacy manifest without key -> None
        legacy = dict(data)
        legacy.pop("antigravity_project_id")
        self.assertIsNone(RunManifest.from_dict(legacy).antigravity_project_id)

        # Blank / non-string values normalize to None
        for bad_val in ("", "   ", 123, ["proj-1"], {"id": "proj-1"}, None):
            bad_data = dict(data)
            bad_data["antigravity_project_id"] = bad_val
            self.assertIsNone(RunManifest.from_dict(bad_data).antigravity_project_id)

    def test_store_init_run_captures_filters_and_preserves_antigravity_project_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            plan = PlanSpec(run_name="pid-store", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))])
            agy_store = RunStore(home_override=home, origin="antigravity")

            # 1) Captures valid ANTIGRAVITY_PROJECT_ID when origin == "antigravity"
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-parent-1"}, clear=False):
                m1 = agy_store.init_run("run-cap-1", plan, [], status="queued")
            self.assertEqual(m1.antigravity_project_id, "proj-parent-1")
            self.assertEqual(agy_store.load_manifest("run-cap-1").antigravity_project_id, "proj-parent-1")

            # 2) Preserves persisted antigravity_project_id on second init_run(..., status="running")
            #    even when child env has no ANTIGRAVITY_PROJECT_ID
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ANTIGRAVITY_PROJECT_ID", None)
                m1_child_empty = agy_store.init_run("run-cap-1", plan, [], status="running")
            self.assertEqual(m1_child_empty.antigravity_project_id, "proj-parent-1")

            # 3) Preserves persisted antigravity_project_id even when child env points to another project
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-other-child"}, clear=False):
                m1_child_other = agy_store.init_run("run-cap-1", plan, [], status="running")
            self.assertEqual(m1_child_other.antigravity_project_id, "proj-parent-1")

            # 4) Explicit valid antigravity_project_id overrides env and existing value
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-env-ignored"}, clear=False):
                m1_explicit = agy_store.init_run(
                    "run-cap-1", plan, [], status="running", antigravity_project_id="proj-explicit-9"
                )
            self.assertEqual(m1_explicit.antigravity_project_id, "proj-explicit-9")

            # 5) Placeholder IDs are never persisted (neither from env nor explicit)
            for placeholder in ("default-cli-project", "outside-of-project", "   "):
                with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": placeholder}, clear=False):
                    m_ph = agy_store.init_run(
                        f"run-ph-{abs(hash(placeholder)) % 10000}",
                        plan,
                        [],
                        status="queued",
                        antigravity_project_id=placeholder,
                    )
                self.assertIsNone(m_ph.antigravity_project_id)

            # 6) Non-antigravity origin does not grab ANTIGRAVITY_PROJECT_ID from env
            cursor_store = RunStore(home_override=home, origin="cursor")
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-parent-1"}, clear=False):
                m_cur = cursor_store.init_run("run-cur-1", plan, [], status="queued")
            self.assertIsNone(m_cur.antigravity_project_id)

            # 7) Valid ANTIGRAVITY_PROJECT_ID mapped to an unrelated workspace is rejected
            data_dir = root / "ag-data"
            data_dir.mkdir()
            ws_a = root / "sample-app-a"
            ws_b = root / "sample-app-b"
            ws_a.mkdir()
            ws_b.mkdir()
            self._create_summaries_db(
                data_dir,
                [
                    ("c-a", "proj-app-a", json.dumps([ws_a.as_uri()]), "DESKTOP", 500.0),
                    ("c-b", "proj-app-b", json.dumps([ws_b.as_uri()]), "DESKTOP", 500.0),
                ],
            )
            plan_a = PlanSpec(run_name="ws-a-run", tasks=[TaskSpec(id="t1", prompt="x", workspace=str(ws_a))])
            route_a = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="auto",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(ws_a),
                primary_repo=str(ws_a),
            )
            with patch.dict(
                os.environ,
                {"ANTIGRAVITY_DATA_DIR": str(data_dir), "ANTIGRAVITY_PROJECT_ID": "proj-app-b"},
                clear=False,
            ):
                m_mismatch = agy_store.init_run("run-mismatch", plan_a, [route_a], status="queued")
            self.assertIsNone(m_mismatch.antigravity_project_id)
            self.assertIsNone(agy_store.load_manifest("run-mismatch").antigravity_project_id)

            # Matching workspace ANTIGRAVITY_PROJECT_ID is captured
            with patch.dict(
                os.environ,
                {"ANTIGRAVITY_DATA_DIR": str(data_dir), "ANTIGRAVITY_PROJECT_ID": "proj-app-a"},
                clear=False,
            ):
                m_match = agy_store.init_run("run-match", plan_a, [route_a], status="queued")
            self.assertEqual(m_match.antigravity_project_id, "proj-app-a")

    def test_engine_run_plan_preserves_persisted_antigravity_project_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)

            plan = PlanSpec(
                run_name="engine-pid-preserve",
                tasks=[TaskSpec(id="t1", prompt="noop", workspace=str(repo), worker="cursor")],
            )
            store = RunStore(home_override=home, origin="antigravity")
            with patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-origin-persisted"}, clear=False):
                queued = store.init_run("run-eng-pid", plan, [], status="queued", origin="antigravity")
            self.assertEqual(queued.antigravity_project_id, "proj-origin-persisted")

            fake_proc = MagicMock(
                is_error=False,
                stalled=False,
                rate_limited=False,
                session_id="s-pid",
                exit_code=0,
                duration_seconds=0.1,
                response_text="ok",
                error_message=None,
                usage={},
            )

            async def _fake_exec(*args: object, **kwargs: object) -> object:
                return fake_proc

            engine = DispatcherEngine(home_override=home, origin="antigravity")
            with (
                patch.dict(os.environ, {"ANTIGRAVITY_PROJECT_ID": "proj-child-drift"}, clear=False),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
            ):
                done = engine.run_plan(plan, run_id="run-eng-pid", origin="antigravity")

            self.assertEqual(done.antigravity_project_id, "proj-origin-persisted")
            self.assertEqual(store.load_manifest("run-eng-pid").antigravity_project_id, "proj-origin-persisted")

    def test_create_acceptance_conversation_prefers_manifest_antigravity_project_id(self) -> None:
        _MockLSHandler.captured = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            manifest = RunManifest(
                run_id="run-manifest-pid",
                run_name="manifest-pid-demo",
                status="completed",
                created_at="2026-11-26T00:00:00Z",
                updated_at="2026-11-26T00:00:01Z",
                plan=PlanSpec(run_name="manifest-pid-demo", tasks=[]),
                origin="antigravity",
                antigravity_project_id="proj-from-manifest",
            )
            env_patch = {
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}",
                "ANTIGRAVITY_CSRF_TOKEN": "csrf-secret",
                "ANTIGRAVITY_PROJECT_ID": "proj-unrelated-env",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                os.environ.pop("CASTRUN_DISABLE_NOTIFY", None)
                conv_id, err = create_acceptance_conversation(manifest, "Review manifest pid", DEFAULT_CONFIG)
            self.assertIsNone(err)
            self.assertEqual(conv_id, "conv-auto-999")
            self.assertEqual(len(_MockLSHandler.captured), 1)
            body = _MockLSHandler.captured[0]["body"]
            assert isinstance(body, dict)
            self.assertEqual(body["projectId"], "proj-from-manifest")
        finally:
            server.shutdown()
            server.server_close()

    def test_build_handoff_large_diff_context_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            store = RunStore(home_override=home, origin="antigravity")
            plan = PlanSpec(
                run_name="diff-guard-demo",
                tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))],
            )
            routes = [
                RouteDecision(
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
            ]
            manifest = store.init_run("r-diff-guard", plan, routes, status="completed")

            # 1) Small diff + missing diff.patch gracefully degrades to 0 and does not trigger hint
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=3.0,
                changed_files={"repo": ["a.py", "b.py"]},
                verify_exit_code=0,
            )
            store.save_manifest(manifest)
            with use_lang("zh-CN"):
                small_zh = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            with use_lang("en"):
                small_en = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            self.assertNotIn("上下文保护提示", small_zh)
            self.assertNotIn("Context-protection note", small_en)

            # 2) Trigger by changed file count threshold (>= HANDOFF_LARGE_DIFF_FILES)
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=5.0,
                changed_files={"repo": [f"f{i}.py" for i in range(HANDOFF_LARGE_DIFF_FILES)]},
                verify_exit_code=0,
            )
            store.save_manifest(manifest)
            with use_lang("zh-CN"):
                by_files_zh = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            with use_lang("en"):
                by_files_en = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            self.assertIn("上下文保护提示", by_files_zh)
            self.assertIn("castrun cast review", by_files_zh)
            self.assertIn("Context-protection note", by_files_en)
            self.assertIn("castrun cast review", by_files_en)

            # 3) Trigger by diff.patch line count threshold (>= HANDOFF_LARGE_DIFF_LINES)
            store.save_task_diff(
                "r-diff-guard",
                "t1",
                "".join(f"+line {i}\n" for i in range(HANDOFF_LARGE_DIFF_LINES)),
            )
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=6.0,
                changed_files={"repo": ["single.py"]},
                verify_exit_code=0,
            )
            store.save_manifest(manifest)
            with use_lang("zh-CN"):
                by_lines_zh = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            with use_lang("en"):
                by_lines_en = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            self.assertIn("上下文保护提示", by_lines_zh)
            self.assertIn(f"约 {HANDOFF_LARGE_DIFF_LINES} 行", by_lines_zh)
            self.assertIn("Context-protection note", by_lines_en)
            self.assertIn(f"~{HANDOFF_LARGE_DIFF_LINES} line(s)", by_lines_en)

            # 4) Trigger by diff.patch byte size threshold (>= HANDOFF_LARGE_DIFF_BYTES)
            store.save_task_diff(
                "r-diff-guard",
                "t1",
                "+" + ("x" * HANDOFF_LARGE_DIFF_BYTES) + "\n",
            )
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="cursor",
                model="model-high",
                duration_seconds=7.0,
                changed_files={"repo": ["minified.js"]},
                verify_exit_code=0,
            )
            store.save_manifest(manifest)
            with use_lang("zh-CN"):
                by_bytes_zh = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            with use_lang("en"):
                by_bytes_en = build_handoff("r-diff-guard", home_override=home, origin="antigravity")
            self.assertIn("上下文保护提示", by_bytes_zh)
            self.assertIn("Context-protection note", by_bytes_en)


if __name__ == "__main__":
    unittest.main()
