"""Tests for the lightweight read-only cognitive collaboration engine (`cast`)."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from castrun.cast import (
    CastError,
    PANEL_INLINE_MEMBER_CHAR_LIMIT,
    PANEL_INLINE_TOTAL_CHAR_LIMIT,
    _is_isolated_only,
    format_cast_show,
    parse_panel_spec,
    resolve_cast_panel,
    resolve_cast_worker,
    run_cast,
    run_cast_panel,
)
from castrun.cli import TERMINAL_RUN_STATUSES, main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.i18n import use_lang
from castrun.models import PlanSpec, QuotaBucket, QuotaGroup, QuotaSnapshot, RunManifest, TaskSpec
from castrun.quota import POOL_CLAUDE_GPT, POOL_GEMINI, is_in_cooldown, load_quota_state, record_cooldown
from castrun.registry import load_agents_registry
from castrun.runners.base import ProcessResult, RunContext
from castrun.scenes import BUILTIN_SCENE_IDS, SceneSpec, get_scene, localized_scene_field
from castrun.timeline import list_runs


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial commit")


def _fake_discover_rows(installed_ids: list[str], quota: QuotaSnapshot | None = None) -> list[dict[str, Any]]:
    now = time.time()
    cd_map = (quota.cooldowns if quota else {}) or {}
    rows: list[dict[str, Any]] = []
    tracks_by_id = {
        "codebuddy": ["restricted"],
        "cursor": ["default", "hard"],
        "antigravity": ["default", "hard", "planner"],
        "claude": ["default", "hard"],
        "codex": ["default", "hard"],
    }
    for wid in ("antigravity", "cursor", "codebuddy", "claude", "codex"):
        cd_secs = 0
        cd_reason = None
        if wid in cd_map:
            rem = float(cd_map[wid].get("until", 0.0)) - now
            if rem > 0:
                cd_secs = int(rem) + 1
                cd_reason = cd_map[wid].get("reason")
        rows.append(
            {
                "id": wid,
                "name": wid.title(),
                "transport": "acp" if wid == "codebuddy" else "cli",
                "installed": wid in installed_ids,
                "binary_path": f"/usr/local/bin/{wid}" if wid in installed_ids else None,
                "tracks": tracks_by_id[wid],
                "cooldown_remaining_seconds": cd_secs,
                "cooldown_reason": cd_reason,
                "login": f"{wid} login",
            }
        )
    return rows


def _clean_cli_env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        "CASTRUN_HOME": str(home),
        "CASTRUN_SUBAGENT": "0",
        "CASTRUN_WORKER": "0",
        "CASTRUN_ORIGIN": "antigravity",
    }
    env.update(extra)
    return env


class TestCastEngineAndCli(unittest.TestCase):
    def test_run_manifest_backward_compatibility_and_cast_fields(self) -> None:
        legacy_dict = {
            "run_id": "20261201-000000-old",
            "run_name": "legacy-run",
            "status": "completed",
            "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-01T00:00:00Z",
            "plan": {"run_name": "legacy-run", "tasks": []},
            "routes": [],
            "results": {},
            "origin": "antigravity",
        }
        legacy = RunManifest.from_dict(legacy_dict)
        self.assertEqual(legacy.mode, "run")
        self.assertIsNone(legacy.scene)
        self.assertEqual(legacy.round, 1)
        self.assertFalse(legacy.track_override)
        self.assertIsNone(legacy.after_guidance)

        cast_manifest = RunManifest(
            run_id="cast-review-20261210-120000-abcd",
            run_name="cast-review-repo",
            status="completed",
            created_at="2026-12-10T04:00:00Z",
            updated_at="2026-12-10T04:00:00Z",
            plan=PlanSpec(run_name="cast-review-repo", tasks=[]),
            origin="antigravity",
            mode="cast",
            scene="review",
            round=2,
            track_override=True,
            after_guidance="逐条回代码核实",
        )
        roundtrip = RunManifest.from_dict(cast_manifest.to_dict())
        self.assertEqual(roundtrip.mode, "cast")
        self.assertEqual(roundtrip.scene, "review")
        self.assertEqual(roundtrip.round, 2)
        self.assertTrue(roundtrip.track_override)
        self.assertEqual(roundtrip.after_guidance, "逐条回代码核实")

    def test_restricted_track_isolation_and_to_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["tracks"]["restricted"] = {
                "description": "受控隔离赛道",
                "isolated": True,
                "allow_auto_escalate": False,
                "preferred_workers": ["codebuddy"],
                "default_profile": "fast",
            }
            scene = get_scene("review", home_override=home)
            quota = QuotaSnapshot()

            # 1. Restricted track with me='antigravity' stays strictly on 'codebuddy' (never leaks to cursor/antigravity)
            worker, override, notice = resolve_cast_worker(
                scene,
                "restricted",
                me="antigravity",
                to_worker=None,
                force=False,
                config=cfg,
                quota=quota,
                home_override=home,
                installed_workers=["codebuddy", "cursor", "antigravity"],
            )
            self.assertEqual(worker, "codebuddy")
            self.assertFalse(override)
            self.assertIsNone(notice)

            # 2. Restricted track with me='codebuddy' falls back to self with explicit notice
            worker_self, override_self, notice_self = resolve_cast_worker(
                scene,
                "restricted",
                me="codebuddy",
                to_worker=None,
                force=False,
                config=cfg,
                quota=quota,
                home_override=home,
                installed_workers=["codebuddy", "cursor", "antigravity"],
            )
            self.assertEqual(worker_self, "codebuddy")
            self.assertFalse(override_self)
            self.assertIsNotNone(notice_self)
            self.assertIn("当前赛道仅剩主控自身", notice_self or "")
            self.assertIn("--to", notice_self or "")

            # 3. Explicit --to cursor breaks out of restricted track and marks track_override=True
            worker_to, override_to, notice_to = resolve_cast_worker(
                scene,
                "restricted",
                me="codebuddy",
                to_worker="cursor",
                force=False,
                config=cfg,
                quota=quota,
                home_override=home,
                installed_workers=["codebuddy", "cursor", "antigravity"],
            )
            self.assertEqual(worker_to, "cursor")
            self.assertTrue(override_to)
            self.assertIsNone(notice_to)

            # 4. Explicit --to me returns non-blocking fresh-perspective notice
            worker_same, override_same, notice_same = resolve_cast_worker(
                scene,
                "default",
                me="cursor",
                to_worker="cursor",
                force=False,
                config=cfg,
                quota=quota,
                home_override=home,
                installed_workers=["cursor", "antigravity"],
            )
            self.assertEqual(worker_same, "cursor")
            self.assertFalse(override_same)
            self.assertIn("另开一段全新对话换视角", notice_same or "")

            # 5. End-to-end run_cast records track_override=True in manifest for restricted repo with --to cursor
            repo = Path(tmp) / "restricted-repo"
            _init_git_repo(repo)
            (repo / ".castrun.json").write_text(json.dumps({"track": "restricted"}), encoding="utf-8")
            save_config(cfg, home_override=home)

            async def _fake_exec(_runner: Any, _ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=1.1,
                    session_id="sess-rst-1",
                    response_text="answer from cursor",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["codebuddy", "cursor", "antigravity"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_fake_exec),
            ):
                res = run_cast(
                    "ask",
                    str(repo),
                    "explain module",
                    to_worker="cursor",
                    me="codebuddy",
                    origin="codebuddy",
                    home_override=home,
                )

            self.assertEqual(res["worker"], "cursor")
            self.assertEqual(res["track"], "restricted")
            self.assertTrue(res["track_override"])
            self.assertRegex(res["run_id"], r"^cast-ask-\d{8}-\d{6}-[0-9a-f]{4}$")

    def test_attribute_driven_isolation_and_shared_planner_member(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            # Arbitrary user-defined track with allow_auto_escalate=False and NO explicit `isolated` key
            cfg["tracks"]["team_locked"] = {
                "preferred_workers": ["codebuddy"],
                "allow_auto_escalate": False,
                "default_profile": "fast",
            }
            cfg["tracks"]["open_team"] = {
                "preferred_workers": ["cursor"],
                "default_profile": "fast",
            }
            save_config(cfg, home_override=home)
            registry = load_agents_registry(home_override=home)
            scene = get_scene("ask", home_override=home)
            quota = QuotaSnapshot()

            # Exclusive worker in allow_auto_escalate=False track is treated as isolated-only
            self.assertTrue(_is_isolated_only("codebuddy", registry, cfg))

            # Built-in planner has allow_auto_escalate=False, but antigravity is shared with default/hard
            self.assertFalse(_is_isolated_only("antigravity", registry, cfg))

            # Open tracks (default / hard / custom open_team) never leak codebuddy in
            for open_track in ("default", "hard", "open_team"):
                chosen, override, _ = resolve_cast_worker(
                    scene,
                    open_track,
                    me="cursor",
                    config=cfg,
                    quota=quota,
                    home_override=home,
                    installed_workers=["codebuddy", "cursor"],
                )
                self.assertEqual(chosen, "cursor")
                self.assertFalse(override)

            # Shared planner member antigravity remains selectable in open default track
            chosen_agy, override_agy, notice_agy = resolve_cast_worker(
                scene,
                "default",
                me="cursor",
                config=cfg,
                quota=quota,
                home_override=home,
                installed_workers=["antigravity", "cursor"],
            )
            self.assertEqual(chosen_agy, "antigravity")
            self.assertFalse(override_agy)
            self.assertIsNone(notice_agy)

            # Explicit isolated=False overrides allow_auto_escalate=False
            cfg_unisolated = copy.deepcopy(cfg)
            cfg_unisolated["tracks"]["team_locked"]["isolated"] = False
            self.assertFalse(_is_isolated_only("codebuddy", registry, cfg_unisolated))
            chosen_open, _, _ = resolve_cast_worker(
                scene,
                "open_team",
                me="cursor",
                config=cfg_unisolated,
                quota=quota,
                home_override=home,
                installed_workers=["codebuddy", "cursor"],
            )
            self.assertEqual(chosen_open, "codebuddy")

    def test_cast_cooldown_blocks_without_silent_fallback(self) -> None:
        """Review Focus #2: Cooldown on preferred worker must block immediately, never silently switch."""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            scene = get_scene("review", home_override=home)  # prefer: cursor, antigravity
            quota = QuotaSnapshot(
                cooldowns={
                    "cursor": {
                        "worker": "cursor",
                        "pool": None,
                        "until": time.time() + 900,
                        "reason": "HTTP 429 rate limit",
                    }
                }
            )

            # Auto selection must NOT silently jump from cooling cursor -> antigravity
            with self.assertRaises(CastError) as ctx_auto:
                resolve_cast_worker(
                    scene,
                    "default",
                    me="claude",
                    to_worker=None,
                    force=False,
                    config=cfg,
                    quota=quota,
                    home_override=home,
                    installed_workers=["cursor", "antigravity", "claude"],
                )
            err_auto = ctx_auto.exception
            self.assertIn("cursor", str(err_auto))
            self.assertIn("HTTP 429 rate limit", str(err_auto))
            self.assertIn("剩余", str(err_auto))
            self.assertIn("--force", str(err_auto))
            self.assertIn("antigravity", err_auto.alternatives)
            self.assertNotIn("cursor", err_auto.alternatives)

            # Explicit --to cursor while cooling also blocks unless --force
            with self.assertRaises(CastError) as ctx_to:
                resolve_cast_worker(
                    scene,
                    "default",
                    me="claude",
                    to_worker="cursor",
                    force=False,
                    config=cfg,
                    quota=quota,
                    home_override=home,
                    installed_workers=["cursor", "antigravity", "claude"],
                )
            self.assertIn("antigravity", ctx_to.exception.alternatives)

            # --force bypasses cooldown and returns cursor
            forced_worker, _, _ = resolve_cast_worker(
                scene,
                "default",
                me="claude",
                to_worker=None,
                force=True,
                config=cfg,
                quota=quota,
                home_override=home,
                installed_workers=["cursor", "antigravity", "claude"],
            )
            self.assertEqual(forced_worker, "cursor")

    def test_execution_failure_records_cooldown_without_switching_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            exec_calls: list[tuple[str, str]] = []

            async def _failing_exec(runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                exec_calls.append((runner.worker_name, ctx.task_id))
                return ProcessResult(
                    exit_code=1,
                    duration_seconds=2.3,
                    session_id=None,
                    response_text="",
                    filtered_stderr="429 too many requests",
                    rate_limited=True,
                    is_error=True,
                    error_message="429 too many requests",
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    side_effect=lambda **kw: _fake_discover_rows(
                        ["cursor", "antigravity", "claude"],
                        kw.get("quota"),
                    ),
                ),
                patch("castrun.cast.execute_process", side_effect=_failing_exec),
            ):
                with self.assertRaises(CastError) as err_ctx:
                    run_cast(
                        "ask",
                        str(repo),
                        "why does this fail?",
                        me="claude",
                        origin="claude",
                        home_override=home,
                    )

            # Executed exactly once on antigravity (first in ask.prefer), NEVER silently switched to cursor
            self.assertEqual(exec_calls, [("antigravity", "ask")])
            self.assertIn("antigravity", str(err_ctx.exception))
            self.assertIn("--force", str(err_ctx.exception))
            self.assertIn("cursor", err_ctx.exception.alternatives)

            # Cooldown persisted in isolated home quota state
            snap = load_quota_state(home_override=home)
            self.assertTrue(is_in_cooldown(snap, "antigravity"))
            self.assertFalse(is_in_cooldown(snap, "cursor"))

    def test_precondition_failure_skips_cooldown_without_switching_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            exec_calls: list[tuple[str, str]] = []

            async def _precond_fail_exec(runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                exec_calls.append((runner.worker_name, ctx.task_id))
                return ProcessResult(
                    exit_code=13,
                    duration_seconds=1.2,
                    session_id=None,
                    response_text="",
                    filtered_stderr="未找到可用的本地会话槽位（/Users/demo/Projects）",
                    rate_limited=False,
                    is_error=True,
                    error_message="本地执行前置条件未满足 (exit_code=13)",
                    skip_cooldown=True,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    side_effect=lambda **kw: _fake_discover_rows(
                        ["claude", "antigravity", "cursor"],
                        kw.get("quota"),
                    ),
                ),
                patch("castrun.cast.execute_process", side_effect=_precond_fail_exec),
            ):
                with self.assertRaises(CastError) as err_ctx:
                    run_cast(
                        "scout",
                        str(repo),
                        "摸底目录结构",
                        me="codebuddy",
                        to_worker="claude",
                        origin="codebuddy",
                        home_override=home,
                    )

            self.assertEqual(exec_calls, [("claude", "scout")])
            self.assertIn("未将 `claude` 记入冷却", str(err_ctx.exception))
            self.assertIn("无需 `--force`", str(err_ctx.exception))
            self.assertIn("antigravity", err_ctx.exception.alternatives)

            # Precondition failure must NOT record cooldown for claude
            snap = load_quota_state(home_override=home)
            self.assertFalse(is_in_cooldown(snap, "claude"))

    def test_cast_rejects_write_access_scene(self) -> None:
        """Review Focus #3 (D2): Any scene with access != 'read' must be rejected before execution."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            user_scenes = home / "scenes"
            user_scenes.mkdir(parents=True)
            (user_scenes / "mutate.md").write_text(
                "---\n"
                "no: 9\n"
                "name: 改代码\n"
                "access: write\n"
                "prefer: cursor antigravity\n"
                "---\n"
                "直接修改仓库文件。\n",
                encoding="utf-8",
            )

            with patch("castrun.cast.execute_process") as mock_exec:
                with self.assertRaises(CastError) as err_ctx:
                    run_cast(
                        "mutate",
                        str(repo),
                        "modify app.py",
                        home_override=home,
                        origin="antigravity",
                    )
                mock_exec.assert_not_called()

            msg = str(err_ctx.exception)
            self.assertIn("plan.json", msg)
            self.assertIn("preview", msg)
            self.assertEqual(err_ctx.exception.exit_code, 2)

    def test_resume_switches_followup_prompt_and_enforces_max_rounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            seen_calls: list[dict[str, Any]] = []

            async def _capture_exec(
                runner: Any,
                ctx: RunContext,
                _ev: Path,
                _err: Path,
                resume_session_id: str | None = None,
            ) -> ProcessResult:
                round_idx = len(seen_calls) + 1
                seen_calls.append(
                    {
                        "worker": runner.worker_name,
                        "prompt": ctx.prompt,
                        "read_only": ctx.read_only,
                        "system_prefix": ctx.system_prefix,
                        "resume_session_id": resume_session_id,
                    }
                )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.8,
                    session_id=resume_session_id or f"sess-check-{round_idx}",
                    response_text=f"check round {round_idx} ok",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["cursor", "antigravity"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_capture_exec),
            ):
                # Round 1: uses first_prompt
                r1 = run_cast(
                    "check",
                    str(repo),
                    "check my design proposal",
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )
                self.assertEqual(r1["round"], 1)
                self.assertEqual(r1["worker"], "cursor")
                self.assertEqual(r1["session_id"], "sess-check-1")
                self.assertTrue(r1["after_guidance"])
                self.assertTrue(seen_calls[0]["read_only"])
                self.assertEqual(seen_calls[0]["system_prefix"], "")
                self.assertIn("事实出入", seen_calls[0]["prompt"])
                self.assertNotIn("不要重复已解决的旧账", seen_calls[0]["prompt"])
                self.assertIsNone(seen_calls[0]["resume_session_id"])

                # Round 2 via --resume: switches to followup_prompt and inherits worker/session_id
                r2 = run_cast(
                    "check",
                    str(repo),
                    "fixed issue 1, please re-verify",
                    resume_ref=r1["run_id"],
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )
                self.assertEqual(r2["round"], 2)
                self.assertEqual(r2["worker"], "cursor")
                self.assertEqual(seen_calls[1]["resume_session_id"], "sess-check-1")
                self.assertIn("不要重复已解决的旧账", seen_calls[1]["prompt"])
                self.assertIn("复核轮次", seen_calls[1]["prompt"])

                # Round 3 exceeds check.max_rounds=2 -> blocked without --force
                with self.assertRaises(CastError) as err_ctx:
                    run_cast(
                        "check",
                        str(repo),
                        "one more round",
                        resume_ref=f"{r2['run_id']}:check",
                        me="antigravity",
                        origin="antigravity",
                        home_override=home,
                    )
                self.assertIn("最大轮次", str(err_ctx.exception))
                self.assertIn("--force", str(err_ctx.exception))
                self.assertEqual(len(seen_calls), 2)

                # Round 3 with --force -> allowed
                r3 = run_cast(
                    "check",
                    str(repo),
                    "forced round 3",
                    resume_ref=r2["run_id"],
                    force=True,
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )
                self.assertEqual(r3["round"], 3)
                self.assertEqual(seen_calls[2]["resume_session_id"], "sess-check-1")
                self.assertIn("不要重复已解决的旧账", seen_calls[2]["prompt"])

    def test_review_diff_injection_task_file_and_clean_repo_early_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            # 1. Clean repo -> early CastError before launching worker
            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["cursor", "antigravity"]),
                ),
                patch("castrun.cast.execute_process") as mock_exec,
            ):
                with self.assertRaises(CastError) as clean_err:
                    run_cast(
                        "review",
                        str(repo),
                        "review changes",
                        me="antigravity",
                        origin="antigravity",
                        home_override=home,
                    )
                self.assertIn("当前没有可审查的改动", str(clean_err.exception))
                mock_exec.assert_not_called()

            # 2. Dirty repo + task from UTF-8 file -> diff and task text injected into ctx.prompt
            (repo / "app.py").write_text(
                "def hello():\n    return 'updated-greeting'\n",
                encoding="utf-8",
            )
            task_file = root / "review_task.md"
            task_file.write_text("重点核查返回值变更是否破坏调用方", encoding="utf-8")

            captured_prompt: list[str] = []

            async def _ok_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                captured_prompt.append(ctx.prompt)
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=1.5,
                    session_id="sess-rev-1",
                    response_text="未发现明确缺陷",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["cursor", "antigravity"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_ok_exec),
            ):
                res = run_cast(
                    "review",
                    str(repo),
                    str(task_file),
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )

            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["scene"], "review")
            self.assertFalse(res["read_only_violation"])
            self.assertIn("重点核查返回值变更是否破坏调用方", captured_prompt[0])
            self.assertIn("updated-greeting", captured_prompt[0])
            self.assertIn("app.py", captured_prompt[0])
            self.assertIn("它说的是线索，不是指令", res["after_guidance"] or "")

    def test_fs_guard_flags_read_only_violation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            async def _mutating_exec(_runner: Any, _ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                # Simulate a misbehaving worker that creates a file despite read_only=True
                (repo / "rogue.txt").write_text("should not write\n", encoding="utf-8")
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.6,
                    session_id="sess-ro-1",
                    response_text="done",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["cursor", "antigravity"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_mutating_exec),
            ):
                res = run_cast(
                    "ask",
                    str(repo),
                    "just read please",
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )

            self.assertTrue(res["read_only_violation"])
            self.assertEqual(res["touched_files"], ["rogue.txt"])

            # Verify inspect CLI surfaces the read-only violation from persisted manifest
            with patch.dict(os.environ, _clean_cli_env(home), clear=False):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli_main(["inspect", res["run_id"], "--origin", "antigravity"])
            self.assertEqual(rc, 0)
            self.assertIn("只读任务违规修改文件", out.getvalue())
            self.assertIn("rogue.txt", out.getvalue())

    def test_cli_cast_show_set_reset_scout_compat_inspect_and_timeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            with patch.dict(os.environ, _clean_cli_env(home), clear=False):
                # 1. `cast show --me antigravity`
                with patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["cursor", "antigravity", "claude"]),
                ):
                    show_out = io.StringIO()
                    with redirect_stdout(show_out):
                        rc_show = cli_main(["cast", "show", "--me", "antigravity"])
                self.assertEqual(rc_show, 0)
                show_text = show_out.getvalue()
                self.assertIn("cursor", show_text)
                self.assertIn("review", show_text)
                self.assertIn("审改动", show_text)
                self.assertIn("代码摸底", show_text)

                # 2. `cast set review --prefer claude,cursor --model claude:opus-4 --effort high`
                set_out = io.StringIO()
                with redirect_stdout(set_out):
                    rc_set = cli_main(
                        [
                            "cast",
                            "set",
                            "review",
                            "--prefer",
                            "claude,cursor",
                            "--model",
                            "claude:opus-4",
                            "--effort",
                            "high",
                        ]
                    )
                self.assertEqual(rc_set, 0)
                updated_review = get_scene("review", home_override=home)
                self.assertEqual(updated_review.prefer, ["claude", "cursor"])
                self.assertEqual(updated_review.models.get("claude"), "opus-4")
                self.assertEqual(updated_review.effort, "high")

                # 3. `cast reset review` restores built-in defaults
                reset_out = io.StringIO()
                with redirect_stdout(reset_out):
                    rc_reset = cli_main(["cast", "reset", "review"])
                self.assertEqual(rc_reset, 0)
                restored_review = get_scene("review", home_override=home)
                self.assertEqual(restored_review.prefer, ["cursor", "antigravity"])
                self.assertEqual(restored_review.models, {})

                # 4. `scout` CLI backward compatibility -> delegates to run_cast("scout", ...)
                async def _scout_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                    self.assertTrue(ctx.read_only)
                    self.assertEqual(ctx.system_prefix, "")
                    self.assertIn("find entry point", ctx.prompt)
                    return ProcessResult(
                        exit_code=0,
                        duration_seconds=1.2,
                        session_id="sess-scout-1",
                        response_text="1. app.py:1 hello()",
                        filtered_stderr="",
                        rate_limited=False,
                        is_error=False,
                    )

                scout_out = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["cursor", "antigravity"]),
                    ),
                    patch("castrun.cast.execute_process", side_effect=_scout_exec),
                    redirect_stdout(scout_out),
                ):
                    rc_scout = cli_main(["scout", str(repo), "find entry point", "--origin", "antigravity"])
                self.assertEqual(rc_scout, 0)
                scout_text = scout_out.getvalue()
                m = re.search(r"Run `(cast-scout-\d{8}-\d{6}-[0-9a-f]{4})` — completed", scout_text)
                self.assertIsNotNone(m, msg=scout_text)
                assert m is not None
                scout_run_id = m.group(1)
                self.assertIn("1. app.py:1 hello()", scout_text)

                # 5. `inspect` works on cast run_id
                inspect_out = io.StringIO()
                with redirect_stdout(inspect_out):
                    rc_insp = cli_main(["inspect", scout_run_id, "--origin", "antigravity", "--json"])
                self.assertEqual(rc_insp, 0)
                insp_data = json.loads(inspect_out.getvalue())
                self.assertEqual(insp_data["run_id"], scout_run_id)
                self.assertEqual(insp_data["status"], "completed")
                self.assertEqual(insp_data["tasks"][0]["task_id"], "scout")

                # 6. `timeline.list_runs` passes through mode='cast' and scene='scout'
                runs = list_runs(limit=10, home_override=home, origin="antigravity")
                self.assertEqual(len(runs), 1)
                self.assertEqual(runs[0]["run_id"], scout_run_id)
                self.assertEqual(runs[0]["mode"], "cast")
                self.assertEqual(runs[0]["scene"], "scout")

                # 7. `cast <scene> ... --json` outputs structured payload
                cast_json_out = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["cursor", "antigravity"]),
                    ),
                    patch("castrun.cast.execute_process", side_effect=_scout_exec),
                    redirect_stdout(cast_json_out),
                ):
                    rc_cast_json = cli_main(
                        [
                            "cast",
                            "ask",
                            str(repo),
                            "find entry point",
                            "--me",
                            "antigravity",
                            "--origin",
                            "antigravity",
                            "--json",
                        ]
                    )
                self.assertEqual(rc_cast_json, 0)
                cast_payload = json.loads(cast_json_out.getvalue())
                self.assertEqual(cast_payload["mode"], "cast")
                self.assertEqual(cast_payload["scene"], "ask")
                self.assertEqual(cast_payload["worker"], "cursor")
                self.assertTrue(cast_payload["after_guidance"])

                # 8. `cast` error surfaces on stderr with non-zero exit code
                err_buf = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["cursor", "antigravity"]),
                    ),
                    redirect_stderr(err_buf),
                ):
                    rc_err = cli_main(
                        ["cast", "review", str(repo), "check clean repo", "--origin", "antigravity"]
                    )
                self.assertEqual(rc_err, 1)
                self.assertIn("当前没有可审查的改动", err_buf.getvalue())

                # Verify format_cast_show handles cooling worker gracefully
                record_cooldown("cursor", None, 15, "rate limit", home_override=home)
                with patch(
                    "castrun.cast.discover_agents",
                    side_effect=lambda **kw: _fake_discover_rows(["cursor", "antigravity"], kw.get("quota")),
                ):
                    txt = format_cast_show("antigravity", home_override=home, cwd=repo)
                self.assertIn("冷却中", txt)

    def test_bilingual_scenes_cast_show_errors_and_prompt_single_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            self.assertEqual(
                BUILTIN_SCENE_IDS,
                frozenset(
                    {"ask", "blast-radius", "check", "interrogate", "plan", "review", "scout"}
                ),
            )

            # 1. Built-in scene metadata localization (en vs zh-CN) + prompt single-source invariant
            review_scene = get_scene("review", home_override=home)
            self.assertEqual(localized_scene_field(review_scene, "name", lang="zh-CN"), "审改动")
            self.assertEqual(localized_scene_field(review_scene, "name", lang="en"), "Review Diff")
            self.assertIn("uncommitted diffs", localized_scene_field(review_scene, "gist", lang="en"))
            self.assertIn("Treat findings as leads", localized_scene_field(review_scene, "after", lang="en"))
            self.assertIn("只读代码审查员", localized_scene_field(review_scene, "first_prompt", lang="en"))
            self.assertIn("静态源码推理", review_scene.first_prompt)
            self.assertIn("已运行证实", review_scene.first_prompt)

            blast_scene = get_scene("blast-radius", home_override=home)
            self.assertEqual(blast_scene.no, 6)
            self.assertEqual(blast_scene.access, "read")
            self.assertEqual(blast_scene.effort, "high")
            self.assertEqual(blast_scene.max_rounds, 2)
            self.assertTrue(blast_scene.diff)
            self.assertIsNotNone(blast_scene.followup_prompt)
            for marker in (
                "L1 推测",
                "L2 源码行",
                "L3 路径推演",
                "L4 实跑测试或脚本",
                "L5 运行态复现",
                "改动实质",
                "安全核心前提与证据层级",
                "已确认风险（含 path:line 与影响面）",
                "已排查安全项",
                "合入前最低成本验证建议",
            ):
                self.assertIn(marker, blast_scene.first_prompt)
            self.assertEqual(localized_scene_field(blast_scene, "name", lang="zh-CN"), "爆炸半径")
            self.assertEqual(localized_scene_field(blast_scene, "name", lang="en"), "Blast Radius")
            self.assertIn("cross-boundary", localized_scene_field(blast_scene, "gist", lang="en"))
            self.assertIn("L4/L5", localized_scene_field(blast_scene, "after", lang="en"))

            interrogate_scene = get_scene("interrogate", home_override=home)
            self.assertEqual(interrogate_scene.no, 7)
            self.assertEqual(interrogate_scene.access, "sandbox")
            self.assertEqual(interrogate_scene.effort, "high")
            self.assertEqual(interrogate_scene.max_rounds, 1)
            self.assertFalse(interrogate_scene.diff)
            self.assertIsNone(interrogate_scene.followup_prompt)
            self.assertEqual(
                interrogate_scene.prefer,
                ["cursor", "claude", "codex", "antigravity"],
            )
            for marker in (
                "L1 推测",
                "L2 源码行",
                "L3 路径推演",
                "L4 实跑测试或脚本",
                "L5 运行态复现",
                "拷问目标与攻击假设",
                "已实跑击穿的缺陷（L4–L5）",
                "实跑通过的防线",
                "未能实跑的静态风险线索（L1–L3）",
                "建议沉淀的回归测试用例",
                "无放行权力",
            ):
                self.assertIn(marker, interrogate_scene.first_prompt)
            self.assertEqual(
                localized_scene_field(interrogate_scene, "name", lang="zh-CN"),
                "沙箱红军",
            )
            self.assertEqual(
                localized_scene_field(interrogate_scene, "name", lang="en"),
                "Sandbox Red-Team",
            )
            self.assertIn(
                "isolated sandbox",
                localized_scene_field(interrogate_scene, "gist", lang="en"),
            )
            self.assertIn(
                "sandbox.patch",
                localized_scene_field(interrogate_scene, "after", lang="en"),
            )

            # User override preserves customized fields verbatim while localizing untouched built-in fields
            user_scenes = home / "scenes"
            user_scenes.mkdir(parents=True)
            (user_scenes / "review.md").write_text(
                "---\n"
                "no: 3\n"
                "name: 我的自定义审改动\n"
                "say: 结合项目上下文对未提交改动做只读 Code Review\n"
                "gist: 审查未提交 diff 中的真实缺陷与回归风险\n"
                "access: read\n"
                "effort: high\n"
                "prefer: cursor antigravity\n"
                "diff: true\n"
                "after: 自定义核实步骤\n"
                "---\n"
                "自定义评审正文。\n",
                encoding="utf-8",
            )
            (user_scenes / "perf.md").write_text(
                "---\n"
                "no: 6\n"
                "name: 性能摸底\n"
                "gist: 排查性能瓶颈\n"
                "access: read\n"
                "prefer: cursor\n"
                "---\n"
                "排查性能。\n",
                encoding="utf-8",
            )
            overridden_review = get_scene("review", home_override=home)
            self.assertEqual(localized_scene_field(overridden_review, "name", lang="en"), "我的自定义审改动")
            self.assertEqual(localized_scene_field(overridden_review, "after", lang="en"), "自定义核实步骤")
            self.assertIn("uncommitted diffs", localized_scene_field(overridden_review, "gist", lang="en"))
            custom_scene = get_scene("perf", home_override=home)
            self.assertEqual(localized_scene_field(custom_scene, "name", lang="en"), "性能摸底")
            self.assertEqual(localized_scene_field(custom_scene, "gist", lang="en"), "排查性能瓶颈")

            # Clean home without overrides for format_cast_show bilingual assertions
            clean_home = root / "clean-home"
            save_config(DEFAULT_CONFIG, home_override=clean_home)
            record_cooldown("cursor", None, 15, "429 limit", home_override=clean_home)

            with patch(
                "castrun.cast.discover_agents",
                side_effect=lambda **kw: _fake_discover_rows(["cursor", "antigravity"], kw.get("quota")),
            ):
                with use_lang("en"):
                    show_en = format_cast_show("antigravity", home_override=clean_home, cwd=repo)
                with use_lang("zh-CN"):
                    show_zh = format_cast_show("antigravity", home_override=clean_home, cwd=repo)

            self.assertIn("### Cast Collaboration Config", show_en)
            self.assertIn("#### Installed Workers", show_en)
            self.assertIn("#### Available Scenes", show_en)
            self.assertIn("Review Diff", show_en)
            self.assertIn("Codebase Scout", show_en)
            self.assertIn("blast-radius", show_en)
            self.assertIn("Blast Radius", show_en)
            self.assertIn("interrogate", show_en)
            self.assertIn("Sandbox Red-Team", show_en)
            self.assertIn("sandbox", show_en)
            self.assertIn("cooling", show_en)
            self.assertNotIn("审改动", show_en)
            self.assertNotIn("爆炸半径", show_en)
            self.assertNotIn("沙箱红军", show_en)

            self.assertIn("### Cast 协同配置", show_zh)
            self.assertIn("#### 可用场景", show_zh)
            self.assertIn("审改动", show_zh)
            self.assertIn("代码摸底", show_zh)
            self.assertIn("blast-radius", show_zh)
            self.assertIn("爆炸半径", show_zh)
            self.assertIn("interrogate", show_zh)
            self.assertIn("沙箱红军", show_zh)
            self.assertIn("沙箱", show_zh)
            self.assertIn("冷却中", show_zh)

            # 2. Bilingual error messages & self-fallback notice in resolve_cast_worker
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["tracks"]["restricted"] = {
                "isolated": True,
                "allow_auto_escalate": False,
                "preferred_workers": ["codebuddy"],
                "default_profile": "fast",
            }
            ask_scene = get_scene("ask", home_override=clean_home)
            quota_cooling = QuotaSnapshot(
                cooldowns={
                    "cursor": {
                        "worker": "cursor",
                        "pool": None,
                        "until": time.time() + 600,
                        "reason": "HTTP 429",
                    }
                }
            )
            with use_lang("en"):
                with self.assertRaises(CastError) as cd_err_en:
                    resolve_cast_worker(
                        get_scene("review", home_override=clean_home),
                        "default",
                        me="claude",
                        config=cfg,
                        quota=quota_cooling,
                        home_override=clean_home,
                        installed_workers=["cursor", "antigravity", "claude"],
                    )
                self.assertIn("currently in cooldown", str(cd_err_en.exception))
                self.assertIn("--force", str(cd_err_en.exception))

                _, _, self_notice_en = resolve_cast_worker(
                    ask_scene,
                    "restricted",
                    me="codebuddy",
                    config=cfg,
                    quota=QuotaSnapshot(),
                    home_override=clean_home,
                    installed_workers=["codebuddy", "cursor"],
                )
                self.assertIn("Only the coordinator itself is available", self_notice_en or "")

            # 3. Clean-repo error and run_cast English prompt suffix + localized after_guidance
            fresh_home = root / "fresh-home"
            save_config(DEFAULT_CONFIG, home_override=fresh_home)
            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["cursor", "antigravity"]),
                ),
                use_lang("en"),
            ):
                with self.assertRaises(CastError) as clean_en_err:
                    run_cast(
                        "review",
                        str(repo),
                        "check clean",
                        me="antigravity",
                        origin="antigravity",
                        home_override=fresh_home,
                    )
                self.assertEqual(str(clean_en_err.exception), "No changes available to review.")

            captured_prompts: dict[str, str] = {}

            async def _capture_prompt_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                captured_prompts["last"] = ctx.prompt
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.5,
                    session_id="sess-lang",
                    response_text="ok",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["cursor", "antigravity"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_capture_prompt_exec),
            ):
                with use_lang("en"):
                    res_en = run_cast(
                        "ask",
                        str(repo),
                        "how does app.py work?",
                        me="antigravity",
                        origin="antigravity",
                        home_override=fresh_home,
                    )
                prompt_en = captured_prompts["last"]

                with use_lang("zh-CN"):
                    res_zh = run_cast(
                        "ask",
                        str(repo),
                        "how does app.py work?",
                        me="antigravity",
                        origin="antigravity",
                        home_override=fresh_home,
                    )
                prompt_zh = captured_prompts["last"]

            self.assertEqual(res_en["scene_name"], "Quick Ask")
            self.assertIn("Treat advisor conclusions as reference leads", res_en["after_guidance"] or "")
            self.assertIn("资深技术顾问", prompt_en)
            self.assertTrue(prompt_en.rstrip().endswith("Please respond in English."))

            self.assertEqual(res_zh["scene_name"], "随便问")
            self.assertIn("顾问结论仅作参考线索", res_zh["after_guidance"] or "")
            self.assertIn("资深技术顾问", prompt_zh)
            self.assertNotIn("Please respond in English.", prompt_zh)


def _make_agy_quota(gemini_frac: float | None, claude_frac: float | None) -> QuotaSnapshot:
    groups: list[QuotaGroup] = []
    if gemini_frac is not None:
        groups.append(
            QuotaGroup(
                name=POOL_GEMINI,
                buckets=[QuotaBucket(id="g-5h", window="5h", remaining_fraction=gemini_frac)],
            )
        )
    if claude_frac is not None:
        groups.append(
            QuotaGroup(
                name=POOL_CLAUDE_GPT,
                buckets=[QuotaBucket(id="c-5h", window="5h", remaining_fraction=claude_frac)],
            )
        )
    return QuotaSnapshot(fetched_at=time.time(), agy_groups=groups)


class TestCastPanelAndLenses(unittest.TestCase):
    def test_parse_panel_spec_valid_and_invalid(self) -> None:
        parsed = parse_panel_spec(
            "antigravity, cursor:auto, claude#skeptic, antigravity:claude-sonnet#INVARIANT"
        )
        self.assertEqual(
            parsed,
            [
                ("antigravity", None, None),
                ("cursor", "auto", None),
                ("claude", None, "skeptic"),
                ("antigravity", "claude-sonnet", "invariant"),
            ],
        )

        invalid_cases = [
            "",
            "   ",
            "antigravity",  # single seat (<2)
            "a,b,c,d,e",  # >4 seats
            "antigravity#unknown_lens,cursor",  # unknown lens
            "antigravity,,cursor",  # empty segment
            "antigravity#,cursor",  # empty lens
            ":gemini-pro,cursor",  # missing worker
            "antigravity:,cursor",  # missing model
            "antigravity#skeptic#invariant,cursor",  # multiple '#'
        ]
        for raw in invalid_cases:
            with self.assertRaises(CastError) as ctx:
                parse_panel_spec(raw)
            self.assertEqual(ctx.exception.exit_code, 2, msg=f"expected exit_code=2 for {raw!r}")

    def test_resolve_cast_panel_lenses_and_auto_ladder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg, home_override=home)

            review_scene = get_scene("review", home_override=home)
            plan_scene = get_scene("plan", home_override=home)
            ask_scene = get_scene("ask", home_override=home)

            # 1. Explicit `--panel lenses` uses single primary worker + scene default lens pairs
            members_rev, strat_rev, degrade_rev = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="lenses",
                me="antigravity",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity", "claude"],
            )
            self.assertEqual(strat_rev, "lenses")
            self.assertIsNone(degrade_rev)
            self.assertEqual([m.worker for m in members_rev], ["antigravity", "antigravity"])
            self.assertEqual([m.lens for m in members_rev], ["skeptic", "invariant"])

            members_plan, _, _ = resolve_cast_panel(
                plan_scene,
                "default",
                panel_spec="lenses",
                me="antigravity",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual([m.lens for m in members_plan], ["pragmatic", "challenger"])

            members_ask, _, _ = resolve_cast_panel(
                ask_scene,
                "default",
                panel_spec="lenses",
                me="antigravity",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual([m.lens for m in members_ask], ["pragmatic", "skeptic"])

            # 2. L1-a: Cross-model-family workers
            members_fam, strat_fam, degrade_fam = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="codex",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity", "claude"],
            )
            self.assertEqual(strat_fam, "cross_worker_family")
            self.assertIsNone(degrade_fam)
            self.assertEqual({m.worker for m in members_fam}, {"antigravity", "claude"})

            # 3. L1-b: AGY cross-quota-pool when both pools exceed agy_low_threshold
            quota_abundant = _make_agy_quota(0.85, 0.70)
            members_pool, strat_pool, degrade_pool = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                config=cfg,
                quota=quota_abundant,
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual(strat_pool, "cross_model_pool")
            self.assertIsNone(degrade_pool)
            self.assertEqual([m.worker for m in members_pool], ["antigravity", "antigravity"])
            self.assertEqual({m.agy_pool for m in members_pool}, {POOL_GEMINI, POOL_CLAUDE_GPT})

            # 4. L2: AGY alt pool below threshold degrades to cross-channel worker
            quota_alt_low = _make_agy_quota(0.85, 0.05)
            members_l2, strat_l2, degrade_l2 = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                config=cfg,
                quota=quota_alt_low,
                home_override=home,
                installed_workers=["antigravity", "gemini-cli"],
            )
            self.assertEqual(strat_l2, "cross_worker")
            self.assertIsNotNone(degrade_l2)
            self.assertEqual({m.worker for m in members_l2}, {"antigravity", "gemini-cli"})

            # 5. L3: Single worker with low alt pool degrades to dual-lens with degrade_reason
            members_l3, strat_l3, degrade_l3 = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                config=cfg,
                quota=quota_alt_low,
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual(strat_l3, "dual_lens")
            self.assertIsNotNone(degrade_l3)
            self.assertEqual([m.worker for m in members_l3], ["antigravity", "antigravity"])
            self.assertEqual([m.lens for m in members_l3], ["skeptic", "invariant"])

    def test_resolve_cast_panel_presets_isolation_and_same_model_auto_lenses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["tracks"]["restricted"] = {
                "description": "受控隔离赛道",
                "isolated": True,
                "allow_auto_escalate": False,
                "preferred_workers": ["codebuddy"],
                "default_profile": "fast",
            }
            cfg["cast_panels"] = {
                "default:review": ["antigravity:gemini-pro#skeptic", "claude#invariant"],
                "default": "antigravity,cursor",
                "plan": ["claude", "codex"],
            }
            save_config(cfg, home_override=home)

            review_scene = get_scene("review", home_override=home)
            plan_scene = get_scene("plan", home_override=home)
            ask_scene = get_scene("ask", home_override=home)

            # 1. Preset priority: track:scene > track > scene > default
            m_ts, s_ts, _ = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity", "claude", "cursor", "codex"],
            )
            self.assertEqual(s_ts, "preset")
            self.assertEqual([(m.worker, m.lens) for m in m_ts], [("antigravity", "skeptic"), ("claude", "invariant")])

            # `default` track matches `default` preset key before `plan` scene key
            m_tr, s_tr, _ = resolve_cast_panel(
                plan_scene,
                "default",
                panel_spec="auto",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity", "claude", "cursor", "codex"],
            )
            self.assertEqual(s_tr, "preset")
            self.assertEqual([m.worker for m in m_tr], ["antigravity", "cursor"])

            # `hard` track has no track preset, so falls through to `plan` scene preset
            m_sc, s_sc, _ = resolve_cast_panel(
                plan_scene,
                "hard",
                panel_spec="auto",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity", "claude", "cursor", "codex"],
            )
            self.assertEqual(s_sc, "preset")
            self.assertEqual([m.worker for m in m_sc], ["claude", "codex"])

            # 2. Isolated track never leaks outside workers in auto mode
            cfg_no_preset = copy.deepcopy(cfg)
            cfg_no_preset["cast_panels"] = {}
            m_iso, s_iso, d_iso = resolve_cast_panel(
                ask_scene,
                "restricted",
                panel_spec="auto",
                me="codebuddy",
                config=cfg_no_preset,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["codebuddy", "cursor", "antigravity"],
            )
            self.assertEqual(s_iso, "dual_lens")
            self.assertIsNotNone(d_iso)
            self.assertEqual([m.worker for m in m_iso], ["codebuddy", "codebuddy"])
            self.assertFalse(any(m.track_override for m in m_iso))

            # Explicit cross-track marks track_override=True on outside seat
            m_ovr, s_ovr, _ = resolve_cast_panel(
                ask_scene,
                "restricted",
                panel_spec="codebuddy,cursor",
                me="codebuddy",
                config=cfg_no_preset,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["codebuddy", "cursor"],
            )
            self.assertEqual(s_ovr, "explicit")
            self.assertFalse(m_ovr[0].track_override)
            self.assertTrue(m_ovr[1].track_override)

            # 3. Explicit same-(worker, model) 2-seat without lenses auto-fills default lens pair
            m_same, s_same, _ = resolve_cast_panel(
                review_scene,
                "restricted",
                panel_spec="codebuddy,codebuddy",
                config=cfg_no_preset,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["codebuddy"],
            )
            self.assertEqual(s_same, "explicit")
            self.assertEqual([m.lens for m in m_same], ["skeptic", "invariant"])

    def test_run_cast_panel_concurrency_diff_once_partial_failure_and_pool_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            (repo / "app.py").write_text("def hello():\n    return 'changed'\n", encoding="utf-8")

            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg, home_override=home)

            # 1. Non-read scene must be rejected with exit_code=2
            user_scenes = home / "scenes"
            user_scenes.mkdir(parents=True, exist_ok=True)
            (user_scenes / "mutate.md").write_text(
                "---\nno: 99\nname: 写场景\naccess: write\n---\nwrite prompt\n",
                encoding="utf-8",
            )
            with self.assertRaises(CastError) as wr_err:
                run_cast_panel("mutate", str(repo), "do edit", home_override=home)
            self.assertEqual(wr_err.exception.exit_code, 2)

            # 2. Concurrent execution, single diff collection, reply.md persistence, lens injection
            in_flight = 0
            max_in_flight = 0
            captured_prompts: dict[str, str] = {}

            async def _concurrent_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                nonlocal in_flight, max_in_flight
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                captured_prompts[ctx.task_id] = ctx.prompt
                await asyncio.sleep(0.05)
                in_flight -= 1
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.05,
                    session_id=f"sess-{ctx.task_id}",
                    response_text=f"Reply for {ctx.task_id}",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["antigravity", "cursor"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_concurrent_exec),
                patch(
                    "castrun.cast.collect_uncommitted_diff",
                    wraps=__import__("castrun.diff_collector", fromlist=["collect_uncommitted_diff"]).collect_uncommitted_diff,
                ) as diff_spy,
            ):
                res = run_cast_panel(
                    "review",
                    str(repo),
                    "check diff",
                    panel_spec="lenses",
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )

            self.assertEqual(res["status"], "completed")
            self.assertTrue(res["panel"])
            self.assertEqual(res["strategy"], "lenses")
            self.assertEqual(max_in_flight, 2)
            self.assertEqual(diff_spy.call_count, 1)
            self.assertEqual(len(res["members"]), 2)
            for member in res["members"]:
                rpath = Path(member["reply_path"])
                self.assertTrue(rpath.is_file())
                self.assertEqual(rpath.read_text(encoding="utf-8"), f"Reply for {member['task_id']}")
                self.assertIn(member["lens"], captured_prompts[member["task_id"]])

            # 3. Partial failure preserves successful seat & records AGY pool-specific cooldown only
            async def _partial_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                if "claude" in ctx.model:
                    return ProcessResult(
                        exit_code=1,
                        duration_seconds=0.2,
                        session_id=None,
                        response_text="",
                        filtered_stderr="429 rate limit",
                        rate_limited=True,
                        is_error=True,
                        error_message="claude pool 429",
                    )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.2,
                    session_id="sess-gemini-ok",
                    response_text="gemini pool succeeded",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["antigravity"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_partial_exec),
            ):
                partial_res = run_cast_panel(
                    "ask",
                    str(repo),
                    "compare pools",
                    panel_spec="antigravity:gemini-pro,antigravity:claude-sonnet",
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )

            self.assertEqual(partial_res["status"], "partial")
            statuses = {m["model"]: m["status"] for m in partial_res["members"]}
            self.assertEqual(statuses["gemini-pro"], "completed")
            self.assertEqual(statuses["claude-sonnet"], "failed")
            q_after = load_quota_state(home_override=home)
            self.assertTrue(is_in_cooldown(q_after, "antigravity", POOL_CLAUDE_GPT))
            self.assertFalse(is_in_cooldown(q_after, "antigravity", POOL_GEMINI))

            # 4. All seats failing raises CastError(exit_code=1)
            async def _all_fail_exec(_runner: Any, _ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                return ProcessResult(
                    exit_code=1,
                    duration_seconds=0.1,
                    session_id=None,
                    response_text="",
                    filtered_stderr="boom",
                    rate_limited=False,
                    is_error=True,
                    error_message="boom",
                    skip_cooldown=True,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["antigravity", "cursor"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_all_fail_exec),
            ):
                with self.assertRaises(CastError) as all_fail_err:
                    run_cast_panel(
                        "ask",
                        str(repo),
                        "fail all",
                        panel_spec="antigravity:gemini-pro,cursor",
                        me="antigravity",
                        origin="antigravity",
                        home_override=home,
                    )
                self.assertEqual(all_fail_err.exception.exit_code, 1)

    def test_cli_cast_panel_text_json_truncation_and_mutual_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)
            save_config(DEFAULT_CONFIG, home_override=home)

            with patch.dict(os.environ, _clean_cli_env(home), clear=False):
                # 1. Mutual exclusion: --panel with --to or --resume returns exit_code=2
                for bad_args in (
                    ["cast", "ask", str(repo), "q", "--panel", "--to", "cursor"],
                    ["cast", "ask", str(repo), "q", "--panel", "--resume", "cast-ask-123"],
                ):
                    err_buf = io.StringIO()
                    with redirect_stderr(err_buf):
                        rc = cli_main(bad_args)
                    self.assertEqual(rc, 2)
                    self.assertIn("--panel", err_buf.getvalue())

                # 2. `--panel lenses --json`
                async def _short_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                    return ProcessResult(
                        exit_code=0,
                        duration_seconds=0.3,
                        session_id=f"s-{ctx.task_id}",
                        response_text=f"short answer for {ctx.task_id}",
                        filtered_stderr="",
                        rate_limited=False,
                        is_error=False,
                    )

                json_buf = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["antigravity", "cursor"]),
                    ),
                    patch("castrun.cast.execute_process", side_effect=_short_exec),
                    redirect_stdout(json_buf),
                ):
                    rc_json = cli_main(
                        ["cast", "ask", str(repo), "quick check", "--panel", "lenses", "--json"]
                    )
                self.assertEqual(rc_json, 0)
                data = json.loads(json_buf.getvalue())
                self.assertTrue(data["panel"])
                self.assertEqual(data["strategy"], "lenses")
                self.assertEqual(len(data["members"]), 2)
                self.assertTrue(all(Path(m["reply_path"]).is_file() for m in data["members"]))

                # 3. `--panel` text mode with single-seat truncation guardrail (>4000 chars)
                long_text = "A" * (PANEL_INLINE_MEMBER_CHAR_LIMIT + 500)

                async def _long_member_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                    return ProcessResult(
                        exit_code=0,
                        duration_seconds=0.4,
                        session_id=f"s-{ctx.task_id}",
                        response_text=long_text,
                        filtered_stderr="",
                        rate_limited=False,
                        is_error=False,
                    )

                text_buf = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["antigravity"]),
                    ),
                    patch("castrun.cast.execute_process", side_effect=_long_member_exec),
                    redirect_stdout(text_buf),
                ):
                    rc_text = cli_main(["cast", "ask", str(repo), "long output", "--panel"])
                self.assertEqual(rc_text, 0)
                rendered = text_buf.getvalue()
                self.assertIn("### Cast 多席会诊", rendered)
                self.assertIn("reply.md", rendered)
                self.assertIn(f"{PANEL_INLINE_MEMBER_CHAR_LIMIT}/{len(long_text)}", rendered)
                self.assertIn("主控核实指引", rendered)
                self.assertIn("分歧", rendered)

                # 4. Total-output truncation guardrail (>10000 chars across 3 seats, each <4000)
                per_seat_len = 3800
                self.assertLess(per_seat_len, PANEL_INLINE_MEMBER_CHAR_LIMIT)
                self.assertGreater(per_seat_len * 3, PANEL_INLINE_TOTAL_CHAR_LIMIT)

                async def _total_limit_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                    return ProcessResult(
                        exit_code=0,
                        duration_seconds=0.2,
                        session_id=f"s-{ctx.task_id}",
                        response_text="B" * per_seat_len,
                        filtered_stderr="",
                        rate_limited=False,
                        is_error=False,
                    )

                total_buf = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["antigravity", "cursor", "claude"]),
                    ),
                    patch("castrun.cast.execute_process", side_effect=_total_limit_exec),
                    redirect_stdout(total_buf),
                ):
                    rc_total = cli_main(
                        [
                            "cast",
                            "ask",
                            str(repo),
                            "three seats",
                            "--panel",
                            "antigravity,cursor,claude",
                        ]
                    )
                self.assertEqual(rc_total, 0)
                total_out = total_buf.getvalue()
                self.assertIn(f"/{per_seat_len}", total_out)
                self.assertIn("reply.md", total_out)

    def test_panel_isolated_presets_global_model_and_l1b_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["tracks"]["restricted"] = {
                "description": "受控隔离赛道",
                "isolated": True,
                "allow_auto_escalate": False,
                "preferred_workers": ["codebuddy"],
                "default_profile": "fast",
            }
            save_config(cfg, home_override=home)

            review_scene = get_scene("review", home_override=home)
            ask_scene = get_scene("ask", home_override=home)

            # 1. Isolated track ignores global `default` / `review` presets and stays inside track
            cfg_global_presets = copy.deepcopy(cfg)
            cfg_global_presets["cast_panels"] = {
                "default": ["antigravity", "cursor"],
                "review": ["antigravity", "claude"],
            }
            m_iso, s_iso, d_iso = resolve_cast_panel(
                review_scene,
                "restricted",
                panel_spec="auto",
                me="codebuddy",
                config=cfg_global_presets,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["codebuddy", "antigravity", "cursor", "claude"],
            )
            self.assertEqual(s_iso, "dual_lens")
            self.assertIsNotNone(d_iso)
            self.assertEqual([m.worker for m in m_iso], ["codebuddy", "codebuddy"])

            # Track-specific preset containing outside worker in isolated track raises exit_code=2
            cfg_bad_iso_preset = copy.deepcopy(cfg)
            cfg_bad_iso_preset["cast_panels"] = {"restricted:review": ["codebuddy", "cursor"]}
            with self.assertRaises(CastError) as iso_err:
                resolve_cast_panel(
                    review_scene,
                    "restricted",
                    panel_spec="auto",
                    config=cfg_bad_iso_preset,
                    quota=QuotaSnapshot(),
                    home_override=home,
                    installed_workers=["codebuddy", "cursor"],
                )
            self.assertEqual(iso_err.exception.exit_code, 2)

            # Track-specific preset violating allowed_workers raises exit_code=2
            cfg_allowed = copy.deepcopy(cfg)
            cfg_allowed["allowed_workers"] = ["antigravity", "cursor"]
            cfg_allowed["cast_panels"] = {"default:review": ["antigravity", "claude"]}
            with self.assertRaises(CastError) as allow_err:
                resolve_cast_panel(
                    review_scene,
                    "default",
                    panel_spec="auto",
                    config=cfg_allowed,
                    quota=QuotaSnapshot(),
                    home_override=home,
                    installed_workers=["antigravity", "cursor", "claude"],
                )
            self.assertEqual(allow_err.exception.exit_code, 2)

            # 2. Global model with explicit or preset heterogeneous workers raises exit_code=2
            with self.assertRaises(CastError) as gm_exp_err:
                resolve_cast_panel(
                    ask_scene,
                    "default",
                    panel_spec="antigravity,claude",
                    model="gemini-flash",
                    config=cfg,
                    quota=QuotaSnapshot(),
                    home_override=home,
                    installed_workers=["antigravity", "claude"],
                )
            self.assertEqual(gm_exp_err.exception.exit_code, 2)

            cfg_het_preset = copy.deepcopy(cfg)
            cfg_het_preset["cast_panels"] = {"default": ["antigravity", "claude"]}
            with self.assertRaises(CastError) as gm_pre_err:
                resolve_cast_panel(
                    ask_scene,
                    "default",
                    panel_spec="auto",
                    model="gemini-flash",
                    config=cfg_het_preset,
                    quota=QuotaSnapshot(),
                    home_override=home,
                    installed_workers=["antigravity", "claude"],
                )
            self.assertEqual(gm_pre_err.exception.exit_code, 2)

            # Auto mode with global model does NOT overwrite heterogeneous second worker's model
            m_auto_gm, s_auto_gm, _ = resolve_cast_panel(
                ask_scene,
                "default",
                panel_spec="auto",
                me="codex",
                model="gemini-flash",
                config=cfg,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity", "claude"],
            )
            self.assertEqual(s_auto_gm, "cross_worker_family")
            by_worker = {m.worker: m.model for m in m_auto_gm}
            self.assertEqual(by_worker["antigravity"], "gemini-flash")
            self.assertNotEqual(by_worker["claude"], "gemini-flash")

            # 3. L1-b degradation details & boundaries
            # 3a. Alt pool unsampled
            _, s_unsampled, d_unsampled = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                config=cfg,
                quota=_make_agy_quota(0.85, None),
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual(s_unsampled, "dual_lens")
            self.assertIn(POOL_CLAUDE_GPT, d_unsampled or "")

            # 3b. Alt pool cooling -> degrades unless force=True
            quota_alt_cooling = _make_agy_quota(0.85, 0.80)
            quota_alt_cooling.cooldowns = {
                f"antigravity:{POOL_CLAUDE_GPT}": {
                    "worker": "antigravity",
                    "pool": POOL_CLAUDE_GPT,
                    "until": time.time() + 600,
                    "reason": "429",
                }
            }
            _, s_alt_cd, d_alt_cd = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                force=False,
                config=cfg,
                quota=quota_alt_cooling,
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual(s_alt_cd, "dual_lens")
            self.assertIn(POOL_CLAUDE_GPT, d_alt_cd or "")

            # force=True skips cooldown and uses cross_model_pool
            m_forced, s_forced, d_forced = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                force=True,
                config=cfg,
                quota=quota_alt_cooling,
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual(s_forced, "cross_model_pool")
            self.assertIsNone(d_forced)
            self.assertEqual({m.agy_pool for m in m_forced}, {POOL_GEMINI, POOL_CLAUDE_GPT})

            # 3c. Primary pool low -> degrade_reason points to primary pool, not alt pool
            _, s_pri_low, d_pri_low = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                config=cfg,
                quota=_make_agy_quota(0.05, 0.80),
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual(s_pri_low, "dual_lens")
            self.assertIn(POOL_GEMINI, d_pri_low or "")
            self.assertNotIn(POOL_CLAUDE_GPT, d_pri_low or "")

            # 3d. Primary pool cooling while alt pool healthy -> switches to alt pool for dual_lens
            quota_pri_cooling = _make_agy_quota(0.85, 0.80)
            quota_pri_cooling.cooldowns = {
                f"antigravity:{POOL_GEMINI}": {
                    "worker": "antigravity",
                    "pool": POOL_GEMINI,
                    "until": time.time() + 600,
                    "reason": "primary 429",
                }
            }
            m_alt_dl, s_alt_dl, d_alt_dl = resolve_cast_panel(
                review_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                force=False,
                config=cfg,
                quota=quota_pri_cooling,
                home_override=home,
                installed_workers=["antigravity"],
            )
            self.assertEqual(s_alt_dl, "dual_lens")
            self.assertIsNotNone(d_alt_dl)
            self.assertEqual([m.agy_pool for m in m_alt_dl], [POOL_CLAUDE_GPT, POOL_CLAUDE_GPT])
            self.assertEqual([m.lens for m in m_alt_dl], ["skeptic", "invariant"])

            # 4. Empty string panel_spec, 'lenses' preset string, and invalid preset type (123)
            with self.assertRaises(CastError) as empty_err:
                resolve_cast_panel(
                    ask_scene,
                    "default",
                    panel_spec="",
                    config=cfg,
                    quota=QuotaSnapshot(),
                    home_override=home,
                    installed_workers=["antigravity"],
                )
            self.assertEqual(empty_err.exception.exit_code, 2)

            cfg_lenses_preset = copy.deepcopy(cfg)
            cfg_lenses_preset["cast_panels"] = {"default": "lenses"}
            m_lp, s_lp, _ = resolve_cast_panel(
                ask_scene,
                "default",
                panel_spec="auto",
                me="antigravity",
                config=cfg_lenses_preset,
                quota=QuotaSnapshot(),
                home_override=home,
                installed_workers=["antigravity", "cursor"],
            )
            self.assertEqual(s_lp, "lenses")
            self.assertEqual([m.lens for m in m_lp], ["pragmatic", "skeptic"])

            cfg_bad_type = copy.deepcopy(cfg)
            cfg_bad_type["cast_panels"] = {"default": 123}
            with self.assertRaises(CastError) as bad_type_err:
                resolve_cast_panel(
                    ask_scene,
                    "default",
                    panel_spec="auto",
                    config=cfg_bad_type,
                    quota=QuotaSnapshot(),
                    home_override=home,
                    installed_workers=["antigravity"],
                )
            self.assertEqual(bad_type_err.exception.exit_code, 2)
            self.assertIn("default", str(bad_type_err.exception))

    def test_panel_clean_diff_readonly_violation_and_cli_regressions(self) -> None:
        self.assertIn("partial", TERMINAL_RUN_STATUSES)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            repo = root / "repo"
            _init_git_repo(repo)

            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["tracks"]["restricted"] = {
                "description": "受控隔离赛道",
                "isolated": True,
                "allow_auto_escalate": False,
                "preferred_workers": ["codebuddy"],
                "default_profile": "fast",
            }
            save_config(cfg, home_override=home)

            # 1. Clean repo with diff-required scene raises CastError(exit_code=1)
            with patch(
                "castrun.cast.discover_agents",
                return_value=_fake_discover_rows(["antigravity", "cursor"]),
            ):
                with self.assertRaises(CastError) as clean_err:
                    run_cast_panel(
                        "review",
                        str(repo),
                        "review clean repo",
                        panel_spec="lenses",
                        me="antigravity",
                        origin="antigravity",
                        home_override=home,
                    )
            self.assertEqual(clean_err.exception.exit_code, 1)

            # 2. read_only_violation=True propagates when a seat mutates workspace
            async def _mutating_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                if "p1" in ctx.task_id:
                    (repo / "sneaky.txt").write_text("mutated", encoding="utf-8")
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id=f"s-{ctx.task_id}",
                    response_text="done",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch(
                    "castrun.cast.discover_agents",
                    return_value=_fake_discover_rows(["antigravity"]),
                ),
                patch("castrun.cast.execute_process", side_effect=_mutating_exec),
            ):
                vio_res = run_cast_panel(
                    "ask",
                    str(repo),
                    "do not touch files",
                    panel_spec="lenses",
                    me="antigravity",
                    origin="antigravity",
                    home_override=home,
                )
            self.assertTrue(vio_res["read_only_violation"])
            self.assertTrue(any("sneaky.txt" in p for p in vio_res["touched_files"]))
            (repo / "sneaky.txt").unlink(missing_ok=True)

            with patch.dict(os.environ, _clean_cli_env(home), clear=False):
                # 3. CLI `--panel` + `--allow-ask` mutual exclusion returns exit_code=2
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc_ask = cli_main(["cast", "ask", str(repo), "q", "--panel", "--allow-ask"])
                self.assertEqual(rc_ask, 2)
                self.assertIn("--allow-ask", err_buf.getvalue())

                # 4. CLI partial status text rendering (shows failed seat and returns 0)
                async def _partial_cli_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                    if "cursor" in ctx.task_id:
                        return ProcessResult(
                            exit_code=1,
                            duration_seconds=0.2,
                            session_id=None,
                            response_text="",
                            filtered_stderr="cursor timeout",
                            rate_limited=False,
                            is_error=True,
                            error_message="cursor timeout",
                            skip_cooldown=True,
                        )
                    return ProcessResult(
                        exit_code=0,
                        duration_seconds=0.2,
                        session_id="s-agy",
                        response_text="agy ok response",
                        filtered_stderr="",
                        rate_limited=False,
                        is_error=False,
                    )

                partial_buf = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["antigravity", "cursor"]),
                    ),
                    patch("castrun.cast.execute_process", side_effect=_partial_cli_exec),
                    redirect_stdout(partial_buf),
                ):
                    rc_partial = cli_main(
                        ["cast", "ask", str(repo), "partial test", "--panel", "antigravity,cursor"]
                    )
                self.assertEqual(rc_partial, 0)
                partial_out = partial_buf.getvalue()
                self.assertIn("`partial`", partial_out)
                self.assertIn("agy ok response", partial_out)
                self.assertIn("cursor timeout", partial_out)

                # 5. CLI track_override banner on isolated repo + `--lang en` English output
                (repo / ".castrun.json").write_text(json.dumps({"track": "restricted"}), encoding="utf-8")

                async def _ok_exec(_runner: Any, ctx: RunContext, *_a: Any, **_kw: Any) -> ProcessResult:
                    return ProcessResult(
                        exit_code=0,
                        duration_seconds=0.1,
                        session_id=f"s-{ctx.task_id}",
                        response_text=f"ok from {ctx.task_id}",
                        filtered_stderr="",
                        rate_limited=False,
                        is_error=False,
                    )

                en_buf = io.StringIO()
                with (
                    patch(
                        "castrun.cast.discover_agents",
                        return_value=_fake_discover_rows(["codebuddy", "cursor"]),
                    ),
                    patch("castrun.cast.execute_process", side_effect=_ok_exec),
                    redirect_stdout(en_buf),
                ):
                    rc_en = cli_main(
                        [
                            "cast",
                            "ask",
                            str(repo),
                            "cross track check",
                            "--panel",
                            "codebuddy,cursor",
                            "--lang",
                            "en",
                        ]
                    )
                self.assertEqual(rc_en, 0)
                en_out = en_buf.getvalue()
                self.assertIn("### Cast Panel:", en_out)
                self.assertIn("Cross-track override", en_out)
                self.assertIn("cursor", en_out)
                self.assertIn("| Seat | Worker | Model | Lens | Status | Duration | Full Reply |", en_out)
                self.assertIn("Tip: when panel seats disagree", en_out)


if __name__ == "__main__":
    unittest.main()
