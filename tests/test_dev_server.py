"""Tests for DevServerSpec, URL validation, HTTP readiness probing, and managed dev_server lifecycle."""

from __future__ import annotations

import asyncio
import http.server
import os
import shlex
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import (
    DispatcherEngine,
    _DevServerStartError,
    _managed_dev_server,
    apply_role_defaults,
    probe_http_ready,
    validate_dev_server_url,
)
from castrun.models import DevServerSpec, PlanSpec, TaskSpec
from castrun.runners.base import ProcessResult


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _wait_pid_dead(pid: int, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "README.md").write_text("# demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


def _write_server_script(script_path: Path) -> None:
    """Write a tiny HTTP server script that also spawns a child sleeper process."""
    script_path.write_text(
        """import http.server
import os
import socketserver
import subprocess
import sys
import time

port = int(sys.argv[1])
pid_file = sys.argv[2]
secret_line = os.environ.get("TEST_SECRET_LINE", "")

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
with open(pid_file, "w", encoding="utf-8") as fh:
    fh.write(f"{os.getpid()}\\n{child.pid}\\n")


class FastThreadingHTTPServer(http.server.ThreadingHTTPServer):
    def server_bind(self):
        # Skip socket.getfqdn() in HTTPServer.server_bind(), which can block for >10s on CI macOS runners.
        socketserver.TCPServer.server_bind(self)
        host, bound_port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(bound_port)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format, *args):
        pass


server = FastThreadingHTTPServer(("127.0.0.1", port), Handler)
if secret_line:
    print(secret_line, flush=True)
print(f"READY_PORT={port} CWD={os.getcwd()}", flush=True)
try:
    server.serve_forever()
finally:
    server.server_close()
""",
        encoding="utf-8",
    )


class TestDevServerSpecAndRoleDefaults(unittest.TestCase):
    def test_dev_server_spec_roundtrip_and_validation(self) -> None:
        spec = DevServerSpec.from_dict(
            {
                "start_cmd": "  npm run dev  ",
                "ready_url": "  http://127.0.0.1:5173  ",
                "cwd": "   ",
                "env": {"PORT": 5173},
            }
        )
        self.assertEqual(spec.start_cmd, "npm run dev")
        self.assertEqual(spec.ready_url, "http://127.0.0.1:5173")
        self.assertEqual(spec.ready_timeout_seconds, 45)
        self.assertIsNone(spec.cwd)
        self.assertEqual(spec.env, {"PORT": "5173"})

        restored = DevServerSpec.from_dict(spec.to_dict())
        self.assertEqual(restored, spec)

        for bad in (
            {"start_cmd": "   ", "ready_url": "http://127.0.0.1:3000"},
            {"start_cmd": "npm run dev", "ready_url": "   "},
            {"start_cmd": "npm run dev", "ready_url": "http://127.0.0.1:3000", "ready_timeout_seconds": 0},
        ):
            with self.assertRaises(ValueError, msg=f"bad={bad!r}"):
                DevServerSpec.from_dict(bad)

    def test_task_spec_and_apply_role_defaults_preserve_dev_server(self) -> None:
        ds = DevServerSpec(
            start_cmd="pnpm dev",
            ready_url="http://127.0.0.1:3000",
            ready_timeout_seconds=30,
            cwd="ui",
            env={"FOO": "bar"},
        )
        t1 = TaskSpec.from_dict(
            {
                "id": "qa-1",
                "prompt": "run qa",
                "workspace": "/tmp/ws",
                "role": "qa",
                "dev_server": ds.to_dict(),
            }
        )
        self.assertEqual(t1.dev_server, ds)

        # Also accepts an existing DevServerSpec instance and None
        t2 = TaskSpec.from_dict(
            {
                "id": "qa-2",
                "prompt": "run qa",
                "workspace": "/tmp/ws",
                "dev_server": ds,
            }
        )
        self.assertEqual(t2.dev_server, ds)
        t_none = TaskSpec.from_dict({"id": "t-none", "prompt": "p", "workspace": "/tmp/ws"})
        self.assertIsNone(t_none.dev_server)

        # Round-trip through to_dict and apply_role_defaults (with role and without role)
        self.assertEqual(TaskSpec.from_dict(t1.to_dict()).dev_server, ds)
        expanded_role, label = apply_role_defaults(t1, DEFAULT_CONFIG)
        self.assertEqual(expanded_role.dev_server, ds)
        self.assertIn("browser", expanded_role.resource_locks)
        self.assertEqual(label, DEFAULT_CONFIG["roles"]["qa"]["label"])

        expanded_plain, plain_label = apply_role_defaults(t2, DEFAULT_CONFIG)
        self.assertEqual(expanded_plain.dev_server, ds)
        self.assertIsNone(plain_label)


class TestUrlValidationAndProbe(unittest.TestCase):
    def test_validate_dev_server_url(self) -> None:
        validate_dev_server_url("http://127.0.0.1:5173")
        validate_dev_server_url("https://localhost:8443/healthz")
        for bad in (
            "",
            "   ",
            "file:///etc/passwd",
            "ftp://127.0.0.1:21",
            "javascript:alert(1)",
            "http://",
            "https:///path-only",
            "127.0.0.1:5173",
        ):
            with self.assertRaises(ValueError, msg=f"bad={bad!r}"):
                validate_dev_server_url(bad)

    def test_probe_http_ready_statuses_no_redirect_and_ignore_proxy(self) -> None:
        redirect_hits = []

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/200":
                    self.send_response(200)
                    self.end_headers()
                elif self.path == "/302":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/redirect-target")
                    self.end_headers()
                elif self.path == "/redirect-target":
                    redirect_hits.append(self.path)
                    self.send_response(500)
                    self.end_headers()
                elif self.path == "/401":
                    self.send_response(401)
                    self.end_headers()
                elif self.path == "/403":
                    self.send_response(403)
                    self.end_headers()
                elif self.path == "/404":
                    self.send_response(404)
                    self.end_headers()
                elif self.path == "/500":
                    self.send_response(500)
                    self.end_headers()
                else:
                    self.send_response(503)
                    self.end_headers()

            def log_message(self, format, *args):
                pass

        class _FastServer(http.server.ThreadingHTTPServer):
            def server_bind(self):
                socketserver.TCPServer.server_bind(self)
                host, bound_port = self.server_address[:2]
                self.server_name = str(host)
                self.server_port = int(bound_port)

        server = _FastServer(("127.0.0.1", 0), _Handler)
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            self.assertTrue(probe_http_ready(f"{base}/200"))
            self.assertTrue(probe_http_ready(f"{base}/302"))
            self.assertEqual(redirect_hits, [], "probe_http_ready must not follow 3xx redirects")
            self.assertTrue(probe_http_ready(f"{base}/401"))
            self.assertTrue(probe_http_ready(f"{base}/403"))
            self.assertTrue(probe_http_ready(f"{base}/404"))
            self.assertFalse(probe_http_ready(f"{base}/500"))
            self.assertFalse(probe_http_ready(f"{base}/503"))

            # Must ignore broken proxy env vars
            unused_proxy_port = _find_free_port()
            with patch.dict(
                os.environ,
                {
                    "HTTP_PROXY": f"http://127.0.0.1:{unused_proxy_port}",
                    "HTTPS_PROXY": f"http://127.0.0.1:{unused_proxy_port}",
                    "ALL_PROXY": f"http://127.0.0.1:{unused_proxy_port}",
                    "http_proxy": f"http://127.0.0.1:{unused_proxy_port}",
                },
            ):
                self.assertTrue(probe_http_ready(f"{base}/200"))
        finally:
            server.shutdown()
            server.server_close()

        closed_port = _find_free_port()
        self.assertFalse(probe_http_ready(f"http://127.0.0.1:{closed_port}", timeout=0.5))


class TestManagedDevServerLifecycle(unittest.TestCase):
    def test_reuse_existing_server_without_spawning_or_killing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            script = root / "ext_server.py"
            pid_file = root / "ext.pids"
            marker = root / "should_not_exist.txt"
            _write_server_script(script)
            port = _find_free_port()
            ext_proc = subprocess.Popen(
                [sys.executable, str(script), str(port), str(pid_file)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not probe_http_ready(f"http://127.0.0.1:{port}"):
                    time.sleep(0.05)
                self.assertTrue(probe_http_ready(f"http://127.0.0.1:{port}"))

                spec = DevServerSpec(
                    start_cmd=f"{shlex.quote(sys.executable)} -c \"from pathlib import Path; Path({str(marker)!r}).write_text('ran')\"",
                    ready_url=f"http://127.0.0.1:{port}",
                    ready_timeout_seconds=5,
                )

                async def _run():
                    async with _managed_dev_server(spec, root, root / "task") as info:
                        self.assertTrue(info["reused"])
                        self.assertTrue(probe_http_ready(spec.ready_url))

                asyncio.run(_run())
                self.assertFalse(marker.exists(), "start_cmd must not run when ready_url is already up")
                self.assertIsNone(ext_proc.poll(), "external server process must remain alive")
                self.assertTrue(probe_http_ready(spec.ready_url))
            finally:
                if pid_file.is_file():
                    for line in pid_file.read_text(encoding="utf-8").splitlines():
                        if line.strip().isdigit():
                            try:
                                os.kill(int(line.strip()), 9)
                            except OSError:
                                pass
                ext_proc.kill()
                ext_proc.wait(timeout=3)

    def test_managed_server_cleans_process_group_on_normal_error_and_cancel(self) -> None:
        for mode in ("normal", "worker_error", "cancel"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                sub = root / "app"
                sub.mkdir()
                script = root / "srv.py"
                pid_file = root / "pids.txt"
                _write_server_script(script)
                port = _find_free_port()
                secret_token = "sk-ant-api03-SECRETTOKEN1234567890abcd"
                spec = DevServerSpec(
                    start_cmd=f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {port} {shlex.quote(str(pid_file))}",
                    ready_url=f"http://127.0.0.1:{port}",
                    ready_timeout_seconds=10,
                    cwd="app",
                    env={"TEST_SECRET_LINE": f"BOOT_TOKEN={secret_token}"},
                )
                task_dir = root / "task"

                async def _scenario() -> None:
                    entered = asyncio.Event()

                    async def _body() -> None:
                        async with _managed_dev_server(spec, root, task_dir) as info:
                            self.assertFalse(info["reused"])
                            self.assertTrue(probe_http_ready(spec.ready_url))
                            entered.set()
                            if mode == "worker_error":
                                raise RuntimeError("simulated worker failure")
                            if mode == "cancel":
                                await asyncio.sleep(60)

                    if mode == "normal":
                        await _body()
                    elif mode == "worker_error":
                        with self.assertRaises(RuntimeError):
                            await _body()
                    elif mode == "cancel":
                        t = asyncio.create_task(_body())
                        await asyncio.wait_for(entered.wait(), timeout=8.0)
                        t.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await t

                asyncio.run(_scenario())

                self.assertTrue(pid_file.is_file())
                pids = [int(x) for x in pid_file.read_text(encoding="utf-8").splitlines() if x.strip()]
                self.assertEqual(len(pids), 2, "expected parent server pid and spawned child pid")
                for p in pids:
                    self.assertTrue(_wait_pid_dead(p), f"process {p} leaked in mode={mode}")
                self.assertFalse(probe_http_ready(spec.ready_url, timeout=0.5))

                # Secret redaction & relative cwd check
                log_text = (task_dir / "dev_server.log").read_text(encoding="utf-8")
                self.assertNotIn(secret_token, log_text)
                self.assertIn("[REDACTED", log_text)
                self.assertIn(f"CWD={sub}", log_text)

    def test_engine_early_exit_and_timeout_skip_worker_and_redact_logs(self) -> None:
        secret_key = "sk-ant-api03-EARLYEXITSECRET9876543210"
        for case in ("early_exit", "timeout"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                home = root / ".castrun"
                repo = root / "repo"
                _init_git_repo(repo)
                save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
                engine = DispatcherEngine(home_override=home)
                unused_port = _find_free_port()
                child_pid_file = root / "timeout_child.pid"

                if case == "early_exit":
                    cmd = (
                        f"{shlex.quote(sys.executable)} -c "
                        f"\"import sys; print('CRASH_MARKER secret={secret_key}', flush=True); sys.exit(2)\""
                    )
                    timeout_s = 5
                else:
                    cmd = (
                        f"{shlex.quote(sys.executable)} -c "
                        f"\"import os, subprocess, sys, time; "
                        f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                        f"open({str(child_pid_file)!r}, 'w').write(f'{{os.getpid()}}\\n{{c.pid}}\\n'); "
                        f"print('STUCK_MARKER token={secret_key}', flush=True); time.sleep(60)\""
                    )
                    timeout_s = 1

                plan = PlanSpec(
                    run_name=f"dev-server-{case}",
                    tasks=[
                        TaskSpec(
                            id="qa-task",
                            workspace=str(repo),
                            role="qa",
                            worker="cursor",
                            prompt="run browser qa",
                            dev_server=DevServerSpec(
                                start_cmd=cmd,
                                ready_url=f"http://127.0.0.1:{unused_port}",
                                ready_timeout_seconds=timeout_s,
                            ),
                        )
                    ],
                )

                called = []

                async def _never_called(*args, **kwargs):
                    called.append(True)
                    return ProcessResult(
                        exit_code=0,
                        duration_seconds=0.01,
                        session_id="s1",
                        response_text="ok",
                        filtered_stderr="",
                        rate_limited=False,
                        is_error=False,
                    )

                with (
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                    patch("castrun.engine.execute_process", side_effect=_never_called),
                ):
                    manifest = engine.run_plan(plan, run_id=f"run-{case}")

                self.assertEqual(called, [], "Worker must not be invoked when dev_server fails")
                self.assertEqual(manifest.status, "completed_with_errors")
                res = manifest.results["qa-task"]
                self.assertEqual(res.status, "failed")
                self.assertEqual(res.attempts, [])
                self.assertIsNotNone(res.error)
                assert res.error is not None
                self.assertNotIn(secret_key, res.error)
                self.assertIn("[REDACTED", res.error)

                log_path = engine.store.task_dir(f"run-{case}", "qa-task") / "dev_server.log"
                self.assertTrue(log_path.is_file())
                log_content = log_path.read_text(encoding="utf-8")
                self.assertNotIn(secret_key, log_content)
                self.assertIn("[REDACTED", log_content)

                if case == "early_exit":
                    self.assertIn("CRASH_MARKER", res.error)
                    self.assertIn("exited prematurely", res.error)
                else:
                    self.assertIn("STUCK_MARKER", res.error)
                    self.assertIn("timed out", res.error)
                    self.assertTrue(child_pid_file.is_file())
                    for line in child_pid_file.read_text(encoding="utf-8").splitlines():
                        if line.strip().isdigit():
                            self.assertTrue(_wait_pid_dead(int(line.strip())))

    def test_engine_runs_worker_while_dev_server_is_up_and_cleans_up_after(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)

            script = root / "srv.py"
            pid_file = root / "eng.pids"
            _write_server_script(script)
            port = _find_free_port()
            url = f"http://127.0.0.1:{port}"

            plan = PlanSpec(
                run_name="dev-server-ok",
                tasks=[
                    TaskSpec(
                        id="qa-ok",
                        workspace=str(repo),
                        role="qa",
                        worker="cursor",
                        prompt="run browser qa",
                        dev_server=DevServerSpec(
                            start_cmd=f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {port} {shlex.quote(str(pid_file))}",
                            ready_url=url,
                            ready_timeout_seconds=10,
                        ),
                    )
                ],
            )

            seen_ready_in_worker = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                seen_ready_in_worker.append(probe_http_ready(url))
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.05,
                    session_id="sess-qa",
                    response_text="QA passed",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-dev-ok")

            self.assertEqual(manifest.status, "completed")
            self.assertEqual(seen_ready_in_worker, [True])
            self.assertEqual(manifest.results["qa-ok"].status, "completed")
            self.assertEqual(len(manifest.results["qa-ok"].attempts), 1)

            pids = [int(x) for x in pid_file.read_text(encoding="utf-8").splitlines() if x.strip()]
            self.assertEqual(len(pids), 2)
            for p in pids:
                self.assertTrue(_wait_pid_dead(p), f"process {p} leaked after run_plan")
            self.assertFalse(probe_http_ready(url, timeout=0.5))


if __name__ == "__main__":
    unittest.main()
