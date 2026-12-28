"""Tests for origin normalization/detection, layered origin config, track ignore, and allowed_workers."""

from __future__ import annotations

import ast
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import castrun.notify as notify_mod
import castrun.origin as origin_mod
from castrun.config import (
    BUILTIN_ROLE_DEFAULT_LABELS,
    DEFAULT_CONFIG,
    DEFAULT_ORIGIN_CONFIGS,
    EFFORT_ORDER,
    clamp_effort_for_model,
    get_origin_config_path,
    get_plans_dir,
    get_runs_dir,
    init_origin_config,
    load_config,
    resolve_role_label,
)
from castrun.models import PlanSpec, QuotaBucket, QuotaGroup, QuotaSnapshot, RunManifest, TaskSpec
from castrun.origin import (
    CODEBUDDY_ORIGIN_ENV_VARS,
    KNOWN_ORIGINS,
    is_antigravity_ide,
    normalize_origin,
    resolve_origin,
)
from castrun.quota import choose_route, pick_fallback_route
from castrun.store import RunStore
from castrun.workspace import resolve_target, resolve_track


def _groups(gemini: float, claude: float) -> list[QuotaGroup]:
    return [
        QuotaGroup(name="Gemini Models", buckets=[QuotaBucket(id="g-w", window="weekly", remaining_fraction=gemini)]),
        QuotaGroup(
            name="Claude and GPT models",
            buckets=[QuotaBucket(id="c-w", window="weekly", remaining_fraction=claude)],
        ),
    ]


class TestOrigin(unittest.TestCase):
    def test_zero_internal_dependencies(self) -> None:
        src_path = Path(origin_mod.__file__).resolve()
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("castrun"), f"unexpected import: {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, f"unexpected relative import in origin.py: level={node.level}")
                mod = node.module or ""
                self.assertFalse(mod.startswith("castrun"), f"unexpected from-import: {mod}")

    def test_known_origins_and_codebuddy_vars(self) -> None:
        self.assertEqual(
            KNOWN_ORIGINS,
            ("antigravity", "cursor", "codebuddy", "claude", "codex", "gemini-cli", "unknown"),
        )
        self.assertEqual(
            CODEBUDDY_ORIGIN_ENV_VARS,
            (
                "CODEBUDDY_SESSION_ID",
                "CODEBUDDY_RUNTIME_INSTANCE_ID",
                "CODEBUDDY_SERVICE_PROXY_URL",
                "CODEBUDDY_SESSION_KIND",
                "CODEBUDDY_JOB_ID",
                "CODEBUDDY_HOST_CAPABILITIES",
                "CODEBUDDY_ENTRYPOINT",
            ),
        )

    def test_normalize_origin_valid_empty_and_traversal(self) -> None:
        self.assertEqual(normalize_origin(None), "unknown")
        self.assertEqual(normalize_origin(""), "unknown")
        self.assertEqual(normalize_origin("   ", strict=True), "unknown")
        self.assertEqual(normalize_origin("  Cursor "), "cursor")
        self.assertEqual(normalize_origin("CodeBuddy-1_test", strict=True), "codebuddy-1_test")
        self.assertEqual(normalize_origin("a" * 32, strict=True), "a" * 32)

        for bad in ("../etc", "a/b", "a\\b", "..", "-lead", "_lead", "a b", "a" * 33, "bad.name"):
            self.assertEqual(normalize_origin(bad, strict=False), "unknown", msg=f"bad={bad!r}")
            with self.assertRaises(ValueError, msg=f"bad={bad!r}"):
                normalize_origin(bad, strict=True)

    def test_resolve_origin_priority(self) -> None:
        full_env = {
            "CASTRUN_ORIGIN": "custom-env",
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9000",
            "ANTIGRAVITY_CSRF_TOKEN": "token",
            "CURSOR_AGENT": "1",
            "CODEBUDDY_SESSION_ID": "cb-1",
        }
        # 1. explicit wins
        self.assertEqual(resolve_origin("CodeBuddy", full_env), "codebuddy")
        with self.assertRaises(ValueError):
            resolve_origin("../evil", full_env)

        # 2. CASTRUN_ORIGIN wins over client env vars
        self.assertEqual(resolve_origin(None, full_env), "custom-env")
        self.assertEqual(resolve_origin("  ", full_env), "custom-env")
        with self.assertRaises(ValueError):
            resolve_origin(None, {"CASTRUN_ORIGIN": "bad/origin"})

        # 3. Antigravity requires both vars
        self.assertEqual(
            resolve_origin(
                None,
                {
                    "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok",
                    "CURSOR_AGENT": "1",
                    "CODEBUDDY_SESSION_ID": "cb",
                },
            ),
            "antigravity",
        )
        # Missing CSRF token falls through to Cursor
        self.assertEqual(
            resolve_origin(
                None,
                {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "CURSOR_AGENT": "1"},
            ),
            "cursor",
        )

        # 4. Cursor beats CodeBuddy
        self.assertEqual(
            resolve_origin(None, {"CURSOR_CONVERSATION_ID": "cid", "CODEBUDDY_JOB_ID": "job1"}),
            "cursor",
        )

        # 5. Any CODEBUDDY_ORIGIN_ENV_VARS matches codebuddy
        for var in CODEBUDDY_ORIGIN_ENV_VARS:
            self.assertEqual(resolve_origin(None, {var: "val"}), "codebuddy", msg=f"var={var}")
            self.assertEqual(resolve_origin(None, {var: "   "}), "unknown", msg=f"blank var={var}")

        # 6. Fallback
        self.assertEqual(resolve_origin(None, {}), "unknown")

    def test_is_antigravity_ide_detection_and_origin_resolution(self) -> None:
        self.assertTrue(is_antigravity_ide({"ANTIGRAVITY_VSCODE_HOST": "1"}))
        self.assertTrue(is_antigravity_ide({"__CFBundleIdentifier": "com.google.antigravity-ide"}))
        self.assertTrue(is_antigravity_ide({"TERM_PROGRAM": "antigravity-ide"}))
        self.assertTrue(
            is_antigravity_ide({"VSCODE_IPC_HOOK": "/Users/demo/Library/Application Support/Antigravity IDE/1.0-main.sock"})
        )
        self.assertEqual(resolve_origin(None, {"__CFBundleIdentifier": "com.google.antigravity-ide"}), "antigravity")
        self.assertEqual(resolve_origin(None, {"ANTIGRAVITY_VSCODE_HOST": "1"}), "antigravity")

        # Antigravity Desktop and other IDEs must not be detected as Antigravity IDE
        self.assertFalse(is_antigravity_ide({"__CFBundleIdentifier": "com.google.antigravity"}))
        self.assertFalse(is_antigravity_ide({"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "ANTIGRAVITY_CSRF_TOKEN": "tok"}))
        self.assertFalse(is_antigravity_ide({"CURSOR_AGENT": "1"}))
        self.assertFalse(is_antigravity_ide({}))

    def test_cli_auto_opens_antigravity_ide_editor_monitor(self) -> None:
        from castrun import cli as cli_mod

        with patch("castrun.cli.subprocess.Popen") as popen_mock:
            res = cli_mod._maybe_open_antigravity_ide_monitor(
                "run-123",
                origin="antigravity",
                env={"ANTIGRAVITY_VSCODE_HOST": "1"},
                platform_name="darwin",
            )
        self.assertIsNotNone(res)
        assert res is not None
        self.assertTrue(res["opened"])
        self.assertEqual(res["target"], "antigravity_ide_editor")
        self.assertEqual(res["uri"], "antigravity-ide://netizen7777.castrun-ide/open?origin=antigravity&run=run-123")
        popen_mock.assert_called_once()
        self.assertEqual(
            popen_mock.call_args.args[0],
            ["open", "antigravity-ide://netizen7777.castrun-ide/open?origin=antigravity&run=run-123"],
        )

        # Antigravity Desktop or disabled env must not auto-open IDE URI
        with patch("castrun.cli.subprocess.Popen") as popen_skip:
            self.assertIsNone(
                cli_mod._maybe_open_antigravity_ide_monitor(
                    "run-123",
                    origin="antigravity",
                    env={"__CFBundleIdentifier": "com.google.antigravity"},
                    platform_name="darwin",
                )
            )
            self.assertIsNone(
                cli_mod._maybe_open_antigravity_ide_monitor(
                    "run-123",
                    origin="antigravity",
                    env={"ANTIGRAVITY_VSCODE_HOST": "1", "CASTRUN_DISABLE_AUTO_OPEN_MONITOR": "1"},
                    platform_name="darwin",
                )
            )
            self.assertIsNone(
                cli_mod._maybe_open_antigravity_ide_monitor(
                    "run-123",
                    origin="cursor",
                    env={"ANTIGRAVITY_VSCODE_HOST": "1"},
                    platform_name="darwin",
                )
            )
        popen_skip.assert_not_called()

    def test_mcp_open_monitor_description_discourages_side_pane_in_antigravity_ide(self) -> None:
        import os
        from castrun import mcp_server as mcp_mod

        if not mcp_mod._MCP_AVAILABLE:
            self.skipTest("mcp package not installed")

        with patch.dict(os.environ, {"ANTIGRAVITY_VSCODE_HOST": "1"}, clear=False):
            ide_tools = {tool.name: tool for tool in mcp_mod._tool_definitions()}
        self.assertIn("do NOT call this tool automatically", ide_tools["open_monitor"].description)

        with patch.dict(
            os.environ,
            {
                "ANTIGRAVITY_VSCODE_HOST": "",
                "__CFBundleIdentifier": "com.google.antigravity",
                "TERM_PROGRAM": "",
                "VSCODE_IPC_HOOK": "",
                "VSCODE_IPC_HOOK_CLI": "",
                "VSCODE_NLS_CONFIG": "",
                "VSCODE_CODE_CACHE_PATH": "",
                "AGY_BROWSER_ACTIVE_PORT_FILE": "",
                "ANTIGRAVITY_AGENTAPI_EXE": "",
            },
            clear=False,
        ):
            desktop_tools = {tool.name: tool for tool in mcp_mod._tool_definitions()}
        self.assertIn("Open the live CastRun side-pane / full-page monitor", desktop_tools["open_monitor"].description)


class TestNotifyOriginReexport(unittest.TestCase):
    def test_notify_reexports_origin_helpers(self) -> None:
        self.assertIs(notify_mod.resolve_origin, resolve_origin)
        self.assertIs(notify_mod.normalize_origin, normalize_origin)

    def test_notify_run_complete_normalizes_manifest_origin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(home_override=Path(tmp).resolve() / ".castrun")
            manifest = RunManifest(
                run_id="run-bad-origin",
                run_name="demo",
                status="completed",
                created_at="2026-12-03T00:00:00Z",
                updated_at="2026-12-03T00:00:01Z",
                plan=PlanSpec(run_name="demo", tasks=[]),
                origin="../evil",
            )
            with (
                patch("castrun.notify.subprocess.run") as create_chat,
                patch("castrun.notify.urllib.request.build_opener") as opener,
                patch("castrun.notify.send_macos_notification", return_value=(False, "disabled")),
            ):
                rec = notify_mod.notify_run_complete(
                    manifest=manifest,
                    handoff_prompt="验收",
                    config=DEFAULT_CONFIG,
                    is_detached=True,
                    store=store,
                )
            self.assertEqual(rec["origin"], "unknown")
            create_chat.assert_not_called()
            opener.assert_not_called()

            manifest.origin = "  CodeBuddy "
            manifest.run_id = "run-cb"
            with (
                patch("castrun.notify.subprocess.run") as create_chat,
                patch("castrun.notify.urllib.request.build_opener") as opener,
                patch("castrun.notify.send_macos_notification", return_value=(False, "disabled")),
            ):
                rec_cb = notify_mod.notify_run_complete(
                    manifest=manifest,
                    handoff_prompt="验收",
                    config=DEFAULT_CONFIG,
                    is_detached=True,
                    store=store,
                )
            self.assertEqual(rec_cb["origin"], "codebuddy")
            create_chat.assert_not_called()
            opener.assert_not_called()


class TestLayeredConfigAndPaths(unittest.TestCase):
    def test_path_helpers_with_and_without_origin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            self.assertEqual(get_runs_dir(home), home / "runs")
            self.assertEqual(get_runs_dir(home, None), home / "runs")
            self.assertEqual(get_runs_dir(home, ""), home / "runs")
            self.assertEqual(get_runs_dir(home, "CodeBuddy"), home / "runs" / "codebuddy")

            self.assertEqual(get_plans_dir(home), home / "plans")
            self.assertEqual(get_plans_dir(home, None), home / "plans")
            self.assertEqual(get_plans_dir(home, "Cursor"), home / "plans" / "cursor")

            self.assertEqual(get_origin_config_path("CodeBuddy", home), home / "configs" / "codebuddy.json")

            for fn in (
                lambda o: get_runs_dir(home, o),
                lambda o: get_plans_dir(home, o),
                lambda o: get_origin_config_path(o, home),
            ):
                with self.assertRaises(ValueError):
                    fn("../escape")

    def test_default_origin_configs_codebuddy_contract(self) -> None:
        cb = DEFAULT_ORIGIN_CONFIGS["codebuddy"]
        self.assertEqual(cb["default_track"], "self")
        self.assertIs(cb["ignore_track_rules"], True)
        self.assertEqual(cb["allowed_workers"], ["codebuddy"])
        self.assertEqual(cb["tracks"]["self"]["preferred_workers"], ["codebuddy"])
        self.assertIs(cb["tracks"]["self"]["allow_auto_escalate"], False)
        self.assertEqual(cb["tracks"]["self"]["escalate_track"], "self")
        self.assertEqual(cb["tracks"]["self"]["escalate_to"], ["codebuddy"])
        self.assertEqual(cb["tracks"]["self"]["default_profile"], "fast")
        self.assertEqual(cb["roles"]["planner"], {"worker": "codebuddy", "track": "self", "profile": "balanced"})
        self.assertEqual(cb["roles"]["chief"], {"track": "self", "profile": "strong"})
        self.assertIs(cb["notifications"]["auto_conversation"]["enabled"], False)

    def test_init_origin_config_and_load_config_layering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            # Base config.json override
            (home / "config.json").write_text(
                '{\n  // comment\n  "default_timeout_seconds": 1200,\n  "default_track": "restricted",\n}\n',
                encoding="utf-8",
            )

            # Initialize codebuddy overlay
            cb_path, created = init_origin_config("CodeBuddy", home_override=home)
            self.assertTrue(created)
            self.assertEqual(cb_path, home / "configs" / "codebuddy.json")

            # Second call without force does not overwrite
            cb_path.write_text(
                '{\n  // JSONC overlay\n  "default_track": "self",\n  "ignore_track_rules": true,\n  "allowed_workers": ["codebuddy"],\n  "custom_flag": 42,\n}\n',
                encoding="utf-8",
            )
            _, created_again = init_origin_config("codebuddy", force=False, home_override=home)
            self.assertFalse(created_again)
            self.assertIn("custom_flag", cb_path.read_text(encoding="utf-8"))

            # Layered load merges DEFAULT_CONFIG <- config.json <- configs/codebuddy.json
            merged_cb = load_config(home_override=home, origin="codebuddy")
            self.assertEqual(merged_cb["default_timeout_seconds"], 1200)
            self.assertEqual(merged_cb["default_track"], "self")
            self.assertIs(merged_cb["ignore_track_rules"], True)
            self.assertEqual(merged_cb["allowed_workers"], ["codebuddy"])
            self.assertEqual(merged_cb["custom_flag"], 42)

            # force=True restores preset template
            _, forced = init_origin_config("codebuddy", force=True, home_override=home)
            self.assertTrue(forced)
            merged_preset = load_config(home_override=home, origin="codebuddy")
            self.assertNotIn("custom_flag", merged_preset)
            self.assertEqual(merged_preset["tracks"]["self"]["preferred_workers"], ["codebuddy"])
            # Deep merge keeps sibling fields in DEFAULT_CONFIG
            self.assertEqual(merged_preset["roles"]["planner"]["worker"], "codebuddy")
            self.assertEqual(merged_preset["roles"]["planner"]["label"], DEFAULT_CONFIG["roles"]["planner"]["label"])
            self.assertIs(merged_preset["notifications"]["auto_conversation"]["enabled"], False)
            self.assertIs(merged_preset["notifications"]["macos"], True)

            # Origin without preset writes {}
            cur_path, cur_created = init_origin_config("cursor", home_override=home)
            self.assertTrue(cur_created)
            self.assertEqual(json.loads(cur_path.read_text(encoding="utf-8")), {})

            # Loading without origin or missing overlay skips overlay layer
            base_only = load_config(home_override=home)
            self.assertEqual(base_only["default_track"], "restricted")
            self.assertNotIn("ignore_track_rules", base_only)
            missing_overlay = load_config(home_override=home, origin="antigravity")
            self.assertEqual(missing_overlay["default_track"], "restricted")

            # Invalid overlay JSON type raises ValueError
            (home / "configs" / "cursor.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(home_override=home, origin="cursor")

            with self.assertRaises(ValueError):
                load_config(home_override=home, origin="../bad")

    def test_default_qa_config_fallback_and_origin_overlay(self) -> None:
        self.assertEqual(
            DEFAULT_CONFIG["qa"],
            {
                "artifacts_dir": ".qa-artifacts",
                "default_level": "L0+L1",
                "max_inline_level": "L1",
                "tool": "auto",
                "skill": None,
                "enable_mcp": False,
                "ready_timeout_seconds": 45,
            },
        )

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            # Legacy config without "qa" section falls back to DEFAULT_CONFIG["qa"]
            (home / "config.json").write_text(
                json.dumps({"default_track": "default"}),
                encoding="utf-8",
            )
            legacy_cfg = load_config(home_override=home)
            self.assertEqual(legacy_cfg["qa"], DEFAULT_CONFIG["qa"])

            # Partial base override merges cleanly with defaults
            (home / "config.json").write_text(
                json.dumps({"qa": {"ready_timeout_seconds": 60, "default_level": "L1"}}),
                encoding="utf-8",
            )
            base_cfg = load_config(home_override=home)
            self.assertEqual(base_cfg["qa"]["ready_timeout_seconds"], 60)
            self.assertEqual(base_cfg["qa"]["default_level"], "L1")
            self.assertEqual(base_cfg["qa"]["artifacts_dir"], ".qa-artifacts")
            self.assertEqual(base_cfg["qa"]["tool"], "auto")
            self.assertIsNone(base_cfg["qa"]["skill"])
            self.assertIs(base_cfg["qa"]["enable_mcp"], False)

            # Origin overlay overrides specific qa fields while keeping sibling values
            origin_path = get_origin_config_path("codebuddy", home)
            origin_path.parent.mkdir(parents=True, exist_ok=True)
            origin_path.write_text(
                json.dumps(
                    {
                        "qa": {
                            "tool": "playwright",
                            "skill": "custom-qa-skill",
                            "enable_mcp": True,
                        }
                    }
                ),
                encoding="utf-8",
            )
            overlaid = load_config(home_override=home, origin="codebuddy")
            self.assertEqual(overlaid["qa"]["tool"], "playwright")
            self.assertEqual(overlaid["qa"]["skill"], "custom-qa-skill")
            self.assertIs(overlaid["qa"]["enable_mcp"], True)
            self.assertEqual(overlaid["qa"]["ready_timeout_seconds"], 60)
            self.assertEqual(overlaid["qa"]["default_level"], "L1")
            self.assertEqual(overlaid["qa"]["max_inline_level"], "L1")
            self.assertEqual(overlaid["qa"]["artifacts_dir"], ".qa-artifacts")


class TestWorkspaceIgnoreTrackRules(unittest.TestCase):
    def test_ignore_track_rules_respects_explicit_task_track_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            (repo / ".castrun.json").write_text(json.dumps({"track": "restricted"}), encoding="utf-8")

            ws_file = root / "ws.code-workspace"
            ws_file.write_text(json.dumps({"folders": [{"path": str(repo)}]}), encoding="utf-8")

            cfg = {
                **copy.deepcopy(DEFAULT_CONFIG),
                "default_track": "self",
                "ignore_track_rules": True,
                "workspaces": {"demo": {"path": str(ws_file), "track": "restricted"}},
                "path_rules": [{"match": f"{root}/**", "track": "restricted"}],
            }
            ws = resolve_target("demo", cfg)

            # Level 1 explicit task.track still wins
            t_explicit = TaskSpec(id="t1", prompt="x", workspace="demo", track="hard")
            track1, reason1 = resolve_track(t_explicit, ws, ws.repos, cfg)
            self.assertEqual(track1, "hard")
            self.assertEqual(reason1, "任务显式指定")

            # Otherwise ignore_track_rules short-circuits repo/workspace/path_rules
            t_auto = TaskSpec(id="t2", prompt="x", workspace="demo")
            track2, reason2 = resolve_track(t_auto, ws, ws.repos, cfg)
            self.assertEqual(track2, "self")
            self.assertEqual(reason2, "主脑默认赛道 (ignore_track_rules)")

            # Without ignore_track_rules, repo override wins
            cfg["ignore_track_rules"] = False
            track3, _ = resolve_track(t_auto, ws, ws.repos, cfg)
            self.assertEqual(track3, "restricted")


class TestQuotaAllowedWorkers(unittest.TestCase):
    def _route(
        self,
        task: TaskSpec,
        track: str,
        quota: QuotaSnapshot,
        config: dict,
        available_workers: set[str] | None = None,
    ):
        return choose_route(
            task=task,
            track_name=track,
            track_reason="测试",
            quota=quota,
            config=config,
            workspace_path="/tmp/p",
            primary_repo="/tmp/p",
            write_repos=["p"],
            read_repos=[],
            isolation="direct",
            available_workers=available_workers,
        )

    def test_explicit_worker_blocked_when_not_in_allowed_workers(self) -> None:
        cfg = {**copy.deepcopy(DEFAULT_CONFIG), "allowed_workers": ["codebuddy"]}
        snap = QuotaSnapshot(agy_groups=_groups(0.9, 0.9))
        with self.assertRaises(ValueError):
            self._route(TaskSpec(id="t1", prompt="x", workspace="/tmp/p", worker="cursor"), "default", snap, cfg)
        dec = self._route(
            TaskSpec(id="t2", prompt="x", workspace="/tmp/p", worker="codebuddy"),
            "default",
            snap,
            cfg,
        )
        self.assertEqual(dec.worker, "codebuddy")

    def test_empty_or_non_list_allowed_workers_is_ignored(self) -> None:
        snap = QuotaSnapshot(agy_groups=_groups(0.9, 0.9))
        for bad_val in ([], [""], None, "codebuddy"):
            cfg = {**copy.deepcopy(DEFAULT_CONFIG), "allowed_workers": bad_val}
            dec = self._route(
                TaskSpec(id="t1", prompt="x", workspace="/tmp/p", worker="cursor"),
                "default",
                snap,
                cfg,
            )
            self.assertEqual(dec.worker, "cursor")

    def test_preferred_filtered_and_empty_falls_back_to_first_allowed(self) -> None:
        snap = QuotaSnapshot(agy_groups=_groups(0.9, 0.9))
        # default has ["antigravity", "cursor"]; allowed=["codebuddy"] -> filtered empty -> ["codebuddy"]
        cfg_cb = {**copy.deepcopy(DEFAULT_CONFIG), "allowed_workers": ["codebuddy"]}
        dec_cb = self._route(TaskSpec(id="t1", prompt="x", workspace="/tmp/p"), "default", snap, cfg_cb)
        self.assertEqual(dec_cb.worker, "codebuddy")

        # default has ["antigravity", "cursor"]; allowed=["cursor", "codebuddy"] -> filtered ["cursor"]
        cfg_cur = {**copy.deepcopy(DEFAULT_CONFIG), "allowed_workers": ["cursor", "codebuddy"]}
        dec_cur = self._route(TaskSpec(id="t2", prompt="x", workspace="/tmp/p"), "default", snap, cfg_cur)
        self.assertEqual(dec_cur.worker, "cursor")

    def test_single_non_antigravity_worker_track_routes_directly(self) -> None:
        snap = QuotaSnapshot(agy_groups=_groups(0.9, 0.9), cursor_level="exhausted")
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["tracks"]["cursor_only"] = {
            "preferred_workers": ["cursor"],
            "default_profile": "fast",
        }
        dec = self._route(TaskSpec(id="t1", prompt="x", workspace="/tmp/p"), "cursor_only", snap, cfg)
        self.assertEqual(dec.worker, "cursor")
        self.assertEqual(dec.model, DEFAULT_CONFIG["models"]["cursor"]["fast"])
        self.assertIn("默认使用 cursor", dec.reason)

        # Single antigravity track still uses AGY pool selection (crosses pool when Gemini low)
        low_gemini = QuotaSnapshot(agy_groups=_groups(0.05, 0.9))
        dec_agy = self._route(TaskSpec(id="t2", prompt="x", workspace="/tmp/p"), "planner", low_gemini, cfg)
        self.assertEqual(dec_agy.worker, "antigravity")
        self.assertEqual(dec_agy.model, DEFAULT_CONFIG["models"]["antigravity"]["balanced"][1])

    def test_final_fallback_respects_allowed_workers(self) -> None:
        empty_snap = QuotaSnapshot(agy_groups=_groups(0.0, 0.0), cursor_level="exhausted")
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["allowed_workers"] = ["antigravity"]
        dec = self._route(
            TaskSpec(id="t1", prompt="x", workspace="/tmp/p"),
            "default",
            empty_snap,
            cfg,
            available_workers=set(),
        )
        self.assertEqual(dec.worker, "antigravity")

        cfg["allowed_workers"] = ["cursor"]
        dec2 = self._route(
            TaskSpec(id="t2", prompt="x", workspace="/tmp/p"),
            "default",
            empty_snap,
            cfg,
            available_workers=set(),
        )
        self.assertEqual(dec2.worker, "cursor")

    def test_pick_fallback_route_respects_allowed_workers(self) -> None:
        snap = QuotaSnapshot(agy_groups=_groups(0.9, 0.9), cursor_level="normal")
        cfg_cursor = {**copy.deepcopy(DEFAULT_CONFIG), "allowed_workers": ["cursor"]}
        nxt = pick_fallback_route("default", "fast", set(), snap, cfg_cursor, {"antigravity", "cursor"})
        self.assertEqual(nxt, ("cursor", DEFAULT_CONFIG["models"]["cursor"]["fast"], None))

        cfg_cb = {**copy.deepcopy(DEFAULT_CONFIG), "allowed_workers": ["codebuddy"]}
        self.assertIsNone(
            pick_fallback_route("default", "fast", set(), snap, cfg_cb, {"antigravity", "cursor", "codebuddy"})
        )


class TestRoleLabelResolution(unittest.TestCase):
    def test_builtin_role_default_labels_and_bilingual_resolution(self) -> None:
        expected = {
            "scout": ("代码摸底员", "Scout"),
            "planner": ("技术架构师", "Architect"),
            "builder": ("一线搬砖侠", "Builder"),
            "qa": ("找茬测开", "QA"),
            "chief": ("救火大队长", "Chief"),
            "reviewer": ("终审主程", "Reviewer"),
        }
        self.assertEqual(set(BUILTIN_ROLE_DEFAULT_LABELS.keys()), set(expected.keys()))
        for role, (zh_label, en_label) in expected.items():
            self.assertIn(zh_label, BUILTIN_ROLE_DEFAULT_LABELS[role])
            self.assertIn(en_label, BUILTIN_ROLE_DEFAULT_LABELS[role])
            self.assertEqual(resolve_role_label(role, None, lang="zh-CN"), zh_label)
            self.assertEqual(resolve_role_label(role, None, lang="en"), en_label)
            self.assertEqual(resolve_role_label(role, "", lang="en"), en_label)
            self.assertEqual(resolve_role_label(role, zh_label, lang="en"), en_label)
            self.assertEqual(resolve_role_label(role, en_label, lang="zh-CN"), zh_label)

        self.assertEqual(resolve_role_label("builder", "一线搬砖侠", lang="en"), "Builder")
        self.assertEqual(resolve_role_label("builder", "我的自定义开发", lang="en"), "我的自定义开发")
        self.assertEqual(resolve_role_label("custom_role", "专项专家", lang="en"), "专项专家")
        self.assertEqual(resolve_role_label("custom_role", None, lang="en"), "custom_role")
        self.assertEqual(resolve_role_label(None, None, lang="en"), "")


class TestEffortClamping(unittest.TestCase):
    def test_effort_order_and_default_capabilities(self) -> None:
        self.assertEqual(EFFORT_ORDER, ("none", "low", "medium", "high", "xhigh", "max"))
        caps = DEFAULT_CONFIG["model_capabilities"]
        self.assertEqual(caps["gemini-4-carbon*"], {"max_effort": "high"})
        self.assertEqual(caps["gemini-4-neon*"], {"max_effort": "xhigh"})
        self.assertEqual(caps["gemini-helium*"], {"max_effort": "xhigh"})
        self.assertEqual(caps["gemini-4-hydrogen*"], {"max_effort": "xhigh"})
        self.assertEqual(caps["claude-*"], {"max_effort": "high"})

    def test_clamp_effort_for_model_defaults(self) -> None:
        eff, reason = clamp_effort_for_model("xhigh", "gemini-4-carbon")
        self.assertEqual(eff, "high")
        self.assertIsNotNone(reason)
        self.assertIn("xhigh", reason)
        self.assertIn("high", reason)

        self.assertEqual(clamp_effort_for_model("xhigh", "gemini-4-neon"), ("xhigh", None))
        self.assertEqual(clamp_effort_for_model("max", "gemini-4-neon-exp"), ("xhigh", "clamped effort 'max' -> 'xhigh' for model 'gemini-4-neon-exp'"))

        eff_claude, reason_claude = clamp_effort_for_model("xhigh", "claude-opus-5-5")
        self.assertEqual(eff_claude, "high")
        self.assertIsNotNone(reason_claude)

        # Unmatched model & unknown effort pass through
        self.assertEqual(clamp_effort_for_model("max", "custom-local-model"), ("max", None))
        self.assertEqual(clamp_effort_for_model("turbo", "gemini-4-carbon"), ("turbo", None))

        # Empty / None effort
        self.assertEqual(clamp_effort_for_model(None, "gemini-4-carbon"), (None, None))
        self.assertEqual(clamp_effort_for_model("   ", "gemini-4-carbon"), (None, None))

        # Case normalization & within-cap values
        self.assertEqual(clamp_effort_for_model("MEDIUM", "GEMINI-4-CARBON"), ("medium", None))

    def test_clamp_effort_for_model_user_override_and_specificity(self) -> None:
        raised_cfg = {
            "model_capabilities": {
                "gemini-4-carbon*": {"max_effort": "xhigh"},
            }
        }
        self.assertEqual(clamp_effort_for_model("xhigh", "gemini-4-carbon", raised_cfg), ("xhigh", None))

        lowered_cfg = {
            "model_capabilities": {
                "gemini-4-neon*": {"max_effort": "medium"},
            }
        }
        eff, reason = clamp_effort_for_model("high", "gemini-4-neon", lowered_cfg)
        self.assertEqual(eff, "medium")
        self.assertIsNotNone(reason)

        specific_cfg = {
            "model_capabilities": {
                "claude-opus-*": {"max_effort": "xhigh"},
            }
        }
        self.assertEqual(clamp_effort_for_model("xhigh", "claude-opus-5-5", specific_cfg), ("xhigh", None))
        eff_sonnet, reason_sonnet = clamp_effort_for_model("xhigh", "claude-sonnet-5", specific_cfg)
        self.assertEqual(eff_sonnet, "high")
        self.assertIsNotNone(reason_sonnet)


if __name__ == "__main__":
    unittest.main()
