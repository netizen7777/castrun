"""Tests for 6-client detect_me, build_worker_env depth/anti-override, and CLI recursion guard."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import (
    _RECURSION_BLOCKED_COMMANDS,
    SUBAGENT_BLOCK_EXIT_CODE,
    main as cli_main,
)
from castrun.config import init_default_config
from castrun.models import PlanSpec, QuotaBucket, QuotaGroup, QuotaSnapshot, RunManifest, TaskResult, TaskSpec
from castrun.origin import KNOWN_ORIGINS, detect_me, resolve_origin
from castrun.registry import load_agents_registry
from castrun.runners import get_runner
from castrun.runners.base import BaseRunner, ParsedEvent, RunContext, build_worker_env
from castrun.runtime_env import should_warn_source_prod_home
from castrun.store import RunStore

EXACT_BLOCK_MESSAGE = (
    "你是被派来执行任务的 Worker，禁止再次调用 castrun 向下派发；"
    "请直接完成本任务，做不到的部分写入最终汇报。"
)


class _DummyRunner(BaseRunner):
    worker_name = "dummy"

    def build_command(
        self,
        ctx: RunContext,
        resume_session_id: str | None = None,
    ) -> list[str]:
        return ["echo", ctx.prompt]

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        return None


class TestDetectMeAllClients(unittest.TestCase):
    def test_known_origins_includes_all_six_clients(self) -> None:
        self.assertEqual(
            KNOWN_ORIGINS,
            ("antigravity", "cursor", "codebuddy", "claude", "codex", "gemini-cli", "unknown"),
        )

    def test_detect_me_recognizes_all_six_clients(self) -> None:
        cases = [
            (
                {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9000", "ANTIGRAVITY_CSRF_TOKEN": "tok"},
                "antigravity",
            ),
            ({"CURSOR_AGENT": "1"}, "cursor"),
            ({"CURSOR_CONVERSATION_ID": "conv-1"}, "cursor"),
            ({"CODEBUDDY_SESSION_ID": "cb-1"}, "codebuddy"),
            ({"CLAUDECODE": "1"}, "claude"),
            ({"CLAUDE_CODE_SSE_PORT": "12345"}, "claude"),
            ({"CLAUDE_CODE_ENTRYPOINT": "cli"}, "claude"),
            ({"CODEX_CI": "1"}, "codex"),
            ({"CODEX_THREAD_ID": "thread-9"}, "codex"),
            ({"GEMINI_CLI": "1"}, "gemini-cli"),
            ({"GEMINI_CLI_SESSION_ID": "gem-7"}, "gemini-cli"),
            ({}, "unknown"),
        ]
        for env, expected in cases:
            self.assertEqual(detect_me(env=env), expected, msg=f"env={env}")
            self.assertEqual(resolve_origin(env=env), expected, msg=f"env={env}")

    def test_detect_me_ignores_blank_values_and_respects_priority(self) -> None:
        for blank_env in (
            {"CLAUDECODE": "   "},
            {"CLAUDE_CODE_ENTRYPOINT": ""},
            {"CODEX_SANDBOX": "  "},
            {"GEMINI_CLI": ""},
            {"GEMINI_CLI_MODE": "   "},
        ):
            self.assertEqual(detect_me(env=blank_env), "unknown", msg=f"blank_env={blank_env}")

        self.assertEqual(
            detect_me(
                explicit="Codex",
                env={"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "ANTIGRAVITY_CSRF_TOKEN": "t"},
            ),
            "codex",
        )
        self.assertEqual(
            detect_me(
                env={
                    "CASTRUN_ORIGIN": "gemini-cli",
                    "CLAUDECODE": "1",
                    "CODEX_CI": "1",
                }
            ),
            "gemini-cli",
        )
        self.assertEqual(
            detect_me(env={"CODEBUDDY_JOB_ID": "j1", "CLAUDECODE": "1", "CODEX_CI": "1", "GEMINI_CLI": "1"}),
            "codebuddy",
        )
        self.assertEqual(
            detect_me(env={"CLAUDE_CODE_FOO": "bar", "CODEX_CI": "1", "GEMINI_CLI": "1"}),
            "claude",
        )
        self.assertEqual(
            detect_me(env={"CODEX_SANDBOX": "1", "GEMINI_CLI": "1"}),
            "codex",
        )


class TestBuildWorkerEnv(unittest.TestCase):
    def test_depth_increment_and_non_integer_fallback(self) -> None:
        ctx = RunContext(task_id="t-depth", prompt="p", primary_dir="/tmp/repo")
        runner = _DummyRunner()

        env1 = build_worker_env(runner, ctx, base_env={})
        self.assertEqual(env1["CASTRUN_SUBAGENT"], "1")
        self.assertEqual(env1["CASTRUN_DEPTH"], "1")
        self.assertEqual(env1["CASTRUN_WORKER"], "1")
        self.assertEqual(env1["CASTRUN_WORKER_TASK_ID"], "t-depth")

        env2 = build_worker_env(runner, ctx, base_env={"CASTRUN_DEPTH": "1"})
        self.assertEqual(env2["CASTRUN_DEPTH"], "2")

        env3 = build_worker_env(runner, ctx, base_env={"CASTRUN_DEPTH": "2"})
        self.assertEqual(env3["CASTRUN_DEPTH"], "3")

        for bad_depth in ("not-an-int", "", "  ", "-3"):
            env_bad = build_worker_env(runner, ctx, base_env={"CASTRUN_DEPTH": bad_depth})
            self.assertEqual(env_bad["CASTRUN_DEPTH"], "1", msg=f"bad_depth={bad_depth!r}")

    def test_extra_env_cannot_override_guard_vars_and_runner_prepare_env_runs(self) -> None:
        strip_key = next(iter(sorted(load_agents_registry()["codebuddy"].strip_env)))
        base_env = {
            "CASTRUN_DEPTH": "2",
            "KEEP_ME": "original",
            strip_key: "should-be-stripped",
        }
        snapshot = dict(base_env)
        ctx = RunContext(
            task_id="t-guard-99",
            prompt="p",
            primary_dir="/tmp/repo",
            extra_env={
                "CUSTOM_VAR": "custom-val",
                "CASTRUN_SUBAGENT": "0",
                "CASTRUN_DEPTH": "0",
                "CASTRUN_WORKER": "0",
                "CASTRUN_WORKER_TASK_ID": "spoofed-task",
            },
        )
        env = build_worker_env(get_runner("codebuddy"), ctx, base_env=base_env)
        self.assertEqual(base_env, snapshot)
        self.assertNotIn(strip_key, env)
        self.assertEqual(env["KEEP_ME"], "original")
        self.assertEqual(env["CUSTOM_VAR"], "custom-val")
        self.assertEqual(env["CASTRUN_SUBAGENT"], "1")
        self.assertEqual(env["CASTRUN_DEPTH"], "3")
        self.assertEqual(env["CASTRUN_WORKER"], "1")
        self.assertEqual(env["CASTRUN_WORKER_TASK_ID"], "t-guard-99")

    def test_runtime_env_silences_warning_for_subagent(self) -> None:
        source = Path("/tmp/src-checkout/castrun")
        self.assertFalse(should_warn_source_prod_home(package_dir=source, env={"CASTRUN_SUBAGENT": "1"}))


class TestCliSubagentRecursionGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {"CASTRUN_HOME": self._home.name})
        self._env.start()
        init_default_config(force=True, home_override=self._home.name)

    def tearDown(self) -> None:
        self._env.stop()
        self._home.cleanup()

    def test_constants_contract(self) -> None:
        self.assertEqual(SUBAGENT_BLOCK_EXIT_CODE, 5)
        self.assertEqual(
            _RECURSION_BLOCKED_COMMANDS,
            frozenset({"run", "cast", "scout", "plan", "resume", "resume-run", "verify", "reply"}),
        )

    def test_blocks_dispatch_commands_for_subagent_and_worker_env(self) -> None:
        blocked_invocations = [
            (["run", "plan.json"], "run"),
            (["scout", "ws", "check files"], "scout"),
            (["plan", "ws", "do something"], "plan"),
            (["resume", "run-1", "task-1", "--prompt", "retry"], "resume"),
            (["resume-run", "run-1"], "resume-run"),
            (["verify", "run-1", "task-1"], "verify"),
        ]
        env_cases = [
            {"CASTRUN_SUBAGENT": "1", "CASTRUN_WORKER_TASK_ID": "t-sub-42"},
            {"CASTRUN_WORKER": "1", "CASTRUN_WORKER_TASK_ID": "t-worker-7"},
            {"CASTRUN_SUBAGENT": "1"},
        ]

        for extra_env in env_cases:
            with patch.dict(os.environ, extra_env, clear=False):
                for argv, cmd_name in blocked_invocations:
                    stderr_buf = io.StringIO()
                    with redirect_stderr(stderr_buf):
                        rc = cli_main(argv)
                    err_text = stderr_buf.getvalue()
                    self.assertEqual(rc, 5, msg=f"env={extra_env}, argv={argv}")
                    self.assertIn(EXACT_BLOCK_MESSAGE, err_text)
                    self.assertIn(cmd_name, err_text)
                    if "CASTRUN_WORKER_TASK_ID" in extra_env:
                        self.assertIn(extra_env["CASTRUN_WORKER_TASK_ID"], err_text)

    def test_allows_readonly_commands_in_subagent_env(self) -> None:
        home_path = Path(self._home.name)
        repo_dir = home_path / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        plan_path = home_path / "plan.json"
        plan_dict = {
            "run_name": "readonly-check",
            "tasks": [
                {
                    "id": "t1",
                    "prompt": "do work",
                    "workspace": str(repo_dir),
                }
            ],
        }
        plan_path.write_text(json.dumps(plan_dict), encoding="utf-8")

        store = RunStore(home_override=home_path, origin="unknown")
        manifest = RunManifest(
            run_id="run-ro-1",
            run_name="readonly-check",
            status="completed",
            created_at="2026-12-10T00:00:00Z",
            updated_at="2026-12-10T00:00:01Z",
            plan=PlanSpec(
                run_name="readonly-check",
                tasks=[TaskSpec(id="t1", prompt="do work", workspace=str(repo_dir))],
            ),
            results={
                "t1": TaskResult(
                    task_id="t1",
                    status="completed",
                    worker="cursor",
                    model="composer-2",
                )
            },
            origin="unknown",
        )
        store.save_manifest(manifest)

        fake_quota = QuotaSnapshot(
            agy_groups=[
                QuotaGroup(
                    name="Gemini Models",
                    buckets=[QuotaBucket(id="g", window="weekly", remaining_fraction=0.9)],
                )
            ]
        )

        readonly_invocations = [
            ["workspaces", "--json"],
            ["list", "--json", "--origin", "unknown"],
            ["status", "run-ro-1", "--json", "--origin", "unknown"],
            ["inspect", "run-ro-1", "--json", "--origin", "unknown"],
            ["preview", str(plan_path), "--json", "--origin", "unknown"],
        ]

        with (
            patch.dict(
                os.environ,
                {"CASTRUN_SUBAGENT": "1", "CASTRUN_DEPTH": "1", "CASTRUN_WORKER_TASK_ID": "t-ro"},
                clear=False,
            ),
            patch("castrun.cli.get_quota_snapshot", return_value=fake_quota),
        ):
            for argv in readonly_invocations:
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = cli_main(argv)
                self.assertEqual(rc, 0, msg=f"argv={argv}, stderr={err_buf.getvalue()}")
                self.assertEqual(err_buf.getvalue(), "", msg=f"argv={argv}")
                json.loads(out_buf.getvalue())

    def test_blocks_dispatch_commands_bilingual_and_exit_code_invariant(self) -> None:
        env_guard = {
            "CASTRUN_SUBAGENT": "1",
            "CASTRUN_WORKER_TASK_ID": "t-bilingual-9",
        }
        with patch.dict(os.environ, env_guard, clear=False):
            # 1. --lang en produces English recursion guard with exit code 5
            err_en = io.StringIO()
            with redirect_stderr(err_en):
                rc_en = cli_main(["--lang", "en", "run", "plan.json"])
            self.assertEqual(rc_en, SUBAGENT_BLOCK_EXIT_CODE)
            self.assertIn("You are a dispatched Worker", err_en.getvalue())
            self.assertIn("command: castrun run", err_en.getvalue())
            self.assertIn("task: t-bilingual-9", err_en.getvalue())

            # 2. CASTRUN_LANG=en without --lang flag also produces English recursion guard
            err_env_en = io.StringIO()
            with (
                patch.dict(os.environ, {"CASTRUN_LANG": "en"}, clear=False),
                redirect_stderr(err_env_en),
            ):
                rc_env_en = cli_main(["scout", "ws", "inspect"])
            self.assertEqual(rc_env_en, SUBAGENT_BLOCK_EXIT_CODE)
            self.assertIn("You are a dispatched Worker", err_env_en.getvalue())
            self.assertIn("command: castrun scout", err_env_en.getvalue())

            # 3. --lang zh-CN overrides CASTRUN_LANG=en and produces Chinese recursion guard
            err_zh = io.StringIO()
            with (
                patch.dict(os.environ, {"CASTRUN_LANG": "en"}, clear=False),
                redirect_stderr(err_zh),
            ):
                rc_zh = cli_main(["--lang", "zh-CN", "self", "list"])
            self.assertEqual(rc_zh, SUBAGENT_BLOCK_EXIT_CODE)
            self.assertIn(EXACT_BLOCK_MESSAGE, err_zh.getvalue())
            self.assertIn("命令: castrun self", err_zh.getvalue())
            self.assertIn("任务: t-bilingual-9", err_zh.getvalue())


if __name__ == "__main__":
    unittest.main()
