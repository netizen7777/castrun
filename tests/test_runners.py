"""Tests for CLI command building, NDJSON parsing, dynamic runner routing, and rate-limit detection."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import main as cli_main
from castrun.config import init_default_config
from castrun.engine import _resolve_worker_option
from castrun.executor_rules import ensure_rule_dir
from castrun.models import TaskSpec
from castrun.registry import load_agents_registry
from castrun.runners import get_runner
from castrun.runners.acp import AcpRunner
from castrun.runners.antigravity import AntigravityRunner
from castrun.runners.base import BaseRunner, ParsedEvent, RunContext, detect_rate_limit, execute_process
from castrun.runners.claude import CLAUDE_STRIP_ENV_VARS, ClaudeRunner
from castrun.runners.codex import CODEX_STRIP_ENV_VARS, CodexRunner
from castrun.runners.cursor import CURSOR_STRIP_ENV_VARS, CursorRunner, _format_cursor_model


class TestRunners(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {"CASTRUN_HOME": self._home.name})
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._home.cleanup()

    def test_get_runner_dynamic_registry_routing(self) -> None:
        self.assertIsInstance(get_runner("antigravity"), AntigravityRunner)
        self.assertIsInstance(get_runner("cursor"), CursorRunner)
        self.assertIsInstance(get_runner("claude"), ClaudeRunner)
        self.assertIsInstance(get_runner("codex"), CodexRunner)

        for acp_worker in ("codebuddy", "gemini-cli", "qwen"):
            runner = get_runner(acp_worker)
            self.assertIsInstance(runner, AcpRunner)
            self.assertEqual(runner.worker_name, acp_worker)

        custom_agents = {
            "custom-acp": {
                "name": "Custom ACP",
                "transport": "acp",
                "command": ["custom-cli", "--acp"],
                "binary": "custom-cli",
            },
            "non-acp-custom": {
                "name": "Non ACP",
                "transport": "cli",
                "command": ["non-acp"],
                "binary": "non-acp",
            },
        }
        Path(self._home.name, "agents.json").write_text(json.dumps(custom_agents), encoding="utf-8")

        custom_runner = get_runner("custom-acp", home_override=self._home.name)
        self.assertIsInstance(custom_runner, AcpRunner)
        self.assertEqual(custom_runner.build_command(RunContext(task_id="t", prompt="p", primary_dir=".")), ["custom-cli", "--acp"])

        with self.assertRaises(ValueError):
            get_runner("non-acp-custom", home_override=self._home.name)
        with self.assertRaises(ValueError):
            get_runner("unknown-worker")

    def test_antigravity_command_and_events(self) -> None:
        runner = get_runner("antigravity")
        ctx = RunContext(
            task_id="t1",
            prompt="- leading dash prompt",
            primary_dir="/tmp/repo-a",
            add_dirs=["/tmp/repo-b"],
            model="gemini-3.8-flash-low",
            timeout_seconds=120,
            read_only=False,
        )
        argv = runner.build_command(ctx, resume_session_id="conv-123")
        self.assertEqual(argv[0], "agy")
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertIn("--resume", argv)
        self.assertIn(str(ensure_rule_dir("antigravity")), argv)
        self.assertTrue((ensure_rule_dir("antigravity") / "AGENTS.md").is_file())
        self.assertEqual(argv[-1], "--print=- leading dash prompt")

        ro_ctx = RunContext(
            task_id="t2",
            prompt="plan",
            primary_dir="/tmp/repo-a",
            read_only=True,
        )
        ro_argv = runner.build_command(ro_ctx)
        self.assertIn("--mode", ro_argv)
        self.assertIn("plan", ro_argv)
        self.assertNotIn("--disable-slash-commands", ro_argv)
        self.assertNotIn("--effort", ro_argv)

        # Effort pass-through when model does not end with a tier suffix
        eff_argv = runner.build_command(
            RunContext(
                task_id="t-eff-1",
                prompt="think hard",
                primary_dir="/tmp/repo-a",
                model="gemini-4-neon",
                effort="HIGH",
            )
        )
        eff_idx = eff_argv.index("--effort")
        self.assertEqual(eff_argv[eff_idx + 1], "high")
        self.assertLess(eff_idx, len(eff_argv) - 1)
        self.assertEqual(eff_argv[-1], "--print=think hard")

        # Skip --effort when model already carries an effort suffix
        for suffix in ("-none", "-low", "-medium", "-high", "-xhigh", "-max"):
            suffixed_argv = runner.build_command(
                RunContext(
                    task_id="t-eff-skip",
                    prompt="p",
                    primary_dir="/tmp/repo-a",
                    model=f"gemini-4-carbon{suffix}",
                    effort="high",
                )
            )
            self.assertNotIn("--effort", suffixed_argv, msg=f"suffix={suffix}")

        ev1 = runner.parse_event('{"event":"init","conversation_id":"b5178577","init":{"model":"gemini-3.8-flash-low"}}')
        self.assertIsNotNone(ev1)
        self.assertEqual(ev1.session_id, "b5178577")

        ev2 = runner.parse_event('{"event":"step_update","step_update":{"conversation_id":"b5178577","step_type":"agent_response","text_delta":"OK"}}')
        self.assertEqual(ev2.text_delta, "OK")

        ev3 = runner.parse_event(
            '{"event":"result","result":{"conversation_id":"b5178577","status":"SUCCESS","response":"OK\\n","duration_seconds":12.5,"num_turns":2,"usage":{"input_tokens":1000,"output_tokens":200,"thinking_tokens":50,"cache_read_tokens":3000,"total_tokens":1200}}}'
        )
        self.assertEqual(ev3.final_response, "OK\n")
        self.assertFalse(ev3.is_error)
        self.assertEqual(
            ev3.usage,
            {
                "input_tokens": 1000,
                "output_tokens": 200,
                "cache_read_input_tokens": 3000,
                "thinking_tokens": 50,
                "total_tokens": 1200,
                "num_turns": 2,
                "duration_seconds": 12.5,
            },
        )

    def test_cursor_command_and_events(self) -> None:
        runner = get_runner("cursor")
        ctx = RunContext(
            task_id="t1",
            prompt="implement feature",
            primary_dir="/tmp/repo-a",
            add_dirs=["/tmp/repo-b"],
            model="composer-2.5",
        )
        argv = runner.build_command(ctx, resume_session_id="4b570617")
        self.assertEqual(argv[:4], ["agent", "-p", "--output-format", "stream-json"])
        self.assertIn("--force", argv)
        self.assertIn("--trust", argv)
        self.assertIn("--workspace", argv)
        self.assertIn("--add-dir", argv)
        self.assertIn(str(ensure_rule_dir("cursor")), argv)
        rule_file = ensure_rule_dir("cursor") / ".cursor" / "rules" / "dispatch-executor.mdc"
        self.assertIn("alwaysApply: true", rule_file.read_text(encoding="utf-8"))
        self.assertIn("--resume", argv)
        self.assertEqual(argv[-1], "implement feature")

        ev_init = runner.parse_event('{"type":"system","subtype":"init","session_id":"4b570617","model":"Composer 2.5"}')
        self.assertEqual(ev_init.session_id, "4b570617")
        ev_res = runner.parse_event(
            '{"type":"result","subtype":"success","is_error":false,"result":"Done","session_id":"4b570617","duration_ms":4500,"usage":{"inputTokens":500,"outputTokens":120,"cacheReadTokens":2000,"cacheWriteTokens":0,"reasoningTokens":30}}'
        )
        self.assertEqual(ev_res.final_response, "Done")
        self.assertFalse(ev_res.is_error)
        self.assertEqual(
            ev_res.usage,
            {
                "input_tokens": 500,
                "output_tokens": 120,
                "cache_read_input_tokens": 2000,
                "cache_creation_input_tokens": 0,
                "reasoning_tokens": 30,
                "duration_ms": 4500,
            },
        )

    def test_claude_command_prepare_env_and_events(self) -> None:
        runner = get_runner("claude")
        self.assertIsInstance(runner, ClaudeRunner)
        self.assertEqual(runner.worker_name, "claude")
        self.assertEqual(CLAUDE_STRIP_ENV_VARS, frozenset({"CLAUDECODE"}))

        base_env = {"CLAUDECODE": "1", "ANTHROPIC_API_KEY": "sk-ant-123", "PATH": "/usr/bin"}
        snapshot = dict(base_env)
        prepared = runner.prepare_env(base_env, RunContext(task_id="t-cl-env", prompt="hi", primary_dir="/tmp/repo-a"))
        self.assertEqual(base_env, snapshot)
        self.assertNotIn("CLAUDECODE", prepared)
        self.assertEqual(prepared["ANTHROPIC_API_KEY"], "sk-ant-123")
        self.assertEqual(prepared["PATH"], "/usr/bin")

        ctx = RunContext(
            task_id="t-cl-1",
            prompt="- leading dash prompt",
            primary_dir="/tmp/repo-a",
            add_dirs=["/tmp/repo-b", "/tmp/repo-c"],
            model="claude-sonnet",
            effort="HIGH",
            max_turns=6,
            read_only=False,
        )
        argv = runner.build_command(ctx, resume_session_id="cl-sess-1")
        self.assertEqual(argv[:5], ["claude", "-p", "--output-format", "stream-json", "--verbose"])
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertNotIn("--permission-mode", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertEqual(argv[argv.index("--max-turns") + 1], "6")
        self.assertEqual(argv[argv.index("--resume") + 1], "cl-sess-1")
        self.assertIn("--add-dir", argv)
        self.assertIn("/tmp/repo-b", argv)
        self.assertIn("/tmp/repo-c", argv)
        sys_idx = argv.index("--append-system-prompt")
        self.assertIn("纯执行节点", argv[sys_idx + 1])
        self.assertEqual(argv[-2:], ["--", "- leading dash prompt"])

        ro_argv = runner.build_command(
            RunContext(
                task_id="t-cl-ro",
                prompt="review only",
                primary_dir="/tmp/repo-a",
                read_only=True,
                system_prefix="",
                model="auto",
            )
        )
        self.assertEqual(ro_argv[ro_argv.index("--permission-mode") + 1], "plan")
        self.assertNotIn("--dangerously-skip-permissions", ro_argv)
        self.assertNotIn("--append-system-prompt", ro_argv)
        self.assertNotIn("--model", ro_argv)
        self.assertEqual(ro_argv[-2:], ["--", "review only"])

        custom_prefix_argv = runner.build_command(
            RunContext(
                task_id="t-cl-custom",
                prompt="check",
                primary_dir="/tmp/repo-a",
                system_prefix="custom rule",
            )
        )
        self.assertEqual(custom_prefix_argv[custom_prefix_argv.index("--append-system-prompt") + 1], "custom rule")

        ev_sys = runner.parse_event('{"type":"system","subtype":"init","session_id":"cl-sess-1"}')
        self.assertIsNotNone(ev_sys)
        self.assertEqual(ev_sys.session_id, "cl-sess-1")
        self.assertFalse(ev_sys.activity)

        ev_asst = runner.parse_event(
            '{"type":"assistant","session_id":"cl-sess-1","message":{"content":[{"type":"text","text":"Hel"},{"type":"text","text":"lo"}]}}'
        )
        self.assertEqual(ev_asst.session_id, "cl-sess-1")
        self.assertEqual(ev_asst.text_delta, "Hello")
        self.assertTrue(ev_asst.activity)

        ev_res = runner.parse_event(
            '{"type":"result","subtype":"success","is_error":false,"result":"Done","session_id":"cl-sess-1","duration_ms":2100,"num_turns":3,"total_cost_usd":0.12,'
            '"usage":{"input_tokens":800,"output_tokens":150,"cache_read_input_tokens":1200,"cache_creation_input_tokens":400}}'
        )
        self.assertEqual(ev_res.final_response, "Done")
        self.assertFalse(ev_res.is_error)
        self.assertEqual(
            ev_res.usage,
            {
                "input_tokens": 800,
                "output_tokens": 150,
                "cache_read_input_tokens": 1200,
                "cache_creation_input_tokens": 400,
                "total_cost_usd": 0.12,
                "num_turns": 3,
                "duration_ms": 2100,
            },
        )

        ev_err = runner.parse_event('{"type":"error","session_id":"cl-sess-1","error":{"message":"rate limit hit"}}')
        self.assertTrue(ev_err.is_error)
        self.assertEqual(ev_err.error_message, "rate limit hit")

    def test_codex_command_prepare_env_and_events(self) -> None:
        runner = get_runner("codex")
        self.assertIsInstance(runner, CodexRunner)
        self.assertEqual(runner.worker_name, "codex")
        self.assertEqual(CODEX_STRIP_ENV_VARS, frozenset({"CODEX_THREAD_ID"}))

        base_env = {"CODEX_THREAD_ID": "th-999", "OPENAI_API_KEY": "sk-oa-123", "PATH": "/usr/bin"}
        snapshot = dict(base_env)
        prepared = runner.prepare_env(base_env, RunContext(task_id="t-cx-env", prompt="hi", primary_dir="/tmp/repo-a"))
        self.assertEqual(base_env, snapshot)
        self.assertNotIn("CODEX_THREAD_ID", prepared)
        self.assertEqual(prepared["OPENAI_API_KEY"], "sk-oa-123")
        self.assertEqual(prepared["PATH"], "/usr/bin")

        ctx = RunContext(
            task_id="t-cx-1",
            prompt="implement feature",
            primary_dir="/tmp/repo-a",
            model="gpt-5.4",
            effort="HIGH",
            read_only=False,
        )
        argv = runner.build_command(ctx)
        self.assertEqual(argv[:3], ["codex", "exec", "--json"])
        self.assertIn("--full-auto", argv)
        self.assertNotIn("--sandbox", argv)
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-5.4")
        self.assertEqual(argv[argv.index("-c") + 1], "model_reasoning_effort=high")
        self.assertEqual(argv[-1], "implement feature")

        resume_argv = runner.build_command(
            RunContext(
                task_id="t-cx-2",
                prompt="continue",
                primary_dir="/tmp/repo-a",
                model="auto",
                read_only=True,
            ),
            resume_session_id="0199a213-1111",
        )
        self.assertEqual(resume_argv[:5], ["codex", "exec", "resume", "0199a213-1111", "--json"])
        self.assertEqual(resume_argv[resume_argv.index("--sandbox") + 1], "read-only")
        self.assertNotIn("--full-auto", resume_argv)
        self.assertNotIn("-m", resume_argv)
        self.assertEqual(resume_argv[-1], "continue")

        ev_start = runner.parse_event('{"type":"thread.started","thread_id":"0199a213-1111"}')
        self.assertIsNotNone(ev_start)
        self.assertEqual(ev_start.session_id, "0199a213-1111")
        self.assertFalse(ev_start.activity)

        ev_msg = runner.parse_event(
            '{"type":"item.completed","item":{"id":"item_1","type":"agent_message","text":"All tests pass."}}'
        )
        self.assertEqual(ev_msg.text_delta, "All tests pass.")
        self.assertTrue(ev_msg.activity)

        ev_cmd = runner.parse_event(
            '{"type":"item.completed","item":{"id":"item_2","type":"command_execution","command":"pytest"}}'
        )
        self.assertIsNone(ev_cmd.text_delta)
        self.assertTrue(ev_cmd.activity)

        ev_turn = runner.parse_event(
            '{"type":"turn.completed","usage":{"input_tokens":24763,"cached_input_tokens":24448,"output_tokens":122}}'
        )
        self.assertEqual(
            ev_turn.usage,
            {
                "input_tokens": 24763,
                "output_tokens": 122,
                "cache_read_input_tokens": 24448,
            },
        )
        self.assertTrue(ev_turn.activity)

        ev_err = runner.parse_event('{"type":"error","message":"authentication failed"}')
        self.assertTrue(ev_err.is_error)
        self.assertEqual(ev_err.error_message, "authentication failed")

    def test_rate_limit_detection(self) -> None:
        self.assertTrue(detect_rate_limit("HTTP 429 Too Many Requests"))
        self.assertTrue(detect_rate_limit("Error: quota_exceeded for model"))
        self.assertTrue(detect_rate_limit("Individual quota reached. Please upgrade your subscription."))
        self.assertTrue(detect_rate_limit("Usage limit reached for now"))
        self.assertFalse(detect_rate_limit("SyntaxError: unexpected token"))

    def test_cursor_format_model_and_command(self) -> None:
        self.assertEqual(
            _format_cursor_model("claude-opus", "1m", "high"),
            "claude-opus[context=1m,effort=high]",
        )
        self.assertEqual(
            _format_cursor_model("claude-opus[fast=false]", "1m", None),
            "claude-opus[fast=false,context=1m]",
        )
        self.assertEqual(
            _format_cursor_model("claude-opus[context=200k]", "1m", None),
            "claude-opus[context=200k]",
        )
        self.assertEqual(
            _format_cursor_model("model-high", "auto", "low"),
            "model-high",
        )

        runner = get_runner("cursor")
        argv = runner.build_command(
            RunContext(
                task_id="t3",
                prompt="check",
                primary_dir="/tmp/repo-a",
                model="claude-opus",
                context_window="1m",
                effort="medium",
            )
        )
        self.assertEqual(argv[argv.index("--model") + 1], "claude-opus[context=1m,effort=medium]")

    def test_task_spec_and_resolve_worker_option(self) -> None:
        task = TaskSpec.from_dict(
            {
                "id": "t4",
                "prompt": "do work",
                "workspace": "sample-ws",
                "context_window": " 400k ",
                "effort": " LOW ",
            }
        )
        self.assertEqual(task.context_window, "400k")
        self.assertEqual(task.effort, "low")

        cfg = {
            "worker_options": {
                "codebuddy": {
                    "context_window": "auto",
                    "effort": {"fast": "low", "balanced": "medium"},
                }
            }
        }
        self.assertEqual(_resolve_worker_option("300k", "codebuddy", "fast", "context_window", cfg), "300k")
        self.assertEqual(_resolve_worker_option(None, "codebuddy", "fast", "effort", cfg), "low")
        self.assertEqual(_resolve_worker_option(None, "codebuddy", "fast", "context_window", cfg), "auto")
        self.assertIsNone(_resolve_worker_option(None, "codebuddy", "strong", "effort", cfg))
        self.assertIsNone(_resolve_worker_option(None, "cursor", "fast", "context_window", cfg))

    def test_codebuddy_prepare_env_strips_19_reserved_vars_and_preserves_auth(self) -> None:
        cb_entry = load_agents_registry()["codebuddy"]
        self.assertEqual(len(cb_entry.strip_env), 19)
        runner = get_runner("codebuddy")
        self.assertIsInstance(runner, AcpRunner)
        ctx = RunContext(task_id="t-cb-env", prompt="hi", primary_dir=self._home.name)
        base_env = {key: f"val-{key}" for key in cb_entry.strip_env}
        base_env.update(
            {
                "CODEBUDDY_API_KEY": "secret-key",
                "CODEBUDDY_AUTH_TOKEN": "secret-token",
                "CODEBUDDY_BASE_URL": "https://example.invalid",
                "CODEBUDDY_CONFIG_DIR": "/tmp/cb-cfg",
                "PATH": "/usr/bin:/bin",
            }
        )
        original_snapshot = dict(base_env)

        prepared = runner.prepare_env(base_env, ctx)

        self.assertEqual(base_env, original_snapshot)
        for key in cb_entry.strip_env:
            self.assertNotIn(key, prepared)
        self.assertEqual(prepared["CODEBUDDY_API_KEY"], "secret-key")
        self.assertEqual(prepared["CODEBUDDY_AUTH_TOKEN"], "secret-token")
        self.assertEqual(prepared["CODEBUDDY_BASE_URL"], "https://example.invalid")
        self.assertEqual(prepared["CODEBUDDY_CONFIG_DIR"], "/tmp/cb-cfg")
        self.assertEqual(prepared["PATH"], "/usr/bin:/bin")

    def test_cursor_prepare_env_strips_session_vars_and_preserves_others(self) -> None:
        self.assertEqual(
            CURSOR_STRIP_ENV_VARS,
            frozenset({"CURSOR_CONVERSATION_ID", "CURSOR_REQUEST_ID"}),
        )
        runner = get_runner("cursor")
        ctx = RunContext(task_id="t-cur-env", prompt="hi", primary_dir=self._home.name)
        base_env = {
            "CURSOR_CONVERSATION_ID": "conv-abc",
            "CURSOR_REQUEST_ID": "req-xyz",
            "CURSOR_API_KEY": "cur-key",
            "PATH": "/usr/bin:/bin",
        }
        original_snapshot = dict(base_env)

        prepared = runner.prepare_env(base_env, ctx)

        self.assertEqual(base_env, original_snapshot)
        self.assertNotIn("CURSOR_CONVERSATION_ID", prepared)
        self.assertNotIn("CURSOR_REQUEST_ID", prepared)
        self.assertEqual(prepared["CURSOR_API_KEY"], "cur-key")
        self.assertEqual(prepared["PATH"], "/usr/bin:/bin")

    def test_execute_process_injects_worker_guard_and_strips_codebuddy_vars(self) -> None:
        cb_entry = load_agents_registry()["codebuddy"]

        class _StubCodeBuddyEnvRunner(AcpRunner):
            async def execute(
                self,
                ctx: RunContext,
                events_path: Path,
                stderr_path: Path,
                resume_session_id: str | None = None,
            ):
                return None

            def build_command(
                self,
                ctx: RunContext,
                resume_session_id: str | None = None,
            ) -> list[str]:
                return [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]

            def parse_event(self, raw_line: str) -> ParsedEvent | None:
                return None

        stub_runner = _StubCodeBuddyEnvRunner(cb_entry)
        base_prepare = BaseRunner.prepare_env(
            stub_runner,
            {"KEEP": "1"},
            RunContext(task_id="t-base", prompt="p", primary_dir=self._home.name),
        )
        self.assertEqual(base_prepare, {"KEEP": "1"})

        injected_parent_env = {key: f"leak-{idx}" for idx, key in enumerate(sorted(cb_entry.strip_env))}
        injected_parent_env["CODEBUDDY_API_KEY"] = "kept-api-key"

        events_path = Path(self._home.name) / "events.jsonl"
        stderr_path = Path(self._home.name) / "stderr.log"
        ctx = RunContext(
            task_id="task-worker-42",
            prompt="check env",
            primary_dir=self._home.name,
            extra_env={"CUSTOM_FLAG": "yes", "CASTRUN_WORKER": "0"},
        )

        with patch.dict(os.environ, injected_parent_env, clear=False):
            result = asyncio.run(
                execute_process(
                    stub_runner,
                    ctx,
                    events_path=events_path,
                    stderr_path=stderr_path,
                )
            )

        self.assertEqual(result.exit_code, 0)
        child_env = json.loads(result.response_text)
        self.assertEqual(child_env.get("CASTRUN_WORKER"), "1")
        self.assertEqual(child_env.get("CASTRUN_WORKER_TASK_ID"), "task-worker-42")
        self.assertEqual(child_env.get("CUSTOM_FLAG"), "yes")
        self.assertEqual(child_env.get("CODEBUDDY_API_KEY"), "kept-api-key")
        for key in cb_entry.strip_env:
            self.assertNotIn(key, child_env)

    def test_cli_blocks_recursive_dispatch_commands_in_worker_env(self) -> None:
        init_default_config(force=True)
        blocked_invocations = [
            ["run", "plan.json"],
            ["plan", "ws", "do something"],
            ["resume", "run-1", "task-1", "--prompt", "retry"],
            ["scout", "ws", "check files"],
        ]
        with patch.dict(
            os.environ,
            {"CASTRUN_WORKER": "1", "CASTRUN_WORKER_TASK_ID": "t-sub-9"},
            clear=False,
        ):
            for argv in blocked_invocations:
                stderr_buf = io.StringIO()
                with redirect_stderr(stderr_buf):
                    rc = cli_main(argv)
                err_text = stderr_buf.getvalue()
                self.assertEqual(rc, 5, msg=f"Expected exit code 5 for {argv}")
                self.assertIn(
                    "你是被派来执行任务的 Worker，禁止再次调用 castrun 向下派发；"
                    "请直接完成本任务，做不到的部分写入最终汇报。",
                    err_text,
                )
                self.assertIn("t-sub-9", err_text)

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc_ws = cli_main(["workspaces", "--json"])
            self.assertEqual(rc_ws, 0)
            self.assertEqual(stderr_buf.getvalue(), "")
            parsed_ws = json.loads(stdout_buf.getvalue())
            self.assertIsInstance(parsed_ws, list)


if __name__ == "__main__":
    unittest.main()
