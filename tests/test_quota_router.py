"""Tests for Antigravity /usage parsing, cooldowns, and quota-aware routing."""

from __future__ import annotations

import copy
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun.config import DEFAULT_CONFIG
from castrun.models import QuotaBucket, QuotaGroup, QuotaSnapshot, TaskSpec
from castrun.quota import (
    choose_route,
    classify_agy_pool,
    fetch_agy_usage,
    is_worker_binary_available,
    parse_agy_usage_json,
    parse_scutil_proxy,
    pick_fallback_route,
    run_agy_login,
)

REAL_AGY_USAGE_SAMPLE = json.dumps(
    {
        "conversation_id": "",
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {
                                "id": "gemini-weekly",
                                "window": "weekly",
                                "remaining_fraction": 0.614,
                                "reset_time": "2026-12-02T04:24:34Z",
                            },
                            {
                                "id": "gemini-5h",
                                "window": "5h",
                                "remaining_fraction": 0.956,
                                "reset_time": "2026-11-26T06:57:18Z",
                            },
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {
                                "id": "3p-weekly",
                                "window": "weekly",
                                "remaining_fraction": 1.0,
                                "reset_time": "1970-01-01T00:00:00Z",
                            },
                            {
                                "id": "3p-5h",
                                "window": "5h",
                                "remaining_fraction": 1.0,
                                "reset_time": "1970-01-01T00:00:00Z",
                            },
                        ],
                    },
                ]
            },
        },
    }
)


def _groups(gemini: float, claude: float) -> list[QuotaGroup]:
    return [
        QuotaGroup(
            name="Gemini Models",
            buckets=[QuotaBucket(id="g-w", window="weekly", remaining_fraction=gemini)],
        ),
        QuotaGroup(
            name="Claude and GPT models",
            buckets=[QuotaBucket(id="c-w", window="weekly", remaining_fraction=claude)],
        ),
    ]


def _cool(snapshot: QuotaSnapshot, key: str) -> QuotaSnapshot:
    snapshot.cooldowns[key] = {"until": time.time() + 600, "reason": "429"}
    return snapshot


# default 默认含 gemini-cli；AGY/Cursor 用例显式声明未安装，避免受本机二进制影响。
NO_GEMINI = {"antigravity", "cursor", "codebuddy"}


class TestQuotaRouter(unittest.TestCase):
    def _route(
        self,
        task: TaskSpec,
        track: str,
        quota: QuotaSnapshot,
        config: dict | None = None,
        available_workers: set[str] | None = None,
    ):
        return choose_route(
            task=task,
            track_name=track,
            track_reason="测试",
            quota=quota,
            config=config or DEFAULT_CONFIG,
            workspace_path="/tmp/p",
            primary_repo="/tmp/p",
            write_repos=["p"],
            read_repos=[],
            isolation="direct",
            available_workers=available_workers,
        )

    def test_parse_agy_usage_and_pool_classification(self) -> None:
        groups = parse_agy_usage_json(REAL_AGY_USAGE_SAMPLE)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0].name, "Gemini Models")
        self.assertAlmostEqual(groups[0].min_remaining, 0.614)
        self.assertAlmostEqual(groups[1].min_remaining, 1.0)
        self.assertEqual(classify_agy_pool("gemini-pro"), "Gemini Models")
        self.assertEqual(classify_agy_pool("claude-opus"), "Claude and GPT models")
        self.assertEqual(classify_agy_pool("gpt-oss-120b"), "Claude and GPT models")

    def test_restricted_track_routes_to_codebuddy(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["tracks"]["restricted"] = {
            "description": "受控隔离赛道",
            "preferred_workers": ["codebuddy"],
            "allow_auto_escalate": False,
            "default_profile": "fast",
        }
        snap = QuotaSnapshot(agy_groups=parse_agy_usage_json(REAL_AGY_USAGE_SAMPLE))
        task = TaskSpec(id="t1", prompt="fix", workspace="sample-ws")
        decision = choose_route(
            task=task,
            track_name="restricted",
            track_reason="工作区注册",
            quota=snap,
            config=cfg,
            workspace_path="/tmp/sample-ws.code-workspace",
            primary_repo="/tmp/sample-web",
            write_repos=["sample-web"],
            read_repos=["sample-api"],
            isolation="direct",
        )
        self.assertEqual(decision.worker, "codebuddy")
        self.assertEqual(decision.model, cfg["models"]["codebuddy"]["fast"])

    def test_one_agy_pool_below_threshold_crosses_before_cursor(self) -> None:
        # Gemini 8% < 15%，Claude 90% 健康 → 先跨池，不溢流 Cursor。
        one_low = QuotaSnapshot(agy_groups=_groups(0.08, 0.90))
        d_fast = self._route(
            TaskSpec(id="t-fast", prompt="feat", workspace="/tmp/p"),
            "default",
            one_low,
            available_workers=NO_GEMINI,
        )
        self.assertEqual(d_fast.worker, "antigravity")
        self.assertEqual(d_fast.model, "claude-sonnet")
        self.assertEqual(d_fast.agy_pool, "Claude and GPT models")

        # 两池都低于 15% → 溢流 Cursor。
        both_low = QuotaSnapshot(agy_groups=_groups(0.08, 0.10))
        d_cursor = self._route(
            TaskSpec(id="t-both", prompt="feat", workspace="/tmp/p"),
            "default",
            both_low,
            available_workers=NO_GEMINI,
        )
        self.assertEqual(d_cursor.worker, "cursor")
        self.assertEqual(d_cursor.model, DEFAULT_CONFIG["models"]["cursor"]["fast"])

        # hard/strong：主池 Gemini 8% 不健康，跨到 claude-opus。
        d_hard = self._route(
            TaskSpec(id="t-hard", prompt="hard", workspace="/tmp/p"),
            "hard",
            one_low,
        )
        self.assertEqual(d_hard.worker, "antigravity")
        self.assertEqual(d_hard.model, "claude-opus")

        # 备选 Claude 池冷却后，hard 溢流 Cursor。
        cooled = QuotaSnapshot(agy_groups=_groups(0.08, 0.90))
        _cool(cooled, "antigravity:Claude and GPT models")
        d_cd = self._route(TaskSpec(id="t-cd", prompt="hard", workspace="/tmp/p"), "hard", cooled)
        self.assertEqual(d_cd.worker, "cursor")
        self.assertEqual(d_cd.model, DEFAULT_CONFIG["models"]["cursor"]["strong"])

        # Cursor 已耗尽且主池仅到耗尽线时，仍切到另一健康池。
        exhausted = QuotaSnapshot(cursor_level="exhausted", agy_groups=_groups(0.05, 0.80))
        d_alt = self._route(
            TaskSpec(id="t-ex", prompt="feat", workspace="/tmp/p"),
            "default",
            exhausted,
            available_workers=NO_GEMINI,
        )
        self.assertEqual(d_alt.worker, "antigravity")
        self.assertEqual(d_alt.model, "claude-sonnet")
        self.assertEqual(d_alt.agy_pool, "Claude and GPT models")

        # Cursor=low 时，未耗尽的 AGY（8% >= 5%）优先于 low Cursor。
        cursor_low = QuotaSnapshot(cursor_level="low", agy_groups=_groups(0.08, 0.02))
        d_low = self._route(
            TaskSpec(id="t-low", prompt="feat", workspace="/tmp/p"),
            "default",
            cursor_low,
            available_workers=NO_GEMINI,
        )
        self.assertEqual(d_low.worker, "antigravity")
        self.assertEqual(d_low.model, "gemini-flash")

        # 两池都低于耗尽线时，才接受 low Cursor。
        cursor_low_empty = QuotaSnapshot(cursor_level="low", agy_groups=_groups(0.02, 0.02))
        d_low_cursor = self._route(
            TaskSpec(id="t-low-cursor", prompt="feat", workspace="/tmp/p"),
            "default",
            cursor_low_empty,
            available_workers=NO_GEMINI,
        )
        self.assertEqual(d_low_cursor.worker, "cursor")
        self.assertEqual(d_low_cursor.model, DEFAULT_CONFIG["models"]["cursor"]["fast"])

    def test_gemini_cli_preferred_when_available_and_skipped_otherwise(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["tracks"]["default"]["preferred_workers"] = ["gemini-cli", "antigravity", "cursor"]
        healthy = QuotaSnapshot(agy_groups=_groups(0.80, 0.80))
        task = TaskSpec(id="t-g", prompt="feat", workspace="/tmp/p")
        installed = {"gemini-cli", "antigravity", "cursor"}

        d_hit = self._route(task, "default", healthy, config=cfg, available_workers=installed)
        self.assertEqual(d_hit.worker, "gemini-cli")
        self.assertEqual(d_hit.model, "auto")
        self.assertIsNone(d_hit.agy_pool)

        d_missing = self._route(task, "default", healthy, config=cfg, available_workers=NO_GEMINI)
        self.assertEqual(d_missing.worker, "antigravity")
        self.assertEqual(d_missing.model, "gemini-flash")

        cooled = QuotaSnapshot(agy_groups=_groups(0.80, 0.80))
        _cool(cooled, "gemini-cli")
        d_cooled = self._route(task, "default", cooled, config=cfg, available_workers=installed)
        self.assertEqual(d_cooled.worker, "antigravity")
        self.assertEqual(d_cooled.model, "gemini-flash")

    def test_binary_probe_gates_gemini_cli_when_available_workers_omitted(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["tracks"]["default"]["preferred_workers"] = ["gemini-cli", "antigravity", "cursor"]
        healthy = QuotaSnapshot(agy_groups=_groups(0.80, 0.80))
        task = TaskSpec(id="t-bin", prompt="feat", workspace="/tmp/p")
        with patch("castrun.quota.shutil.which", return_value="/usr/local/bin/gemini"):
            self.assertTrue(is_worker_binary_available("gemini-cli"))
            self.assertTrue(is_worker_binary_available("cursor"))
            d_hit = self._route(task, "default", healthy, config=cfg)
        self.assertEqual(d_hit.worker, "gemini-cli")

        with patch("castrun.quota.shutil.which", return_value=None):
            self.assertFalse(is_worker_binary_available("gemini-cli"))
            d_skip = self._route(task, "default", healthy, config=cfg)
        self.assertEqual(d_skip.worker, "antigravity")
        self.assertEqual(d_skip.model, "gemini-flash")

    def test_strong_prefers_primary_then_crosses_pool_at_six_and_sixteen(self) -> None:
        healthy = QuotaSnapshot(agy_groups=_groups(0.80, 0.80))
        d_primary = self._route(
            TaskSpec(id="t-strong", prompt="hard", workspace="/tmp/p", profile="strong"),
            "hard",
            healthy,
        )
        self.assertEqual(d_primary.worker, "antigravity")
        self.assertEqual(d_primary.model, "gemini-pro")
        self.assertEqual(d_primary.agy_pool, "Gemini Models")

        # Gemini 6% < 15%，Claude 16% >= 15% → claude-opus。
        mixed = QuotaSnapshot(agy_groups=_groups(0.06, 0.16))
        d_alt = self._route(
            TaskSpec(id="t-mix", prompt="hard", workspace="/tmp/p", profile="strong"),
            "hard",
            mixed,
        )
        self.assertEqual(d_alt.worker, "antigravity")
        self.assertEqual(d_alt.model, "claude-opus")
        self.assertEqual(d_alt.agy_pool, "Claude and GPT models")

    def test_track_without_cursor_routes_without_error(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["tracks"]["default"]["preferred_workers"] = ["gemini-cli", "antigravity"]
        cfg["models"].pop("cursor")
        task = TaskSpec(id="t-nocursor", prompt="feat", workspace="/tmp/p")

        d_gemini = self._route(
            task,
            "default",
            QuotaSnapshot(agy_groups=_groups(0.80, 0.80)),
            config=cfg,
            available_workers={"gemini-cli", "antigravity"},
        )
        self.assertEqual(d_gemini.worker, "gemini-cli")

        d_agy = self._route(
            task,
            "default",
            QuotaSnapshot(agy_groups=_groups(0.04, 0.80)),
            config=cfg,
            available_workers={"antigravity"},
        )
        self.assertEqual(d_agy.worker, "antigravity")
        self.assertEqual(d_agy.model, "claude-sonnet")

        d_fallback = self._route(
            task,
            "default",
            QuotaSnapshot(agy_groups=_groups(0.01, 0.01)),
            config=cfg,
            available_workers={"antigravity"},
        )
        self.assertEqual(d_fallback.worker, "antigravity")

        d_codebuddy = self._route(
            task,
            "default",
            QuotaSnapshot(agy_groups=_groups(0.01, 0.01)),
            config=cfg,
            available_workers=set(),
        )
        self.assertEqual(d_codebuddy.worker, "codebuddy")

        nxt = pick_fallback_route(
            "default",
            "fast",
            set(),
            QuotaSnapshot(agy_groups=_groups(0.50, 0.50)),
            cfg,
            {"antigravity"},
        )
        self.assertEqual(nxt, ("antigravity", "gemini-flash", "Gemini Models"))
        self.assertIsNone(
            pick_fallback_route(
                "default",
                "fast",
                {("antigravity", "Gemini Models"), ("antigravity", "Claude and GPT models")},
                QuotaSnapshot(agy_groups=_groups(0.50, 0.50)),
                cfg,
                {"antigravity"},
            )
        )

    def test_pick_fallback_route_waterfall(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["tracks"]["default"]["preferred_workers"] = ["gemini-cli", "antigravity", "cursor"]
        snap = QuotaSnapshot(agy_groups=_groups(0.50, 0.40), cursor_level="normal")
        available = {"gemini-cli", "antigravity", "cursor", "codebuddy"}
        tried: set[tuple[str, str | None]] = set()
        steps: list[tuple[str, str, str | None]] = []
        for _ in range(6):
            nxt = pick_fallback_route("default", "fast", tried, snap, cfg, available)
            if nxt is None:
                break
            steps.append(nxt)
            tried.add((nxt[0], nxt[2]))

        self.assertEqual(
            steps,
            [
                ("gemini-cli", "auto", None),
                ("antigravity", "gemini-flash", "Gemini Models"),
                ("antigravity", "claude-sonnet", "Claude and GPT models"),
                ("cursor", DEFAULT_CONFIG["models"]["cursor"]["fast"], None),
            ],
        )
        self.assertIsNone(pick_fallback_route("default", "fast", tried, snap, cfg, available))

        # 主池低于耗尽线时跳过，直接给出备选池；Cursor low 仍可接，exhausted 不接。
        degraded = QuotaSnapshot(agy_groups=_groups(0.01, 0.50), cursor_level="low")
        alt = pick_fallback_route(
            "default",
            "fast",
            {("gemini-cli", None)},
            degraded,
            cfg,
            available,
        )
        self.assertEqual(alt, ("antigravity", "claude-sonnet", "Claude and GPT models"))

        exhausted = QuotaSnapshot(agy_groups=_groups(0.01, 0.01), cursor_level="exhausted")
        self.assertIsNone(
            pick_fallback_route(
                "default",
                "fast",
                {("gemini-cli", None)},
                exhausted,
                cfg,
                available,
            )
        )

        cooled = QuotaSnapshot(agy_groups=_groups(0.50, 0.40))
        _cool(cooled, "gemini-cli")
        skipped = pick_fallback_route("default", "fast", set(), cooled, cfg, available)
        self.assertEqual(skipped[0], "antigravity")

    def test_alt_pool_flag_off_overflows_to_cursor_before_crossing(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["quota_policy"]["agy_prefer_alt_pool_before_fallback"] = False
        d = self._route(
            TaskSpec(id="t-flag", prompt="feat", workspace="/tmp/p"),
            "default",
            QuotaSnapshot(agy_groups=_groups(0.08, 0.90)),
            config=cfg,
            available_workers=NO_GEMINI,
        )
        self.assertEqual(d.worker, "cursor")
        self.assertEqual(d.model, DEFAULT_CONFIG["models"]["cursor"]["fast"])

    def test_default_and_example_config_contract(self) -> None:
        self.assertEqual(
            DEFAULT_CONFIG["tracks"]["default"]["preferred_workers"],
            ["antigravity", "cursor"],
        )
        self.assertEqual(DEFAULT_CONFIG["tracks"]["hard"]["preferred_workers"], ["antigravity", "cursor"])
        self.assertIs(DEFAULT_CONFIG["quota_policy"]["agy_prefer_alt_pool_before_fallback"], True)
        self.assertEqual(
            DEFAULT_CONFIG["models"]["antigravity"],
            {
                "fast": ["gemini-flash", "claude-sonnet"],
                "balanced": ["gemini-pro", "claude-sonnet"],
                "strong": ["gemini-pro", "claude-opus"],
            },
        )
        self.assertEqual(
            DEFAULT_CONFIG["models"]["gemini-cli"],
            {"fast": "auto", "balanced": "auto", "strong": "auto"},
        )
        self.assertEqual(
            DEFAULT_CONFIG["watchdog"]["gemini-cli"],
            {"first_activity_seconds": 120, "idle_seconds": 240},
        )

        example = json.loads((Path(__file__).resolve().parents[1] / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["tracks"]["default"]["preferred_workers"], ["antigravity", "cursor"])
        self.assertEqual(example["tracks"]["hard"]["preferred_workers"], ["antigravity", "cursor"])
        self.assertIs(example["quota_policy"]["agy_prefer_alt_pool_before_fallback"], True)
        self.assertEqual(example["models"]["antigravity"], DEFAULT_CONFIG["models"]["antigravity"])
        self.assertEqual(example["models"]["gemini-cli"], DEFAULT_CONFIG["models"]["gemini-cli"])
        self.assertEqual(example["watchdog"]["gemini-cli"], DEFAULT_CONFIG["watchdog"]["gemini-cli"])


class TestAgyProbe(unittest.TestCase):
    def test_parse_scutil_proxy_prefers_static_and_notes_pac(self) -> None:
        updates, note = parse_scutil_proxy(
            "HTTPEnable : 1\nHTTPProxy : 127.0.0.1\nHTTPPort : 7890\nHTTPSEnable : 0\n"
        )
        self.assertEqual(updates["HTTP_PROXY"], "http://127.0.0.1:7890")
        self.assertIsNone(note)
        updates, note = parse_scutil_proxy(
            "ProxyAutoConfigEnable : 1\nProxyAutoConfigURLString : http://127.0.0.1/proxy.pac\n"
        )
        self.assertEqual(updates, {})
        self.assertIn("PAC", note or "")

    def test_fetch_stops_when_login_prompt_appears(self) -> None:
        with (
            patch("castrun.quota.resolve_proxy_env", return_value=({}, None)),
            patch(
                "castrun.quota._run_agy_usage",
                return_value=(-1, "", "You are not logged into Antigravity", True),
            ),
        ):
            groups, err = fetch_agy_usage()
        self.assertEqual(groups, [])
        self.assertIn("quota login", err or "")

    def test_login_without_tty_does_not_start_agy(self) -> None:
        with (
            patch("castrun.quota.resolve_proxy_env", return_value=({}, None)),
            patch("castrun.quota.sys.stdin") as stdin,
            patch("castrun.quota.subprocess.run") as run,
            patch("castrun.quota.subprocess.Popen") as popen,
        ):
            stdin.isatty.return_value = False
            rc = run_agy_login(None)
        self.assertEqual(rc, 2)
        run.assert_not_called()
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
