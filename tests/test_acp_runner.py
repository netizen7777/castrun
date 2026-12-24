"""Tests for generic pure-stdlib AcpRunner and ACP timeline/store integration."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun import __version__
from castrun.executor_rules import load_executor_rule
from castrun.registry import AgentEntry
from castrun.runners.acp import WRITE_TOOL_KINDS, AcpRunner
from castrun.runners.base import RunContext, execute_process
from castrun.store import _summarize_event_line
from castrun.timeline import parse_task_timeline

MOCK_ACP_SERVER_SCRIPT = textwrap.dedent(
    """\
    import json
    import os
    import signal
    import subprocess
    import sys
    import time

    SCENARIO = json.loads(os.environ.get("MOCK_ACP_SCENARIO", "{}"))
    RECORD_PATH = os.environ.get("MOCK_ACP_RECORD_PATH", "")
    record = {
        "server_pid": os.getpid(),
        "methods": [],
        "requests": [],
        "permission_responses": [],
        "env": dict(os.environ),
    }

    def save_record():
        if not RECORD_PATH:
            return
        with open(RECORD_PATH, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()

    def recv():
        line = sys.stdin.readline()
        if not line:
            return None
        return json.loads(line)

    child_proc = None
    next_srv_id = 1000

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        msg = json.loads(raw)
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        record["methods"].append(method)
        record["requests"].append({"method": method, "params": params})
        save_record()

        if method == "initialize":
            if SCENARIO.get("init_error"):
                send({"jsonrpc": "2.0", "id": req_id, "error": SCENARIO["init_error"]})
                continue
            caps = SCENARIO.get("agentCapabilities", {})
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": 1,
                        "agentCapabilities": caps,
                        "agentInfo": {"name": "mock-acp", "version": "1.0.0"},
                    },
                }
            )
            continue

        if method == "session/new":
            if SCENARIO.get("session_error"):
                send({"jsonrpc": "2.0", "id": req_id, "error": SCENARIO["session_error"]})
                continue
            result = {"sessionId": SCENARIO.get("session_id", "sess-new-1")}
            if "configOptions" in SCENARIO:
                result["configOptions"] = SCENARIO["configOptions"]
            if "modes" in SCENARIO:
                result["modes"] = SCENARIO["modes"]
            if "models" in SCENARIO:
                result["models"] = SCENARIO["models"]
            send({"jsonrpc": "2.0", "id": req_id, "result": result})
            continue

        if method == "session/resume":
            result = {"sessionId": params.get("sessionId", "sess-resumed-1")}
            if "configOptions" in SCENARIO:
                result["configOptions"] = SCENARIO["configOptions"]
            send({"jsonrpc": "2.0", "id": req_id, "result": result})
            continue

        if method == "session/load":
            # Replay historical updates before responding to session/load.
            for upd in SCENARIO.get("replay_updates", []):
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": params.get("sessionId", "sess-load-1"),
                            "update": upd,
                        },
                    }
                )
            result = {"sessionId": params.get("sessionId", "sess-load-1")}
            if "configOptions" in SCENARIO:
                result["configOptions"] = SCENARIO["configOptions"]
            send({"jsonrpc": "2.0", "id": req_id, "result": result})
            continue

        if method in ("session/set_config_option", "session/set_model", "session/set_mode"):
            send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            continue

        if method == "session/prompt":
            if SCENARIO.get("prompt_error"):
                send({"jsonrpc": "2.0", "id": req_id, "error": SCENARIO["prompt_error"]})
                continue

            if SCENARIO.get("spawn_sleeper_pid_file"):
                child_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open(SCENARIO["spawn_sleeper_pid_file"], "w", encoding="utf-8") as fh:
                    fh.write(str(child_proc.pid))

            if SCENARIO.get("hang_on_prompt"):
                time.sleep(float(SCENARIO.get("hang_seconds", 30)))
                send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
                continue

            if SCENARIO.get("stderr_text"):
                sys.stderr.write(SCENARIO["stderr_text"])
                sys.stderr.flush()

            # Optional permission requests during prompt
            for perm in SCENARIO.get("permission_requests", []):
                next_srv_id += 1
                perm_req_id = next_srv_id
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": perm_req_id,
                        "method": "session/request_permission",
                        "params": {
                            "sessionId": params.get("sessionId"),
                            "toolCall": perm["toolCall"],
                            "options": perm.get(
                                "options",
                                [
                                    {"optionId": "opt-allow-once", "name": "Allow once", "kind": "allow_once"},
                                    {"optionId": "opt-allow-always", "name": "Allow always", "kind": "allow_always"},
                                    {"optionId": "opt-reject", "name": "Reject", "kind": "reject_once"},
                                ],
                            ),
                        },
                    }
                )
                perm_resp = recv()
                record["permission_responses"].append(
                    {"toolCall": perm["toolCall"], "response": perm_resp}
                )
                save_record()

            for upd in SCENARIO.get("prompt_updates", []):
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": params.get("sessionId"),
                            "update": upd,
                        },
                    }
                )

            prompt_res = {"stopReason": SCENARIO.get("stop_reason", "end_turn")}
            if "prompt_usage" in SCENARIO:
                prompt_res["usage"] = SCENARIO["prompt_usage"]
            send({"jsonrpc": "2.0", "id": req_id, "result": prompt_res})
            continue

        if method == "session/close":
            if SCENARIO.get("hang_on_close"):
                if SCENARIO.get("ignore_sigterm_on_close"):
                    signal.signal(signal.SIGTERM, signal.SIG_IGN)
                if SCENARIO.get("spawn_close_sleeper_pid_file"):
                    child_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                    with open(SCENARIO["spawn_close_sleeper_pid_file"], "w", encoding="utf-8") as fh:
                        fh.write(str(child_proc.pid))
                time.sleep(float(SCENARIO.get("hang_close_seconds", 60)))
                continue
            if SCENARIO.get("close_drop_stdout"):
                break
            if SCENARIO.get("support_session_close"):
                send({"jsonrpc": "2.0", "id": req_id, "result": {"closed": True}})
                if SCENARIO.get("exit_on_close"):
                    break
                continue

        send(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown method {method}"},
            }
        )
    """
)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class TestAcpRunner(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.server_script = self.root / "mock_acp_server.py"
        self.server_script.write_text(MOCK_ACP_SERVER_SCRIPT, encoding="utf-8")
        self.record_path = self.root / "record.json"
        self.events_path = self.root / "events.jsonl"
        self.stderr_path = self.root / "stderr.log"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_entry(
        self,
        *,
        agent_id: str = "mock-acp",
        login: str = "mock-cli login",
        strip_env: list[str] | None = None,
    ) -> AgentEntry:
        return AgentEntry(
            id=agent_id,
            name="Mock ACP",
            transport="acp",
            command=[sys.executable, "-u", str(self.server_script)],
            binary=sys.executable,
            login=login,
            strip_env=strip_env or [],
        )

    def _run(
        self,
        entry: AgentEntry,
        ctx: RunContext,
        scenario: dict,
        *,
        resume_session_id: str | None = None,
    ):
        runner = AcpRunner(entry)
        ctx.extra_env = {
            **ctx.extra_env,
            "MOCK_ACP_SCENARIO": json.dumps(scenario, ensure_ascii=False),
            "MOCK_ACP_RECORD_PATH": str(self.record_path),
        }
        return asyncio.run(
            execute_process(
                runner,
                ctx,
                self.events_path,
                self.stderr_path,
                resume_session_id=resume_session_id,
            )
        )

    def _load_record(self) -> dict:
        return json.loads(self.record_path.read_text(encoding="utf-8"))

    # 1. New session + configOptions negotiation + streaming updates + timeline/store parsing
    def test_new_session_config_negotiation_streaming_and_timeline(self) -> None:
        scenario = {
            "session_id": "sess-001",
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "currentValue": "default-model",
                    "options": [
                        {"value": "default-model", "name": "Default"},
                        {"value": "gemini-pro", "name": "Gemini Pro"},
                    ],
                },
                {
                    "id": "mode",
                    "category": "mode",
                    "currentValue": "code",
                    "options": [
                        {"value": "code", "name": "Code"},
                        {"value": "plan", "name": "Plan"},
                    ],
                },
                {
                    "id": "thought_level",
                    "category": "thought_level",
                    "currentValue": "medium",
                    "options": [
                        {"value": "low", "name": "Low"},
                        {"value": "medium", "name": "Medium"},
                        {"value": "high", "name": "High"},
                    ],
                },
            ],
            "prompt_updates": [
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "Analyzing "},
                },
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "codebase"},
                },
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-1",
                    "title": "Read README.md",
                    "kind": "read",
                    "status": "in_progress",
                    "rawInput": {"path": "README.md"},
                },
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-1",
                    "status": "completed",
                },
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "Hello "},
                },
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "ACP!"},
                },
            ],
        }
        ctx = RunContext(
            task_id="t-new",
            prompt="Inspect README",
            primary_dir=str(self.root),
            add_dirs=[str(self.root / "extra-a"), str(self.root / "extra-b")],
            model="gemini-pro",
            read_only=True,
            effort="high",
            enable_mcp=False,
        )
        res = self._run(self._make_entry(), ctx, scenario)

        self.assertFalse(res.is_error, msg=res.error_message)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.session_id, "sess-001")
        self.assertEqual(res.response_text, "Hello ACP!")
        self.assertTrue(res.usage.get("acp_unavailable"))
        self.assertEqual(res.usage.get("num_turns"), 1)
        self.assertIn("duration_ms", res.usage)

        rec = self._load_record()
        # Verify initialize payload
        init_req = next(r for r in rec["requests"] if r["method"] == "initialize")
        self.assertEqual(init_req["params"]["protocolVersion"], 1)
        self.assertEqual(
            init_req["params"]["clientCapabilities"],
            {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
        )
        self.assertEqual(init_req["params"]["clientInfo"], {"name": "castrun", "version": __version__})

        # Verify session/new disables MCP servers when enable_mcp=False
        new_req = next(r for r in rec["requests"] if r["method"] == "session/new")
        self.assertEqual(new_req["params"]["cwd"], str(self.root))
        self.assertEqual(new_req["params"]["mcpServers"], [])

        # Verify configOptions negotiated model, read-only mode, and effort
        set_cfg_reqs = [r["params"] for r in rec["requests"] if r["method"] == "session/set_config_option"]
        self.assertIn({"sessionId": "sess-001", "configId": "model", "value": "gemini-pro"}, set_cfg_reqs)
        self.assertIn({"sessionId": "sess-001", "configId": "mode", "value": "plan"}, set_cfg_reqs)
        self.assertIn({"sessionId": "sess-001", "configId": "thought_level", "value": "high"}, set_cfg_reqs)

        # Verify first-turn prompt includes executor.md rule and add_dirs
        prompt_req = next(r for r in rec["requests"] if r["method"] == "session/prompt")
        sent_text = prompt_req["params"]["prompt"][0]["text"]
        self.assertIn(load_executor_rule().splitlines()[0], sent_text)
        self.assertIn(str(self.root / "extra-a"), sent_text)
        self.assertIn(str(self.root / "extra-b"), sent_text)
        self.assertTrue(sent_text.endswith("Inspect README"))

        # Verify timeline parsing & store snippet summarization
        timeline = parse_task_timeline([self.events_path])
        self.assertEqual([i["kind"] for i in timeline], ["init", "thinking", "tool", "reply", "result"])
        self.assertIn("gemini-pro", timeline[0]["title"])
        self.assertEqual(timeline[1]["detail"], "Analyzing codebase")
        self.assertIn("Read README.md", timeline[2]["title"])
        self.assertEqual(timeline[3]["detail"], "Hello ACP!")

        raw_lines = [l for l in self.events_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        summaries = [_summarize_event_line(l) for l in raw_lines]
        self.assertTrue(any(s and s.startswith("init model=gemini-pro") for s in summaries))
        self.assertTrue(any(s and "Read README.md" in s for s in summaries))
        self.assertTrue(any(s and "reply: Hello" in s for s in summaries))

    def test_model_auto_default_skipped_and_system_prefix_modes(self) -> None:
        scenario = {
            "session_id": "sess-auto",
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "currentValue": "builtin-model",
                    "options": [{"value": "builtin-model", "name": "Builtin"}],
                }
            ],
            "prompt_updates": [
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}
            ],
        }
        # model="auto" should skip set_config_option; system_prefix="" skips executor rule injection
        ctx = RunContext(
            task_id="t-auto",
            prompt="Bare prompt",
            primary_dir=str(self.root),
            model="auto",
            system_prefix="",
        )
        res = self._run(self._make_entry(), ctx, scenario)
        self.assertFalse(res.is_error)
        rec = self._load_record()
        self.assertNotIn("session/set_config_option", rec["methods"])
        prompt_req = next(r for r in rec["requests"] if r["method"] == "session/prompt")
        self.assertEqual(prompt_req["params"]["prompt"][0]["text"], "Bare prompt")

        # Legacy modes/models fallback + custom system_prefix
        legacy_scenario = {
            "session_id": "sess-legacy",
            "models": {"currentModelId": "old-m", "availableModels": [{"modelId": "new-m"}]},
            "modes": {
                "currentModeId": "code",
                "availableModes": [{"id": "code", "name": "Code"}, {"id": "read-only", "name": "Read Only"}],
            },
            "prompt_updates": [
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "legacy ok"}}
            ],
        }
        ctx2 = RunContext(
            task_id="t-legacy",
            prompt="Check code",
            primary_dir=str(self.root),
            model="new-m",
            read_only=True,
            system_prefix="CUSTOM_PREFIX_MARKER",
        )
        res2 = self._run(self._make_entry(), ctx2, legacy_scenario)
        self.assertFalse(res2.is_error)
        rec2 = self._load_record()
        self.assertIn("session/set_model", rec2["methods"])
        self.assertIn("session/set_mode", rec2["methods"])
        prompt_req2 = next(r for r in rec2["requests"] if r["method"] == "session/prompt")
        sent2 = prompt_req2["params"]["prompt"][0]["text"]
        self.assertTrue(sent2.startswith("CUSTOM_PREFIX_MARKER"))
        self.assertNotIn("Dispatch 执行纪律", sent2)

    # 2. Read-only permission gate vs write mode
    def test_permission_gate_read_only_vs_write_mode(self) -> None:
        self.assertIn("edit", WRITE_TOOL_KINDS)
        self.assertIn("execute", WRITE_TOOL_KINDS)
        self.assertNotIn("read", WRITE_TOOL_KINDS)

        scenario = {
            "session_id": "sess-perm",
            "permission_requests": [
                {"toolCall": {"toolCallId": "tc-r", "title": "Read app.py", "kind": "read"}},
                {"toolCall": {"toolCallId": "tc-w", "title": "Edit app.py", "kind": "edit"}},
            ],
            "prompt_updates": [
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Done"}}
            ],
        }

        # Read-only mode: allow read, cancel edit + emit permission_denied
        ro_ctx = RunContext(
            task_id="t-ro",
            prompt="Audit only",
            primary_dir=str(self.root),
            read_only=True,
        )
        ro_res = self._run(self._make_entry(), ro_ctx, scenario)
        self.assertFalse(ro_res.is_error, msg=ro_res.error_message)
        ro_rec = self._load_record()
        perms = ro_rec["permission_responses"]
        self.assertEqual(len(perms), 2)
        self.assertEqual(
            perms[0]["response"]["result"]["outcome"],
            {"outcome": "selected", "optionId": "opt-allow-once"},
        )
        self.assertEqual(
            perms[1]["response"]["result"]["outcome"],
            {"outcome": "cancelled"},
        )

        # Check permission_denied audit event persisted & parsed by timeline/store
        ev_objs = [
            json.loads(line)
            for line in self.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        denied_events = [o for o in ev_objs if o.get("type") == "permission_denied"]
        self.assertEqual(len(denied_events), 1)
        self.assertEqual(denied_events[0]["kind"], "edit")
        self.assertEqual(denied_events[0]["title"], "Edit app.py")

        timeline = parse_task_timeline([self.events_path])
        denied_tl = [item for item in timeline if "权限拦截" in item["title"]]
        self.assertEqual(len(denied_tl), 1)
        self.assertEqual(denied_tl[0]["kind"], "error")
        self.assertIn("permission_denied: Edit app.py", _summarize_event_line(json.dumps(denied_events[0])))

        # Write mode: allow both read and edit
        rw_ctx = RunContext(
            task_id="t-rw",
            prompt="Implement change",
            primary_dir=str(self.root),
            read_only=False,
        )
        rw_res = self._run(self._make_entry(), rw_ctx, scenario)
        self.assertFalse(rw_res.is_error)
        rw_rec = self._load_record()
        self.assertEqual(
            rw_rec["permission_responses"][1]["response"]["result"]["outcome"],
            {"outcome": "selected", "optionId": "opt-allow-once"},
        )
        rw_events = [
            json.loads(line)
            for line in self.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual([o for o in rw_events if o.get("type") == "permission_denied"], [])

    # 3. session/resume preferred & does not re-inject rule prefix
    def test_resume_prefers_session_resume_without_reinjecting_prefix(self) -> None:
        scenario = {
            "agentCapabilities": {
                "loadSession": True,
                "sessionCapabilities": {"resume": {}},
            },
            "prompt_updates": [
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Continued"}}
            ],
        }
        ctx = RunContext(
            task_id="t-resume",
            prompt="Follow-up question",
            primary_dir=str(self.root),
            add_dirs=[str(self.root / "extra-dir")],
        )
        res = self._run(self._make_entry(), ctx, scenario, resume_session_id="sess-prev-42")

        self.assertFalse(res.is_error, msg=res.error_message)
        self.assertEqual(res.session_id, "sess-prev-42")
        self.assertEqual(res.response_text, "Continued")

        rec = self._load_record()
        self.assertIn("session/resume", rec["methods"])
        self.assertNotIn("session/load", rec["methods"])
        self.assertNotIn("session/new", rec["methods"])

        prompt_req = next(r for r in rec["requests"] if r["method"] == "session/prompt")
        self.assertEqual(prompt_req["params"]["prompt"][0]["text"], "Follow-up question")

    # 4. Review Focus #1: fallback to session/load mutes history replay completely
    def test_acp_resume_fallback_to_load_mutes_replay(self) -> None:
        scenario = {
            "agentCapabilities": {
                "loadSession": True,
                # No sessionCapabilities.resume -> must fall back to session/load
            },
            "replay_updates": [
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "OLD_HISTORY_THOUGHT"},
                },
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "old-tc-1",
                    "title": "OLD_HISTORY_TOOL",
                    "kind": "read",
                    "status": "completed",
                },
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "OLD_HISTORY_REPLY_PART1 "},
                },
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "OLD_HISTORY_REPLY_PART2"},
                },
            ],
            "prompt_updates": [
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "FRESH_TURN_REPLY"},
                }
            ],
        }
        ctx = RunContext(
            task_id="t-load",
            prompt="Second turn prompt",
            primary_dir=str(self.root),
        )
        res = self._run(self._make_entry(), ctx, scenario, resume_session_id="sess-old-99")

        self.assertFalse(res.is_error, msg=res.error_message)
        self.assertEqual(res.session_id, "sess-old-99")
        # Historical chunks MUST NOT leak into response_text
        self.assertEqual(res.response_text, "FRESH_TURN_REPLY")
        self.assertNotIn("OLD_HISTORY", res.response_text)

        rec = self._load_record()
        self.assertIn("session/load", rec["methods"])
        self.assertNotIn("session/resume", rec["methods"])

        # Historical updates MUST NOT leak into events.jsonl or timeline
        events_raw = self.events_path.read_text(encoding="utf-8")
        self.assertNotIn("OLD_HISTORY", events_raw)
        timeline = parse_task_timeline([self.events_path])
        self.assertEqual([i["kind"] for i in timeline], ["init", "reply", "result"])
        self.assertEqual(timeline[1]["detail"], "FRESH_TURN_REPLY")

        # Also verify replay updates do NOT prematurely satisfy got_activity for Watchdog
        stall_scenario = {
            "agentCapabilities": {"loadSession": True},
            "replay_updates": [
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "REPLAY_SHOULD_NOT_COUNT_AS_ACTIVITY"},
                }
            ],
            "hang_on_prompt": True,
            "hang_seconds": 30,
        }
        stall_ctx = RunContext(
            task_id="t-load-stall",
            prompt="Will hang after replay",
            primary_dir=str(self.root),
            first_activity_timeout=1,
            timeout_seconds=10,
        )
        stall_res = self._run(self._make_entry(), stall_ctx, stall_scenario, resume_session_id="sess-old-100")
        self.assertTrue(stall_res.stalled)
        self.assertTrue(stall_res.is_error)
        self.assertEqual(stall_res.response_text, "")

        # Neither resume nor load supported -> immediate error ProcessResult
        unsupported_scenario = {"agentCapabilities": {}}
        unsupported_ctx = RunContext(
            task_id="t-no-resume",
            prompt="Cannot resume",
            primary_dir=str(self.root),
        )
        unsup_res = self._run(
            self._make_entry(),
            unsupported_ctx,
            unsupported_scenario,
            resume_session_id="sess-unsupported",
        )
        self.assertTrue(unsup_res.is_error)
        self.assertIn("does not support", unsup_res.error_message or "")

    # 5. Watchdog first_activity_timeout=1 triggers stalled=True and cleans up process group
    def test_watchdog_first_activity_timeout_kills_process_group(self) -> None:
        sleeper_pid_file = self.root / "sleeper.pid"
        scenario = {
            "session_id": "sess-stall",
            "spawn_sleeper_pid_file": str(sleeper_pid_file),
            "hang_on_prompt": True,
            "hang_seconds": 60,
        }
        ctx = RunContext(
            task_id="t-stall",
            prompt="Hang forever",
            primary_dir=str(self.root),
            first_activity_timeout=1,
            timeout_seconds=15,
        )
        t0 = time.monotonic()
        res = self._run(self._make_entry(), ctx, scenario)
        elapsed = time.monotonic() - t0

        self.assertTrue(res.stalled)
        self.assertTrue(res.is_error)
        self.assertIn("Stalled", res.error_message or "")
        self.assertLess(elapsed, 6.0)

        # Grandchild sleeper process in the same process group must be terminated
        self.assertTrue(sleeper_pid_file.is_file())
        sleeper_pid = int(sleeper_pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and _pid_alive(sleeper_pid):
            time.sleep(0.05)
        self.assertFalse(_pid_alive(sleeper_pid), f"Child sleeper PID {sleeper_pid} leaked after killpg")

    # 6. strip_env removes configured vars and injects CASTRUN_SUBAGENT=1
    def test_strip_env_and_subagent_env_injection(self) -> None:
        entry = self._make_entry(
            strip_env=["CODEBUDDY_JOB_ID", "INTERNAL_STRIP_ME"],
        )
        scenario = {
            "session_id": "sess-env",
            "prompt_updates": [
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "env ok"}}
            ],
        }
        ctx = RunContext(
            task_id="t-env-42",
            prompt="Check env",
            primary_dir=str(self.root),
        )
        with patch.dict(
            os.environ,
            {
                "CODEBUDDY_JOB_ID": "secret-job-123",
                "INTERNAL_STRIP_ME": "drop-me",
                "KEEP_THIS_VAR": "preserved-value",
            },
        ):
            res = self._run(entry, ctx, scenario)

        self.assertFalse(res.is_error, msg=res.error_message)
        child_env = self._load_record()["env"]
        self.assertNotIn("CODEBUDDY_JOB_ID", child_env)
        self.assertNotIn("INTERNAL_STRIP_ME", child_env)
        self.assertEqual(child_env.get("KEEP_THIS_VAR"), "preserved-value")
        self.assertEqual(child_env.get("CASTRUN_SUBAGENT"), "1")
        self.assertEqual(child_env.get("CASTRUN_WORKER"), "1")
        self.assertEqual(child_env.get("CASTRUN_WORKER_TASK_ID"), "t-env-42")

    # 7. JSON-RPC -32000 auth error includes entry.login hint
    def test_auth_error_32000_appends_login_hint(self) -> None:
        entry = self._make_entry(agent_id="qwen", login="qwen /auth")
        scenario = {
            "session_error": {
                "code": -32000,
                "message": "Authentication required",
            }
        }
        ctx = RunContext(
            task_id="t-auth",
            prompt="Hello",
            primary_dir=str(self.root),
        )
        res = self._run(entry, ctx, scenario)

        self.assertTrue(res.is_error)
        self.assertNotEqual(res.exit_code, 0)
        self.assertIn("-32000", res.error_message or "")
        self.assertIn("qwen /auth", res.error_message or "")

    # 8. Context window negotiation maps shorthand ('600k', '1m') to numeric ACP values
    def test_context_window_negotiation_shorthand_mapping(self) -> None:
        scenario = {
            "session_id": "sess-cw",
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "currentValue": "glm-5.4",
                    "options": [{"value": "glm-5.4", "name": "GLM-5.4"}],
                },
                {
                    "id": "context_window",
                    "category": "context_window",
                    "currentValue": "300000",
                    "options": [
                        {"value": "300000", "name": "300K"},
                        {"value": "600000", "name": "600K"},
                        {"value": "1000000", "name": "1M"},
                    ],
                },
            ],
            "prompt_updates": [
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "ok"},
                }
            ],
        }
        ctx = RunContext(
            task_id="t-cw",
            prompt="Check window",
            primary_dir=str(self.root),
            model="glm-5.4",
            context_window="600k",
        )
        res = self._run(self._make_entry(), ctx, scenario)
        self.assertFalse(res.is_error, msg=res.error_message)
        rec = self._load_record()
        set_cfg_reqs = [r["params"] for r in rec["requests"] if r["method"] == "session/set_config_option"]
        self.assertIn(
            {"sessionId": "sess-cw", "configId": "context_window", "value": "600000"},
            set_cfg_reqs,
        )

        # Also verify '1m' -> '1000000' and unsupported values are skipped safely
        ctx_1m = RunContext(
            task_id="t-cw-1m",
            prompt="Check 1m",
            primary_dir=str(self.root),
            model="glm-5.4",
            context_window="1m",
        )
        res_1m = self._run(self._make_entry(), ctx_1m, scenario)
        self.assertFalse(res_1m.is_error, msg=res_1m.error_message)
        rec_1m = self._load_record()
        set_cfg_1m = [r["params"] for r in rec_1m["requests"] if r["method"] == "session/set_config_option"]
        self.assertIn(
            {"sessionId": "sess-cw", "configId": "context_window", "value": "1000000"},
            set_cfg_1m,
        )

        ctx_unknown = RunContext(
            task_id="t-cw-unknown",
            prompt="Check unsupported",
            primary_dir=str(self.root),
            model="glm-5.4",
            context_window="2m",
        )
        res_unknown = self._run(self._make_entry(), ctx_unknown, scenario)
        self.assertFalse(res_unknown.is_error, msg=res_unknown.error_message)
        rec_unknown = self._load_record()
        set_cfg_unknown = [
            r["params"] for r in rec_unknown["requests"] if r["method"] == "session/set_config_option"
        ]
        self.assertFalse(any(p.get("configId") == "context_window" for p in set_cfg_unknown))

    # 9. Graceful shutdown sends session/close when supported
    def test_session_close_graceful_shutdown_when_supported(self) -> None:
        scenario = {
            "session_id": "sess-close-ok",
            "support_session_close": True,
            "exit_on_close": True,
            "prompt_updates": [
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Closed cleanly"}}
            ],
        }
        ctx = RunContext(
            task_id="t-close-ok",
            prompt="Say bye",
            primary_dir=str(self.root),
        )
        t0 = time.monotonic()
        res = self._run(self._make_entry(), ctx, scenario)
        elapsed = time.monotonic() - t0

        self.assertFalse(res.is_error, msg=res.error_message)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.response_text, "Closed cleanly")
        self.assertLess(elapsed, 2.0)

        rec = self._load_record()
        close_reqs = [r for r in rec["requests"] if r["method"] == "session/close"]
        self.assertEqual(len(close_reqs), 1)
        self.assertEqual(close_reqs[0]["params"], {"sessionId": "sess-close-ok"})
        self.assertEqual(rec["methods"][-1], "session/close")
        self.assertFalse(_pid_alive(int(rec["server_pid"])))

    # 10. Legacy ACP server returning -32601 on session/close degrades silently
    def test_session_close_method_not_found_degrades_gracefully(self) -> None:
        scenario = {
            "session_id": "sess-legacy-32601",
            # support_session_close omitted -> mock server replies -32601 Method not found
            "prompt_updates": [
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Legacy ok"}}
            ],
        }
        ctx = RunContext(
            task_id="t-close-32601",
            prompt="Legacy close",
            primary_dir=str(self.root),
        )
        t0 = time.monotonic()
        res = self._run(self._make_entry(), ctx, scenario)
        elapsed = time.monotonic() - t0

        self.assertFalse(res.is_error, msg=res.error_message)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.response_text, "Legacy ok")
        self.assertLess(elapsed, 2.0)

        rec = self._load_record()
        close_reqs = [r for r in rec["requests"] if r["method"] == "session/close"]
        self.assertEqual(len(close_reqs), 1)
        self.assertEqual(close_reqs[0]["params"], {"sessionId": "sess-legacy-32601"})
        self.assertFalse(_pid_alive(int(rec["server_pid"])))

        ev_types = [
            json.loads(line).get("type")
            for line in self.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertNotIn("error", ev_types)

    # 11. Hanging session/close times out (~1.5s) and reliably force-kills process group
    def test_session_close_timeout_force_kills_process_group(self) -> None:
        sleeper_pid_file = self.root / "close_sleeper.pid"
        scenario = {
            "session_id": "sess-close-hang",
            "hang_on_close": True,
            "ignore_sigterm_on_close": True,
            "spawn_close_sleeper_pid_file": str(sleeper_pid_file),
            "hang_close_seconds": 60,
            "prompt_updates": [
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "Completed before hang"},
                }
            ],
        }
        ctx = RunContext(
            task_id="t-close-hang",
            prompt="Complete then hang on close",
            primary_dir=str(self.root),
            timeout_seconds=30,
        )
        t0 = time.monotonic()
        res = self._run(self._make_entry(), ctx, scenario)
        elapsed = time.monotonic() - t0

        self.assertFalse(res.is_error, msg=res.error_message)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.response_text, "Completed before hang")
        # 1.5s session/close timeout + 3.0s SIGTERM grace -> SIGKILL (~4.5s), well under 30s
        self.assertGreaterEqual(elapsed, 1.4)
        self.assertLess(elapsed, 8.0)

        rec = self._load_record()
        close_reqs = [r for r in rec["requests"] if r["method"] == "session/close"]
        self.assertEqual(len(close_reqs), 1)
        self.assertEqual(close_reqs[0]["params"], {"sessionId": "sess-close-hang"})

        self.assertTrue(sleeper_pid_file.is_file())
        sleeper_pid = int(sleeper_pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (_pid_alive(sleeper_pid) or _pid_alive(int(rec["server_pid"]))):
            time.sleep(0.05)
        self.assertFalse(_pid_alive(int(rec["server_pid"])))
        self.assertFalse(_pid_alive(sleeper_pid))


if __name__ == "__main__":
    unittest.main()
