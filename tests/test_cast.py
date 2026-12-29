"""Tests for the lightweight read-only cognitive collaboration engine (`cast`)."""

from __future__ import annotations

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
    _is_isolated_only,
    format_cast_show,
    resolve_cast_worker,
    run_cast,
)
from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.i18n import use_lang
from castrun.models import PlanSpec, QuotaSnapshot, RunManifest, TaskSpec
from castrun.quota import is_in_cooldown, load_quota_state, record_cooldown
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
                frozenset({"ask", "blast-radius", "check", "plan", "review", "scout"}),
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
            self.assertIn("cooling", show_en)
            self.assertNotIn("审改动", show_en)
            self.assertNotIn("爆炸半径", show_en)

            self.assertIn("### Cast 协同配置", show_zh)
            self.assertIn("#### 可用场景", show_zh)
            self.assertIn("审改动", show_zh)
            self.assertIn("代码摸底", show_zh)
            self.assertIn("blast-radius", show_zh)
            self.assertIn("爆炸半径", show_zh)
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


if __name__ == "__main__":
    unittest.main()
