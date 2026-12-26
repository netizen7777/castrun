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

            append_spec = SCENARIO.get("append_jsonl_file")
            if isinstance(append_spec, dict) and append_spec.get("path"):
                target = append_spec["path"]
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "a", encoding="utf-8") as fh:
                    for item in append_spec.get("lines") or []:
                        fh.write(json.dumps(item, ensure_ascii=False) + "\\n")

            write_spec = SCENARIO.get("write_json_file")
            if isinstance(write_spec, dict) and write_spec.get("path"):
                target = write_spec["path"]
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "w", encoding="utf-8") as fh:
                    json.dump(write_spec.get("data", {}), fh, ensure_ascii=False)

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


def _run_mock_acp_with_tmp(
    tmp_path: Path,
    *,
    worker_id: str,
    cwd: Path,
    scenario: dict,
    resume_session_id: str | None = None,
    run_tag: str = "run",
):
    server_script = tmp_path / "mock_acp_server.py"
    if not server_script.is_file():
        server_script.write_text(MOCK_ACP_SERVER_SCRIPT, encoding="utf-8")
    record_path = tmp_path / f"record_{run_tag}.json"
    events_path = tmp_path / f"events_{run_tag}.jsonl"
    stderr_path = tmp_path / f"stderr_{run_tag}.log"
    entry = AgentEntry(
        id=worker_id,
        name=f"Mock {worker_id}",
        transport="acp",
        command=[sys.executable, "-u", str(server_script)],
        binary=sys.executable,
    )
    ctx = RunContext(
        task_id=f"t-{run_tag}",
        prompt="Run task",
        primary_dir=str(cwd),
        extra_env={
            "MOCK_ACP_SCENARIO": json.dumps(scenario, ensure_ascii=False),
            "MOCK_ACP_RECORD_PATH": str(record_path),
        },
    )
    return asyncio.run(
        execute_process(
            AcpRunner(entry),
            ctx,
            events_path,
            stderr_path,
            resume_session_id=resume_session_id,
        )
    )


def test_codebuddy_local_usage_initial_collection_and_fallback_scan(tmp_path: Path) -> None:
    from castrun.runners.acp_session_usage import collect_local_session_usage

    cb_home = tmp_path / "codebuddy_home"
    work_dir = tmp_path / "workspace" / "sample-app"
    work_dir.mkdir(parents=True)
    session_id = "cb-sess-init-001"

    encoded_dir = str(work_dir.resolve()).replace("\\", "/").lstrip("/").replace("/", "-")
    session_file = cb_home / "projects" / encoded_dir / f"{session_id}.jsonl"

    scenario = {
        "session_id": session_id,
        "append_jsonl_file": {
            "path": str(session_file),
            "lines": [
                {"type": "message", "role": "user", "cwd": str(work_dir)},
                {
                    "type": "function_call",
                    "name": "read_file",
                    "providerData": {
                        "conversationRequestId": "conv-1",
                        "messageId": "msg-step-1",
                        "stepSeq": 1,
                        "usage": {
                            "outputTokensDetails": [{"reasoning_tokens": 45}],
                        },
                    },
                    "message": {
                        "usage": {
                            "input_tokens": 1200,
                            "output_tokens": 180,
                            "cache_read_input_tokens": 600,
                            "cache_creation_input_tokens": 100,
                            "total_tokens": 1380,
                        }
                    },
                },
                {
                    "type": "message",
                    "role": "assistant",
                    "providerData": {
                        "conversationRequestId": "conv-1",
                        "messageId": "msg-step-2",
                        "stepSeq": 2,
                    },
                    "usage": {
                        "input_tokens": 1500,
                        "output_tokens": 220,
                        "cache_read_input_tokens": 900,
                        "reasoning_tokens": 55,
                        "total_tokens": 1720,
                    },
                },
            ],
        },
        "prompt_updates": [
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done"}}
        ],
    }

    with patch.dict(os.environ, {"CASTRUN_CODEBUDDY_HOME": str(cb_home)}):
        res = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="codebuddy",
            cwd=work_dir,
            scenario=scenario,
            run_tag="cb-init",
        )

    assert not res.is_error, res.error_message
    assert res.usage.get("acp_unavailable") is None
    assert res.usage["usage_source"] == "codebuddy_session_jsonl"
    assert res.usage["llm_calls"] == 2
    assert res.usage["input_tokens"] == 2700
    assert res.usage["output_tokens"] == 400
    assert res.usage["cache_read_input_tokens"] == 1500
    assert res.usage["cache_creation_input_tokens"] == 100
    assert res.usage["reasoning_tokens"] == 100
    assert res.usage["total_tokens"] == 3100
    assert res.usage["num_turns"] == 1

    # Fallback scan when cwd does not match the project directory name
    fallback_sid = "cb-sess-fallback-002"
    fallback_file = cb_home / "projects" / "other-project-dir" / f"{fallback_sid}.jsonl"
    fallback_file.parent.mkdir(parents=True, exist_ok=True)
    fallback_file.write_text(
        json.dumps({"type": "assistant", "usage": {"input_tokens": 300, "output_tokens": 40, "total_tokens": 340}})
        + "\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, {"CASTRUN_CODEBUDDY_HOME": str(cb_home)}):
        fb_usage = collect_local_session_usage("codebuddy", fallback_sid, tmp_path / "unmatched-cwd", None)
    assert fb_usage["input_tokens"] == 300
    assert fb_usage["output_tokens"] == 40
    assert fb_usage["total_tokens"] == 340
    assert fb_usage["usage_source"] == "codebuddy_session_jsonl"
    assert fb_usage["llm_calls"] == 1


def test_codebuddy_local_usage_multi_function_call_no_double_count(tmp_path: Path) -> None:
    from castrun.runners.acp_session_usage import collect_local_session_usage

    cb_home = tmp_path / "codebuddy_home"
    work_dir = tmp_path / "workspace" / "sample-app"
    work_dir.mkdir(parents=True)
    session_id = "cb-sess-multifc-001"
    encoded_dir = str(work_dir.resolve()).replace("\\", "/").lstrip("/").replace("/", "-")
    session_file = cb_home / "projects" / encoded_dir / f"{session_id}.jsonl"
    session_file.parent.mkdir(parents=True, exist_ok=True)

    lines = [
        # Step 1: two parallel function_calls sharing providerData.messageId and BOTH carrying usage
        {
            "type": "function_call",
            "id": "fc-1a",
            "name": "read_file",
            "providerData": {"conversationRequestId": "req-1", "messageId": "m-step-1", "stepSeq": 1},
            "message": {"usage": {"input_tokens": 1000, "output_tokens": 120, "total_tokens": 1120}},
        },
        {
            "type": "function_call",
            "id": "fc-1b",
            "name": "grep_search",
            "providerData": {"conversationRequestId": "req-1", "messageId": "m-step-1", "stepSeq": 1},
            "message": {"usage": {"input_tokens": 1000, "output_tokens": 120, "total_tokens": 1120}},
        },
        # Step 2: two parallel function_calls where only the second has usage
        {
            "type": "function_call",
            "id": "fc-2a",
            "name": "read_file",
            "providerData": {"conversationRequestId": "req-1", "messageId": "m-step-2", "stepSeq": 2},
        },
        {
            "type": "function_call",
            "id": "fc-2b",
            "name": "edit_file",
            "providerData": {"conversationRequestId": "req-1", "messageId": "m-step-2", "stepSeq": 2},
            "message": {"usage": {"input_tokens": 2000, "output_tokens": 250, "total_tokens": 2250}},
        },
        # Step 3: two parallel function_calls sharing message.id (Anthropic style)
        {
            "type": "function_call",
            "id": "fc-3a",
            "name": "run_test",
            "message": {"id": "msg_anthropic_3", "usage": {"input_tokens": 500, "output_tokens": 50, "total_tokens": 550}},
        },
        {
            "type": "function_call",
            "id": "fc-3b",
            "name": "check_diff",
            "message": {"id": "msg_anthropic_3", "usage": {"input_tokens": 500, "output_tokens": 50, "total_tokens": 550}},
        },
        # Step 4: two parallel function_calls without messageId but identical timestamp & usage
        {
            "type": "function_call",
            "id": "fc-4a",
            "name": "tool_a",
            "timestamp": "2026-01-01T00:00:05.000Z",
            "usage": {"input_tokens": 400, "output_tokens": 30, "total_tokens": 430},
        },
        {
            "type": "function_call",
            "id": "fc-4b",
            "name": "tool_b",
            "timestamp": "2026-01-01T00:00:05.000Z",
            "usage": {"input_tokens": 400, "output_tokens": 30, "total_tokens": 430},
        },
    ]
    session_file.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in lines) + "\n",
        encoding="utf-8",
    )

    with patch.dict(os.environ, {"CASTRUN_CODEBUDDY_HOME": str(cb_home)}):
        usage = collect_local_session_usage("codebuddy", session_id, work_dir, None)

    assert usage["usage_source"] == "codebuddy_session_jsonl"
    assert usage["llm_calls"] == 4
    assert usage["input_tokens"] == 3900
    assert usage["output_tokens"] == 450
    assert usage["total_tokens"] == 4350


def test_codebuddy_resume_incremental_usage_no_double_count(tmp_path: Path) -> None:
    cb_home = tmp_path / "codebuddy_home"
    work_dir = tmp_path / "workspace" / "sample-app"
    work_dir.mkdir(parents=True)
    session_id = "cb-sess-resume-001"
    encoded_dir = str(work_dir.resolve()).replace("\\", "/").lstrip("/").replace("/", "-")
    session_file = cb_home / "projects" / encoded_dir / f"{session_id}.jsonl"

    turn1_scenario = {
        "session_id": session_id,
        "agentCapabilities": {"sessionCapabilities": {"resume": {}}},
        "append_jsonl_file": {
            "path": str(session_file),
            "lines": [
                {
                    "type": "function_call",
                    "providerData": {"messageId": "turn1-step1"},
                    "message": {"usage": {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}},
                },
                {
                    "type": "message",
                    "providerData": {"messageId": "turn1-step2"},
                    "message": {"usage": {"input_tokens": 1200, "output_tokens": 150, "total_tokens": 1350}},
                },
            ],
        },
        "prompt_updates": [
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "turn1 ok"}}
        ],
    }

    turn2_scenario = {
        "agentCapabilities": {"sessionCapabilities": {"resume": {}}},
        "append_jsonl_file": {
            "path": str(session_file),
            "lines": [
                {
                    "type": "message",
                    "providerData": {"messageId": "turn2-step1"},
                    "message": {"usage": {"input_tokens": 2500, "output_tokens": 300, "total_tokens": 2800}},
                },
            ],
        },
        "prompt_updates": [
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "turn2 ok"}}
        ],
    }

    with patch.dict(os.environ, {"CASTRUN_CODEBUDDY_HOME": str(cb_home)}):
        res1 = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="codebuddy",
            cwd=work_dir,
            scenario=turn1_scenario,
            run_tag="cb-turn1",
        )
        res2 = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="codebuddy",
            cwd=work_dir,
            scenario=turn2_scenario,
            resume_session_id=session_id,
            run_tag="cb-turn2",
        )

    assert not res1.is_error, res1.error_message
    assert res1.usage["input_tokens"] == 2200
    assert res1.usage["output_tokens"] == 250
    assert res1.usage["total_tokens"] == 2450
    assert res1.usage["llm_calls"] == 2

    # Turn 2 must count ONLY lines appended after the pre-prompt cursor
    assert not res2.is_error, res2.error_message
    assert res2.usage["input_tokens"] == 2500
    assert res2.usage["output_tokens"] == 300
    assert res2.usage["total_tokens"] == 2800
    assert res2.usage["llm_calls"] == 1
    assert res2.usage["usage_source"] == "codebuddy_session_jsonl"


def test_gemini_cli_local_usage_json_jsonl_and_incremental(tmp_path: Path) -> None:
    from castrun.runners.acp_session_usage import collect_local_session_usage, snapshot_session_cursor

    gm_home = tmp_path / "gemini_home"
    work_dir = tmp_path / "workspace" / "sample-app"
    work_dir.mkdir(parents=True)

    # 1. JSON format via end-to-end AcpRunner (tokens + usageMetadata)
    sid_json = "gm-sess-json-12345678"
    chat_json = gm_home / "tmp" / "proj-alpha" / "chats" / f"session-2026-01-01-{sid_json}.json"
    json_payload = {
        "sessionId": sid_json,
        "messages": [
            {"id": "u1", "type": "user", "content": "Inspect"},
            {
                "id": "g1",
                "type": "gemini",
                "content": "Checking...",
                "tokens": {
                    "input": 1000,
                    "output": 150,
                    "cached": 400,
                    "thoughts": 80,
                    "total": 1230,
                },
            },
            {
                "id": "g2",
                "type": "gemini",
                "content": "Done.",
                "usageMetadata": {
                    "promptTokenCount": 1400,
                    "candidatesTokenCount": 250,
                    "cachedContentTokenCount": 600,
                    "thoughtsTokenCount": 120,
                    "totalTokenCount": 1770,
                },
            },
        ],
    }
    scenario = {
        "session_id": sid_json,
        "write_json_file": {"path": str(chat_json), "data": json_payload},
        "prompt_updates": [
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "gemini ok"}}
        ],
    }

    with patch.dict(os.environ, {"CASTRUN_GEMINI_HOME": str(gm_home)}):
        res = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="gemini-cli",
            cwd=work_dir,
            scenario=scenario,
            run_tag="gm-json",
        )

    assert not res.is_error, res.error_message
    assert res.usage.get("acp_unavailable") is None
    assert res.usage["usage_source"] == "gemini_session_log"
    assert res.usage["llm_calls"] == 2
    assert res.usage["input_tokens"] == 2400
    assert res.usage["output_tokens"] == 400
    assert res.usage["cache_read_input_tokens"] == 1000
    assert res.usage["thinking_tokens"] == 200
    assert res.usage["total_tokens"] == 3000

    # Incremental resume on the same JSON chat file
    with patch.dict(os.environ, {"CASTRUN_GEMINI_HOME": str(gm_home)}):
        cursor = snapshot_session_cursor("gemini-cli", sid_json, work_dir)
        json_payload["messages"].append({"id": "u2", "type": "user", "content": "Follow up"})
        json_payload["messages"].append(
            {
                "id": "g3",
                "type": "gemini",
                "tokens": {"input": 500, "output": 90, "cached": 200, "thoughts": 30, "total": 620},
            }
        )
        chat_json.write_text(json.dumps(json_payload, ensure_ascii=False), encoding="utf-8")
        inc_usage = collect_local_session_usage("gemini-cli", sid_json, work_dir, cursor)

    assert inc_usage["usage_source"] == "gemini_session_log"
    assert inc_usage["llm_calls"] == 1
    assert inc_usage["input_tokens"] == 500
    assert inc_usage["output_tokens"] == 90
    assert inc_usage["cache_read_input_tokens"] == 200
    assert inc_usage["thinking_tokens"] == 30
    assert inc_usage["total_tokens"] == 620

    # 2. JSONL format with cursor increment
    sid_jsonl = "gm-sess-jsonl-87654321"
    chat_jsonl = gm_home / "tmp" / "proj-beta" / "chats" / f"chat-{sid_jsonl}.jsonl"
    chat_jsonl.parent.mkdir(parents=True, exist_ok=True)
    chat_jsonl.write_text(
        json.dumps({"id": "old-1", "usageMetadata": {"promptTokenCount": 9999, "candidatesTokenCount": 999}}) + "\n",
        encoding="utf-8",
    )

    with patch.dict(os.environ, {"CASTRUN_GEMINI_HOME": str(gm_home)}):
        jsonl_cursor = snapshot_session_cursor("gemini-cli", sid_jsonl, work_dir)
        with chat_jsonl.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "id": "new-1",
                        "usageMetadata": {
                            "promptTokenCount": 700,
                            "candidatesTokenCount": 110,
                            "cachedContentTokenCount": 100,
                            "thoughtsTokenCount": 40,
                            "totalTokenCount": 850,
                        },
                    }
                )
                + "\n"
            )
        jsonl_usage = collect_local_session_usage("gemini-cli", sid_jsonl, work_dir, jsonl_cursor)

    assert jsonl_usage["usage_source"] == "gemini_session_log"
    assert jsonl_usage["llm_calls"] == 1
    assert jsonl_usage["input_tokens"] == 700
    assert jsonl_usage["output_tokens"] == 110
    assert jsonl_usage["cache_read_input_tokens"] == 100
    assert jsonl_usage["thinking_tokens"] == 40
    assert jsonl_usage["total_tokens"] == 850


def test_acp_local_usage_missing_or_corrupt_degrades_and_protocol_wins(tmp_path: Path) -> None:
    cb_home = tmp_path / "empty_codebuddy_home"
    gm_home = tmp_path / "corrupt_gemini_home"
    work_dir = tmp_path / "workspace" / "sample-app"
    work_dir.mkdir(parents=True)

    # 1. Missing session log -> degrades cleanly to acp_unavailable: True
    missing_scenario = {
        "session_id": "cb-sess-missing",
        "prompt_updates": [
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "no log"}}
        ],
    }
    with patch.dict(os.environ, {"CASTRUN_CODEBUDDY_HOME": str(cb_home)}):
        res_missing = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="codebuddy",
            cwd=work_dir,
            scenario=missing_scenario,
            run_tag="cb-missing",
        )
    assert not res_missing.is_error, res_missing.error_message
    assert res_missing.usage.get("acp_unavailable") is True
    assert res_missing.usage.get("num_turns") == 1

    # 2. Corrupt local log + unexpected collector error -> silently degrades to acp_unavailable: True
    corrupt_sid = "gm-sess-corrupt"
    corrupt_file = gm_home / "tmp" / "proj-x" / "chats" / f"session-{corrupt_sid}.json"
    corrupt_file.parent.mkdir(parents=True, exist_ok=True)
    corrupt_file.write_text("{not valid json", encoding="utf-8")

    corrupt_scenario = {
        "session_id": corrupt_sid,
        "prompt_updates": [
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "still ok"}}
        ],
    }
    with patch.dict(os.environ, {"CASTRUN_GEMINI_HOME": str(gm_home)}):
        res_corrupt = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="gemini-cli",
            cwd=work_dir,
            scenario=corrupt_scenario,
            run_tag="gm-corrupt",
        )
    assert not res_corrupt.is_error, res_corrupt.error_message
    assert res_corrupt.usage.get("acp_unavailable") is True

    with patch("castrun.runners.acp.collect_local_session_usage", side_effect=RuntimeError("boom")):
        res_exc = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="codebuddy",
            cwd=work_dir,
            scenario=missing_scenario,
            run_tag="cb-exc",
        )
    assert not res_exc.is_error, res_exc.error_message
    assert res_exc.usage.get("acp_unavailable") is True

    # 3. ACP protocol usage takes precedence; local fallback is skipped
    proto_sid = "cb-sess-proto"
    encoded_dir = str(work_dir.resolve()).replace("\\", "/").lstrip("/").replace("/", "-")
    proto_local = cb_home / "projects" / encoded_dir / f"{proto_sid}.jsonl"
    proto_scenario = {
        "session_id": proto_sid,
        "prompt_usage": {"inputTokens": 777, "outputTokens": 88, "totalTokens": 865},
        "append_jsonl_file": {
            "path": str(proto_local),
            "lines": [
                {"type": "assistant", "usage": {"input_tokens": 9999, "output_tokens": 999, "total_tokens": 10998}}
            ],
        },
        "prompt_updates": [
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "proto wins"}}
        ],
    }
    with patch.dict(os.environ, {"CASTRUN_CODEBUDDY_HOME": str(cb_home)}):
        res_proto = _run_mock_acp_with_tmp(
            tmp_path,
            worker_id="codebuddy",
            cwd=work_dir,
            scenario=proto_scenario,
            run_tag="cb-proto",
        )
    assert not res_proto.is_error, res_proto.error_message
    assert res_proto.usage.get("acp_unavailable") is None
    assert res_proto.usage["input_tokens"] == 777
    assert res_proto.usage["output_tokens"] == 88
    assert res_proto.usage["total_tokens"] == 865
    assert "usage_source" not in res_proto.usage


if __name__ == "__main__":
    unittest.main()
