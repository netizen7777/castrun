"""Tests for watchdog stall detection, model chains, usage parsing, and audit."""

from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun.audit import audit_conversation, format_audit
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.models import PlanSpec, TaskSpec
from castrun.quota import POOL_GEMINI, resolve_model_chain, resolve_model_for_worker
from castrun.runners.base import BaseRunner, ParsedEvent, ProcessResult, RunContext, execute_process


class _ShellRunner(BaseRunner):
    worker_name = "fake"

    def __init__(self, script: str) -> None:
        self.script = script

    def build_command(self, ctx, resume_session_id=None):
        return ["bash", "-c", self.script]

    def parse_event(self, raw_line):
        try:
            obj = json.loads(raw_line)
        except Exception:
            return None
        typ = obj.get("type")
        if typ == "system":
            return ParsedEvent(session_id=obj.get("session_id"), activity=False)
        if typ == "result":
            return ParsedEvent(
                session_id=obj.get("session_id"),
                final_response=obj.get("result"),
                is_error=bool(obj.get("is_error")),
                usage=obj.get("usage") if isinstance(obj.get("usage"), dict) else None,
            )
        return ParsedEvent(session_id=obj.get("session_id"), activity=True)


class TestWatchdog(unittest.TestCase):
    def _run(self, script: str, **kw):
        with tempfile.TemporaryDirectory() as d:
            ctx = RunContext(task_id="t", prompt="x", primary_dir=d, timeout_seconds=30, **kw)
            return asyncio.run(
                execute_process(_ShellRunner(script), ctx, Path(d) / "e.jsonl", Path(d) / "s.log")
            )

    def test_init_only_hang_is_killed_fast(self) -> None:
        res = self._run(
            'echo \'{"type":"system","subtype":"init","session_id":"s1"}\'; sleep 20',
            first_activity_timeout=2,
        )
        self.assertTrue(res.stalled)
        self.assertTrue(res.is_error)
        self.assertLess(res.duration_seconds, 10)

    def test_normal_run_with_usage(self) -> None:
        res = self._run(
            'echo \'{"type":"system","session_id":"s1"}\'; '
            'echo \'{"type":"result","is_error":false,"result":"ok","total_cost_usd":0,'
            '"usage":{"input_tokens":10,"output_tokens":2,"cache_read_input_tokens":5}}\'',
            first_activity_timeout=5,
            idle_timeout=5,
        )
        self.assertFalse(res.is_error)
        self.assertFalse(res.stalled)
        self.assertEqual(res.usage["input_tokens"], 10)
        self.assertEqual(res.usage["cache_read_input_tokens"], 5)


class TestModelChain(unittest.TestCase):
    def test_list_and_string(self) -> None:
        cfg = {"models": {"codebuddy": {"fast": ["a", "b"], "strong": "c"}}}
        self.assertEqual(resolve_model_chain("codebuddy", "fast", None, cfg), ["a", "b"])
        self.assertEqual(resolve_model_chain("codebuddy", "strong", None, cfg), ["c"])
        self.assertEqual(resolve_model_for_worker("codebuddy", "fast", None, cfg), "a")
        self.assertEqual(resolve_model_chain("codebuddy", "fast", "x", cfg), ["x"])


class TestAudit(unittest.TestCase):
    def test_audit_flags_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            logs = root / "brain" / "c1" / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            rows = [
                {"step_index": 1, "source": "MODEL", "model": "m", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 5},
                {"step_index": 2, "source": "MODEL", "model": "m", "input_tokens": 200000, "cache_read_tokens": 10, "output_tokens": 5},
            ]
            (logs / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
            rep = audit_conversation("c1", brain_dir=root / "brain", runs_dir=root / "runs")
            self.assertEqual(len(rep["cache_invalidations"]), 1)
            self.assertFalse(rep["cache_invalidations"][0]["model_switched"])
            self.assertEqual(rep["models"][0]["steps"], 2)
            self.assertEqual(rep["model_switches"]["total_switches"], 0)
            self.assertEqual(rep["model_switches"]["ping_pong_switches"], 0)

    def test_audit_tracks_one_way_switch_and_ping_pong(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            logs_one_way = root / "brain" / "c_oneway" / ".system_generated" / "logs"
            logs_one_way.mkdir(parents=True)
            one_way_rows = [
                {"step_index": 1, "source": "MODEL", "model": "A", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 5},
                {"step_index": 2, "source": "MODEL", "model": "B", "input_tokens": 3000, "cache_read_tokens": 0, "output_tokens": 5},
            ]
            (logs_one_way / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in one_way_rows))
            rep_one = audit_conversation("c_oneway", brain_dir=root / "brain", runs_dir=root / "runs")
            sw_one = rep_one["model_switches"]
            self.assertEqual(sw_one["total_switches"], 1)
            self.assertEqual(sw_one["ping_pong_switches"], 0)
            self.assertEqual(sw_one["switch_uncached_ratio"], 0.75)

            logs_pp = root / "brain" / "c_pp" / ".system_generated" / "logs"
            logs_pp.mkdir(parents=True)
            pp_rows = [
                {"step_index": 1, "source": "MODEL", "model": "neon", "input_tokens": 10_000, "cache_read_tokens": 0, "output_tokens": 5},
                {"step_index": 2, "source": "MODEL", "model": "hydrogen", "input_tokens": 120_000, "cache_read_tokens": 0, "output_tokens": 5},
                {"step_index": 3, "source": "MODEL", "model": "hydrogen", "input_tokens": 20_000, "cache_read_tokens": 120_000, "output_tokens": 5},
                {"step_index": 4, "source": "MODEL", "model": "neon", "input_tokens": 150_000, "cache_read_tokens": 0, "output_tokens": 5},
                {"step_index": 5, "source": "MODEL", "model": "hydrogen", "input_tokens": 160_000, "cache_read_tokens": 0, "output_tokens": 5},
            ]
            (logs_pp / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in pp_rows))
            rep_pp = audit_conversation("c_pp", brain_dir=root / "brain", runs_dir=root / "runs")
            sw_pp = rep_pp["model_switches"]
            self.assertEqual(sw_pp["total_switches"], 3)
            self.assertEqual(sw_pp["ping_pong_switches"], 3)
            self.assertEqual(sw_pp["switch_uncached_input"], 430_000)
            self.assertEqual(sw_pp["total_uncached_input"], 460_000)
            self.assertEqual(sw_pp["switch_uncached_ratio"], sw_pp["ping_pong_uncached_ratio"])
            self.assertEqual(len(sw_pp["transitions"]), 2)
            self.assertEqual(sw_pp["transitions"][0]["from"], "neon")
            self.assertEqual(sw_pp["transitions"][0]["to"], "hydrogen")
            self.assertEqual(sw_pp["transitions"][0]["uncached_input"], 280_000)
            self.assertEqual(sw_pp["transitions"][1]["from"], "hydrogen")
            self.assertEqual(sw_pp["transitions"][1]["to"], "neon")
            self.assertEqual(sw_pp["transitions"][1]["uncached_input"], 150_000)

            self.assertEqual(len(rep_pp["cache_invalidations"]), 3)
            self.assertTrue(all(item["model_switched"] for item in rep_pp["cache_invalidations"]))
            self.assertEqual(rep_pp["cache_invalidations"][0]["prev_model"], "neon")
            self.assertEqual(rep_pp["cache_invalidations"][1]["prev_model"], "hydrogen")

            rendered = format_audit(rep_pp)
            self.assertIn("模型切换统计", rendered)
            self.assertIn("双模型乒乓往返", rendered)
            self.assertIn("[切换自", rendered)

    def test_audit_gracefully_degrades_acp_without_token_usage(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            logs = root / "brain" / "c_acp" / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            (logs / "transcript.jsonl").write_text(
                json.dumps(
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "model": "m",
                        "input_tokens": 100,
                        "cache_read_tokens": 0,
                        "output_tokens": 5,
                    }
                ),
                encoding="utf-8",
            )
            runs = root / "runs"
            t1 = runs / "run-acp-1" / "tasks" / "t1"
            t1.mkdir(parents=True)
            (t1 / "summary.json").write_text(
                json.dumps(
                    {
                        "task_id": "t1",
                        "worker": "codebuddy",
                        "model": "fast-model",
                        "status": "completed",
                        "duration_seconds": 4.2,
                        "usage": {"acp_unavailable": True, "duration_ms": 4200, "num_turns": 3},
                    }
                ),
                encoding="utf-8",
            )
            t2 = runs / "run-acp-2" / "tasks" / "t2"
            t2.mkdir(parents=True)
            (t2 / "summary.json").write_text(
                json.dumps(
                    {
                        "task_id": "t2",
                        "worker": "qwen",
                        "model": "qwen3-coder",
                        "status": "completed",
                        "duration_seconds": 1.5,
                        "usage": {},
                    }
                ),
                encoding="utf-8",
            )
            t3 = runs / "run-cli-3" / "tasks" / "t3"
            t3.mkdir(parents=True)
            (t3 / "summary.json").write_text(
                json.dumps(
                    {
                        "task_id": "t3",
                        "worker": "cursor",
                        "model": "model-medium",
                        "status": "completed",
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 30,
                            "cache_read_input_tokens": 50,
                            "total_cost_usd": 0.01,
                        },
                    }
                ),
                encoding="utf-8",
            )

            rep = audit_conversation("c_acp", brain_dir=root / "brain", runs_dir=runs)
            ext = {w["task_id"]: w for w in rep["external_workers"]}
            self.assertEqual(set(ext.keys()), {"t1", "t2", "t3"})
            self.assertTrue(ext["t1"]["usage_unavailable"])
            self.assertEqual(ext["t1"]["usage_unavailable_reason"], "acp")
            self.assertEqual(ext["t1"]["duration_ms"], 4200)
            self.assertEqual(ext["t1"]["num_turns"], 3)

            self.assertTrue(ext["t2"]["usage_unavailable"])
            self.assertEqual(ext["t2"]["usage_unavailable_reason"], "acp")
            self.assertEqual(ext["t2"]["duration_ms"], 1500)
            self.assertIsNone(ext["t2"]["num_turns"])

            self.assertFalse(ext["t3"].get("usage_unavailable", False))

            rendered = format_audit(rep)
            self.assertIn(
                "`run-acp-1/t1` codebuddy:fast-model completed | usage: unavailable (acp) | duration=4200ms turns=3",
                rendered,
            )
            self.assertIn(
                "`run-acp-2/t2` qwen:qwen3-coder completed | usage: unavailable (acp) | duration=1500ms turns=-",
                rendered,
            )
            self.assertIn("in=120 cache=50 out=30", rendered)
            self.assertNotIn("in=0 cache=0", rendered)


class TestTimeoutDefaults(unittest.TestCase):
    def test_default_timeout_and_worker_watchdogs(self) -> None:
        from castrun.config import DEFAULT_CONFIG
        from castrun.engine import _effective_timeout, _watchdog_for
        from castrun.models import TaskSpec

        self.assertEqual(DEFAULT_CONFIG["default_timeout_seconds"], 2400)
        self.assertEqual(DEFAULT_CONFIG["handoff"]["context_warn_tokens"], 100000)
        t_default = TaskSpec(id="a", prompt="x", workspace="w")
        self.assertIsNone(t_default.timeout_seconds)
        self.assertEqual(_effective_timeout(t_default, DEFAULT_CONFIG), 2400)
        t_explicit = TaskSpec(id="b", prompt="x", workspace="w", timeout_seconds=600)
        self.assertEqual(_effective_timeout(t_explicit, DEFAULT_CONFIG), 600)
        # resume of legacy 900s tasks gets lifted to the new default
        t_legacy = TaskSpec(id="c", prompt="x", workspace="w", timeout_seconds=900)
        self.assertEqual(_effective_timeout(t_legacy, DEFAULT_CONFIG, at_least_default=True), 2400)
        self.assertEqual(TaskSpec.from_dict(t_default.to_dict()).timeout_seconds, None)
        for worker in ("cursor", "antigravity", "claude", "codex"):
            self.assertEqual(_watchdog_for(worker, DEFAULT_CONFIG), (180, 300))
        self.assertEqual(_watchdog_for("codebuddy", DEFAULT_CONFIG), (60, 120))
        self.assertEqual(_watchdog_for("gemini-cli", DEFAULT_CONFIG), (120, 240))
        self.assertEqual(_watchdog_for("qwen", DEFAULT_CONFIG), (120, 240))


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/app.py"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


class TestRateLimitWaterfall(unittest.TestCase):
    def test_gemini_cli_rate_limit_waterfalls_across_agy_pools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "app"
            _init_git_repo(repo)
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["default_track"] = "default"
            cfg["tracks"]["default"]["preferred_workers"] = ["gemini-cli", "antigravity", "cursor"]
            save_config(cfg, home_override=home)
            engine = DispatcherEngine(home_override=home)

            plan = PlanSpec(
                run_name="rl-waterfall",
                tasks=[TaskSpec(id="hop", workspace=str(repo), prompt="edit app")],
            )
            gemini_model = DEFAULT_CONFIG["models"]["antigravity"]["fast"][0]
            claude_model = DEFAULT_CONFIG["models"]["antigravity"]["fast"][1]
            calls: list[tuple[str, str]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((runner.worker_name, ctx.model))
                rate_limited = runner.worker_name == "gemini-cli" or (
                    runner.worker_name == "antigravity" and ctx.model == gemini_model
                )
                if rate_limited:
                    return ProcessResult(
                        exit_code=1,
                        duration_seconds=0.1,
                        session_id=None,
                        response_text="",
                        filtered_stderr="429 rate limit exceeded",
                        rate_limited=True,
                        is_error=True,
                        error_message="429 rate limit exceeded",
                    )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.2,
                    session_id="sess-claude",
                    response_text="OK",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.quota.is_worker_binary_available", return_value=True),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="test-waterfall")

            res = manifest.results["hop"]
            self.assertEqual(
                calls,
                [
                    ("gemini-cli", "auto"),
                    ("antigravity", gemini_model),
                    ("antigravity", claude_model),
                ],
            )
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.worker, "antigravity")
            self.assertEqual(res.model, claude_model)
            self.assertEqual(res.fallback_from, "gemini-cli:auto")
            self.assertEqual(len(res.attempts), 3)
            self.assertEqual(
                [(a["worker"], a["model"], a["ok"]) for a in res.attempts],
                [
                    ("gemini-cli", "auto", False),
                    ("antigravity", gemini_model, False),
                    ("antigravity", claude_model, True),
                ],
            )
            quota = json.loads((home / "state" / "quota.json").read_text(encoding="utf-8"))
            cooldowns = quota["cooldowns"]
            self.assertIn("gemini-cli", cooldowns)
            self.assertIn(f"antigravity:{POOL_GEMINI}", cooldowns)
            self.assertEqual(cooldowns["gemini-cli"]["worker"], "gemini-cli")
            self.assertEqual(cooldowns[f"antigravity:{POOL_GEMINI}"]["pool"], POOL_GEMINI)


if __name__ == "__main__":
    unittest.main()
