"""Integration tests for worktree management, DAG engine, fallback, and locking."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun import platform_utils
from castrun.config import DEFAULT_CONFIG, init_origin_config, save_config
from castrun.engine import DispatcherEngine, _resolve_npm_registry_env
from castrun.models import PlanSpec, TaskSpec
from castrun.runners.base import ProcessResult
from castrun.security import UnsafePathError, trust_repo_hooks
from castrun.worktree import WorktreeManager, collect_diff_and_audit


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / ".env.local").write_text("SECRET=1\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/app.py"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


class TestWorktreeAndEngine(unittest.TestCase):
    def test_single_direct_vs_concurrent_worktree_upgrade_and_audits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo_w = root / "repo-write"
            repo_r = root / "repo-read"
            _init_git_repo(repo_w)
            _init_git_repo(repo_r)

            ws_file = root / "demo.code-workspace"
            ws_file.write_text(
                json.dumps({"folders": [{"path": str(repo_w)}, {"path": str(repo_r)}]}),
                encoding="utf-8",
            )
            save_config(
                {**DEFAULT_CONFIG, "default_track": "default"},
                home_override=home,
            )
            engine = DispatcherEngine(home_override=home)

            # Single task -> direct mode
            single_plan = PlanSpec(
                run_name="single",
                tasks=[
                    TaskSpec(
                        id="only-one",
                        workspace=str(ws_file),
                        write_repos=["repo-write"],
                        read_repos=["repo-read"],
                        prompt="edit app.py",
                    )
                ],
            )
            with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")):
                _, routes = engine.resolve_plan(single_plan)
            self.assertEqual(routes[0].isolation, "direct")
            self.assertFalse(routes[0].auto_upgraded_worktree)

            # Two concurrent tasks writing same repo -> auto-upgraded to worktree
            parallel_plan = PlanSpec(
                run_name="parallel-conflict",
                tasks=[
                    TaskSpec(
                        id="task-a",
                        workspace=str(ws_file),
                        write_repos=["repo-write"],
                        read_repos=["repo-read"],
                        owned_paths=["src/app.py"],
                        prompt="edit app.py",
                        verify_cmd="python3 -c 'import sys; sys.exit(0)'",
                    ),
                    TaskSpec(
                        id="task-b",
                        workspace=str(ws_file),
                        write_repos=["repo-write"],
                        read_repos=["repo-read"],
                        owned_paths=["src/other.py"],
                        prompt="create other.py",
                    ),
                ],
            )
            with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")):
                _, p_routes = engine.resolve_plan(parallel_plan)
            self.assertTrue(all(r.isolation == "worktree" and r.auto_upgraded_worktree for r in p_routes))

            async def _fake_execute(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                wt_dir = Path(ctx.primary_dir)
                if ctx.task_id == "task-a":
                    # Edit allowed file AND an out-of-bounds file
                    (wt_dir / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
                    (wt_dir / "README_EXTRA.md").write_text("oob\n", encoding="utf-8")
                    # Simulate accidental modification of read-only repo
                    (repo_r / "README_VIOLATION.txt").write_text("oops\n", encoding="utf-8")
                else:
                    (wt_dir / "src" / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id=f"sess-{ctx.task_id}",
                    response_text="Done",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_execute),
            ):
                manifest = engine.run_plan(parallel_plan, run_id="test-run-1")

            self.assertEqual(manifest.status, "completed")
            res_a = manifest.results["task-a"]
            self.assertIn("repo-write", res_a.changed_files)
            self.assertEqual(res_a.out_of_bounds_files.get("repo-write"), ["README_EXTRA.md"])
            self.assertEqual(res_a.read_repo_violations.get("repo-read"), ["README_VIOLATION.txt"])
            self.assertEqual(res_a.verify_exit_code, 0)

            # Merge task-b and cleanup all worktrees
            merges = engine.merge_run("test-run-1", task_ids=["task-b"])
            self.assertTrue(merges[0]["merged"])
            self.assertTrue((repo_w / "src" / "other.py").is_file())
            errors = engine.cleanup_run("test-run-1")
            self.assertEqual(errors, [])

    def test_dag_order_rate_limit_fallback_and_resource_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "app"
            _init_git_repo(repo)
            save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)
            engine = DispatcherEngine(home_override=home)

            plan = PlanSpec(
                run_name="dag-fallback",
                tasks=[
                    TaskSpec(
                        id="step1",
                        workspace=str(repo),
                        worker="cursor",
                        resource_locks=["browser"],
                        prompt="first",
                    ),
                    TaskSpec(
                        id="step2",
                        workspace=str(repo),
                        depends_on=["step1"],
                        resource_locks=["browser"],
                        prompt="second",
                    ),
                ],
            )

            call_log: list[tuple[str, str]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                call_log.append((ctx.task_id, runner.worker_name))
                if ctx.task_id == "step1" and runner.worker_name == "cursor":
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
                if ctx.task_id == "step2":
                    self.assertIn("## 上游", ctx.prompt)
                    self.assertIn("`step1`", ctx.prompt)
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id=f"s-{ctx.task_id}",
                    response_text="OK",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.quota.is_worker_binary_available", return_value=False),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="test-dag")

            self.assertEqual(manifest.status, "completed")
            # step1 failed cursor with rate limit and fell back to antigravity before step2 started
            self.assertEqual(call_log[0], ("step1", "cursor"))
            self.assertEqual(call_log[1], ("step1", "antigravity"))
            self.assertEqual(call_log[2][0], "step2")
            self.assertEqual(manifest.results["step1"].fallback_from, f"cursor:{DEFAULT_CONFIG['models']['cursor']['fast']}")

    def test_non_utf8_git_diff_does_not_fail_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "gbk-repo"
            _init_git_repo(repo)
            docs_dir = repo / "docs"
            docs_dir.mkdir(parents=True, exist_ok=True)
            gbk_file = docs_dir / "index.md"
            gbk_file.write_bytes(b"layout-patterns.md | \xd2\xb3\xc3\xe6\xb2\xbc\xbe\xd6\n")
            subprocess.run(["git", "add", "docs/index.md"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add gbk file"], cwd=str(repo), check=True)

            save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)
            engine = DispatcherEngine(home_override=home)

            plan = PlanSpec(
                run_name="gbk-diff",
                tasks=[
                    TaskSpec(
                        id="gbk-task",
                        workspace=str(repo),
                        prompt="append gbk bytes",
                    )
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                existing = (Path(ctx.primary_dir) / "docs" / "index.md").read_bytes()
                (Path(ctx.primary_dir) / "docs" / "index.md").write_bytes(
                    existing + b"table | \xc3\x28\xb1\xed\xb8\xf1\n"
                )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=1.5,
                    session_id="sess-gbk",
                    response_text="Done",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="test-gbk-diff")

            self.assertEqual(manifest.status, "completed")
            res = manifest.results["gbk-task"]
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.session_id, "sess-gbk")
            self.assertIn("docs/index.md", res.changed_files.get("gbk-repo", []))
            diff_file = engine.store.task_dir("test-gbk-diff", "gbk-task") / "diff.patch"
            diff_text = diff_file.read_text(encoding="utf-8")
            self.assertIn("docs/index.md", diff_text)

    def test_npm_registry_path_rules_protection_under_codebuddy_self_track(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            restricted_repo = root / "restricted" / "biz-web"
            skip_path_repo = root / "restricted-extra" / "portal"
            default_repo = root / "default" / "side-app"
            for r in (restricted_repo, skip_path_repo, default_repo):
                _init_git_repo(r)

            base_cfg = copy.deepcopy(DEFAULT_CONFIG)
            base_cfg["tracks"]["restricted"] = {
                "preferred_workers": ["claude"],
                "allow_auto_escalate": False,
                "default_profile": "fast",
            }
            base_cfg["bootstrap"]["npm_registry"] = "https://registry.example.test/"
            base_cfg["path_rules"] = [
                {"match": f"{root}/restricted/**", "track": "restricted"},
                {"match": f"{root}/default/**", "track": "default"},
            ]
            base_cfg["skip_npm_mirror_paths"] = [f"{root}/restricted-extra/**"]
            save_config(base_cfg, home_override=home)
            init_origin_config("codebuddy", home_override=home)

            # Unit assertions on _resolve_npm_registry_env (allow_auto_escalate=False implies isolated)
            self.assertEqual(_resolve_npm_registry_env("self", [str(restricted_repo)], base_cfg), {})
            self.assertEqual(_resolve_npm_registry_env("restricted", [str(restricted_repo)], base_cfg), {})
            self.assertEqual(_resolve_npm_registry_env("self", [str(skip_path_repo)], base_cfg), {})
            self.assertEqual(
                _resolve_npm_registry_env("self", [str(default_repo)], base_cfg),
                {"npm_config_registry": "https://registry.example.test/"},
            )
            # Explicit isolated=False overrides allow_auto_escalate=False for npm mirror skipping
            unisolated_cfg = copy.deepcopy(base_cfg)
            unisolated_cfg["tracks"]["restricted"]["isolated"] = False
            self.assertEqual(
                _resolve_npm_registry_env("restricted", [str(restricted_repo)], unisolated_cfg),
                {"npm_config_registry": "https://registry.example.test/"},
            )
            self.assertEqual(
                _resolve_npm_registry_env("self", [str(restricted_repo)], unisolated_cfg),
                {"npm_config_registry": "https://registry.example.test/"},
            )
            # Explicit skip_npm_mirror on track and rule
            explicit_cfg = copy.deepcopy(base_cfg)
            explicit_cfg["tracks"]["default"]["skip_npm_mirror"] = True
            self.assertEqual(_resolve_npm_registry_env("default", [str(default_repo)], explicit_cfg), {})
            explicit_cfg["tracks"]["default"]["skip_npm_mirror"] = False
            explicit_cfg["path_rules"] = [{"match": f"{root}/default/**", "track": "default", "skip_npm_mirror": True}]
            self.assertEqual(_resolve_npm_registry_env("default", [str(default_repo)], explicit_cfg), {})
            explicit_cfg["tracks"]["restricted"]["skip_npm_mirror"] = False
            explicit_cfg["path_rules"] = [{"match": f"{root}/restricted/**", "track": "restricted", "skip_npm_mirror": False}]
            self.assertEqual(
                _resolve_npm_registry_env("restricted", [str(restricted_repo)], explicit_cfg),
                {"npm_config_registry": "https://registry.example.test/"},
            )
            self.assertEqual(
                _resolve_npm_registry_env("self", [str(restricted_repo)], explicit_cfg),
                {"npm_config_registry": "https://registry.example.test/"},
            )

            # End-to-end check inside DispatcherEngine(origin="codebuddy")
            engine = DispatcherEngine(home_override=home, origin="codebuddy")
            captured_envs: dict[str, dict[str, str]] = {}

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                captured_envs[ctx.task_id] = dict(ctx.extra_env)
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id=f"sess-{ctx.task_id}",
                    response_text="ok",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            plan = PlanSpec(
                run_name="cb-npm-protect",
                tasks=[
                    TaskSpec(id="t-restricted", workspace=str(restricted_repo), prompt="check restricted"),
                    TaskSpec(id="t-default", workspace=str(default_repo), prompt="check default"),
                ],
            )
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")) as fetch,
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-cb-npm")
                fetch.assert_not_called()

            self.assertEqual(manifest.status, "completed")
            self.assertTrue(all(r.track == "self" and r.worker == "codebuddy" for r in manifest.routes))
            self.assertNotIn("npm_config_registry", captured_envs["t-restricted"])
            self.assertEqual(
                captured_envs["t-default"].get("npm_config_registry"),
                "https://registry.example.test/",
            )

    def test_allow_rate_limit_fallback_config_controls_waterfall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "app"
            _init_git_repo(repo)

            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["tracks"]["no_rl_fb"] = {
                "preferred_workers": ["cursor", "antigravity"],
                "allow_rate_limit_fallback": False,
                "default_profile": "fast",
            }
            cfg["tracks"]["explicit_rl_fb"] = {
                "preferred_workers": ["cursor", "antigravity"],
                "allow_auto_escalate": False,
                "allow_rate_limit_fallback": True,
                "default_profile": "fast",
            }
            save_config(cfg, home_override=home)
            engine = DispatcherEngine(home_override=home, origin="unknown")

            calls: list[tuple[str, str]] = []

            async def _fake_rl(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text("", encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                calls.append((ctx.task_id, runner.worker_name))
                if runner.worker_name == "cursor":
                    return ProcessResult(
                        exit_code=1,
                        duration_seconds=0.1,
                        session_id=None,
                        response_text="",
                        filtered_stderr="429 rate limit",
                        rate_limited=True,
                        is_error=True,
                        error_message="429 rate limit",
                    )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id="sess-fb",
                    response_text="ok",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            # 1) allow_rate_limit_fallback=False stops waterfall
            plan_blocked = PlanSpec(
                run_name="rl-blocked",
                tasks=[
                    TaskSpec(id="t-block", workspace=str(repo), track="no_rl_fb", worker="cursor", prompt="x"),
                ],
            )
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_rl),
            ):
                m_blocked = engine.run_plan(plan_blocked, run_id="run-rl-blocked")
            self.assertEqual(m_blocked.results["t-block"].status, "failed")
            self.assertEqual([w for tid, w in calls if tid == "t-block"], ["cursor"])

            # 2) allow_rate_limit_fallback=True overrides allow_auto_escalate=False and falls back
            plan_allowed = PlanSpec(
                run_name="rl-allowed",
                tasks=[
                    TaskSpec(id="t-allow", workspace=str(repo), track="explicit_rl_fb", worker="cursor", prompt="x"),
                ],
            )
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_rl),
            ):
                m_allowed = engine.run_plan(plan_allowed, run_id="run-rl-allowed")
            self.assertEqual(m_allowed.results["t-allow"].status, "completed")
            self.assertEqual([w for tid, w in calls if tid == "t-allow"], ["cursor", "antigravity"])

    def test_resume_escalate_in_codebuddy_self_track_upgrades_in_place_to_strong(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "app"
            _init_git_repo(repo)

            save_config(copy.deepcopy(DEFAULT_CONFIG), home_override=home)
            init_origin_config("codebuddy", home_override=home)
            engine = DispatcherEngine(home_override=home, origin="codebuddy")

            recorded: list[dict[str, object]] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                recorded.append(
                    {
                        "worker": runner.worker_name,
                        "model": ctx.model,
                        "context_window": ctx.context_window,
                        "effort": ctx.effort,
                        "resume_session_id": resume_session_id,
                    }
                )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id=resume_session_id or "cb-sess-1",
                    response_text="done",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            plan = PlanSpec(
                run_name="cb-self-esc",
                tasks=[TaskSpec(id="t1", workspace=str(repo), prompt="initial task")],
            )
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")) as fetch,
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                m = engine.run_plan(plan, run_id="run-cb-esc")
                self.assertEqual(m.status, "completed")
                res = engine.resume_task("run-cb-esc", "t1", "fix edge case", escalate=True)
                fetch.assert_not_called()

            self.assertEqual(res.status, "completed")
            self.assertEqual(len(recorded), 2)
            # Initial run: codebuddy fast
            self.assertEqual(recorded[0]["worker"], "codebuddy")
            self.assertEqual(recorded[0]["model"], DEFAULT_CONFIG["models"]["codebuddy"]["fast"])
            self.assertEqual(recorded[0]["context_window"], "600k")
            self.assertIsNone(recorded[0]["effort"])
            # Escalated resume: same codebuddy worker upgraded to strong (1m / max) with a fresh session
            self.assertEqual(recorded[1]["worker"], "codebuddy")
            self.assertEqual(recorded[1]["model"], DEFAULT_CONFIG["models"]["codebuddy"]["strong"])
            self.assertEqual(recorded[1]["context_window"], "1m")
            self.assertEqual(recorded[1]["effort"], "max")
            self.assertIsNone(recorded[1]["resume_session_id"])

    def test_bootstrap_worktree_auto_cow_monorepo_and_cow_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root / "src-monorepo"
            dst = root / "dst-wt"
            src.mkdir()
            dst.mkdir()

            # Root + monorepo workspaces + fallback apps/ + ignored workspace
            (src / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
            (dst / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
            (src / "pnpm-workspace.yaml").write_text(
                "packages:\n  - 'packages/*'\n  - '!packages/ignored'\n",
                encoding="utf-8",
            )
            (dst / "pnpm-workspace.yaml").write_text(
                "packages:\n  - 'packages/*'\n  - '!packages/ignored'\n",
                encoding="utf-8",
            )
            (src / ".castrun.json").write_text(
                json.dumps({"cow_dirs": [".turbo", "build/cache"]}),
                encoding="utf-8",
            )

            for rel in (
                "node_modules",
                "packages/web/node_modules",
                "packages/ignored/node_modules",
                "apps/admin/node_modules",
                ".turbo",
                "build/cache",
            ):
                d = src / rel
                d.mkdir(parents=True)
                (d / "marker.txt").write_text(rel, encoding="utf-8")

            # Worktree contains workspace package dirs (tracked files), without node_modules yet
            (dst / "packages" / "web").mkdir(parents=True)
            (dst / "packages" / "ignored").mkdir(parents=True)
            (dst / "apps" / "admin").mkdir(parents=True)

            # Python .venv exists too and must NEVER be cloned
            (src / ".venv" / "bin").mkdir(parents=True)
            (dst / "pyproject.toml").write_text("[project]\nname='sample-app'\n", encoding="utf-8")

            cloned_pairs: list[tuple[Path, Path]] = []

            def _fake_clone(s: Path | str, d: Path | str) -> tuple[bool, str]:
                s_p, d_p = Path(s), Path(d)
                cloned_pairs.append((s_p, d_p))
                d_p.mkdir(parents=True, exist_ok=True)
                return True, "apfs"

            mgr = WorktreeManager(home_override=root / "home")
            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(True, "apfs", True, None),
                ) as mock_probe,
                patch.object(platform_utils, "cow_clone_dir", side_effect=_fake_clone),
                patch.object(platform_utils, "create_dir_link") as mock_link,
            ):
                extra_env = mgr.bootstrap_worktree(src, dst, strategy="auto")

            mock_probe.assert_called_once_with(src, dst)
            mock_link.assert_not_called()
            cloned_rels = [d.relative_to(dst).as_posix() for _, d in cloned_pairs]
            self.assertEqual(
                cloned_rels,
                [
                    "node_modules",
                    "packages/web/node_modules",
                    "apps/admin/node_modules",
                    ".turbo",
                    "build/cache",
                ],
            )
            self.assertNotIn("packages/ignored/node_modules", cloned_rels)
            self.assertNotIn(".venv", cloned_rels)
            self.assertFalse((dst / ".venv").exists())
            self.assertEqual(extra_env.get("VIRTUAL_ENV"), str(src / ".venv"))

    def test_bootstrap_worktree_cow_fallback_and_partial_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            mgr = WorktreeManager(home_override=root / "home")

            # Case A: CoW unsupported -> non-touches_pkg_json falls back to symlink; cow_dirs skipped
            src_a = root / "src_a"
            dst_a = root / "dst_a"
            (src_a / "node_modules").mkdir(parents=True)
            (src_a / "packages" / "ui" / "node_modules").mkdir(parents=True)
            (src_a / ".turbo").mkdir(parents=True)
            (src_a / ".castrun.json").write_text(json.dumps({"cow_dirs": [".turbo"]}), encoding="utf-8")
            (dst_a / "packages" / "ui").mkdir(parents=True)
            (dst_a / "package.json").write_text('{"name":"sample-app"}\n', encoding="utf-8")

            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(False, "none", False, "cross_volume"),
                ),
                patch.object(platform_utils, "cow_clone_dir") as mock_clone,
                patch.object(platform_utils, "create_dir_link", return_value="symlink") as mock_link,
            ):
                mgr.bootstrap_worktree(src_a, dst_a, strategy="auto")

            mock_clone.assert_not_called()
            self.assertEqual(
                [call.args for call in mock_link.call_args_list],
                [
                    (src_a / "node_modules", dst_a / "node_modules"),
                    (src_a / "packages" / "ui" / "node_modules", dst_a / "packages" / "ui" / "node_modules"),
                ],
            )
            self.assertFalse((dst_a / ".turbo").exists())

            # Case B: CoW unsupported + touches_pkg_json + pnpm -> runs pnpm-offline, no symlink
            src_b = root / "src_b"
            dst_b = root / "dst_b"
            (src_b / "node_modules").mkdir(parents=True)
            dst_b.mkdir(parents=True)
            (dst_b / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")

            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(False, "none", True, "cow_failed"),
                ),
                patch.object(platform_utils, "create_dir_link") as mock_link_b,
                patch("castrun.worktree.subprocess.run") as mock_sub_b,
            ):
                mgr.bootstrap_worktree(src_b, dst_b, strategy="auto", owned_paths=["package.json"])

            mock_link_b.assert_not_called()
            mock_sub_b.assert_called_once()
            self.assertEqual(
                mock_sub_b.call_args[0][0],
                ["pnpm", "install", "--offline", "--prefer-offline", "--ignore-scripts"],
            )

            # Case C: CoW supported, clone succeeds + touches_pkg_json + pnpm -> incremental pnpm-offline
            src_c = root / "src_c"
            dst_c = root / "dst_c"
            (src_c / "node_modules").mkdir(parents=True)
            dst_c.mkdir(parents=True)
            (dst_c / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")

            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(True, "apfs", True, None),
                ),
                patch.object(platform_utils, "cow_clone_dir", return_value=(True, "apfs")) as mock_clone_c,
                patch.object(platform_utils, "create_dir_link") as mock_link_c,
                patch("castrun.worktree.subprocess.run") as mock_sub_c,
            ):
                mgr.bootstrap_worktree(src_c, dst_c, strategy="auto", owned_paths=["package.json"])

            mock_clone_c.assert_called_once_with(src_c / "node_modules", dst_c / "node_modules")
            mock_link_c.assert_not_called()
            mock_sub_c.assert_called_once()

            # Case D: CoW supported, single clone fails -> fallback to symlink when not touching package.json,
            # but NO symlink fallback when touching package.json
            src_d = root / "src_d"
            dst_d1 = root / "dst_d1"
            dst_d2 = root / "dst_d2"
            (src_d / "node_modules").mkdir(parents=True)
            dst_d1.mkdir(parents=True)
            dst_d2.mkdir(parents=True)
            (dst_d1 / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
            (dst_d2 / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")

            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(True, "reflink", True, None),
                ),
                patch.object(platform_utils, "cow_clone_dir", return_value=(False, "cow_failed")),
                patch.object(platform_utils, "create_dir_link", return_value="symlink") as mock_link_d1,
            ):
                mgr.bootstrap_worktree(src_d, dst_d1, strategy="cow")
            mock_link_d1.assert_called_once_with(src_d / "node_modules", dst_d1 / "node_modules")

            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(True, "reflink", True, None),
                ),
                patch.object(platform_utils, "cow_clone_dir", return_value=(False, "cow_failed")),
                patch.object(platform_utils, "create_dir_link") as mock_link_d2,
                patch("castrun.worktree.subprocess.run") as mock_sub_d2,
            ):
                mgr.bootstrap_worktree(src_d, dst_d2, strategy="cow", owned_paths=["package.json"])
            mock_link_d2.assert_not_called()
            mock_sub_d2.assert_called_once()

    def test_bootstrap_worktree_explicit_symlink_pnpm_offline_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            mgr = WorktreeManager(home_override=root / "home")

            src = root / "src"
            (src / "node_modules").mkdir(parents=True)

            # symlink
            dst_sym = root / "dst_sym"
            dst_sym.mkdir()
            (dst_sym / "package.json").write_text('{"name":"sample-app"}\n', encoding="utf-8")
            with (
                patch.object(platform_utils, "probe_cow_support") as mock_probe,
                patch.object(platform_utils, "create_dir_link", return_value="symlink") as mock_link,
            ):
                mgr.bootstrap_worktree(src, dst_sym, strategy="symlink")
            mock_probe.assert_not_called()
            mock_link.assert_called_once_with(src / "node_modules", dst_sym / "node_modules")

            # pnpm-offline
            dst_pnpm = root / "dst_pnpm"
            dst_pnpm.mkdir()
            (dst_pnpm / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
            with (
                patch.object(platform_utils, "probe_cow_support") as mock_probe,
                patch("castrun.worktree.subprocess.run") as mock_sub,
            ):
                mgr.bootstrap_worktree(src, dst_pnpm, strategy="pnpm-offline")
            mock_probe.assert_not_called()
            mock_sub.assert_called_once()

            # none
            dst_none = root / "dst_none"
            dst_none.mkdir()
            (dst_none / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
            with (
                patch.object(platform_utils, "probe_cow_support") as mock_probe,
                patch.object(platform_utils, "create_dir_link") as mock_link,
                patch("castrun.worktree.subprocess.run") as mock_sub,
            ):
                mgr.bootstrap_worktree(src, dst_none, strategy="none")
            mock_probe.assert_not_called()
            mock_link.assert_not_called()
            mock_sub.assert_not_called()

    def test_bootstrap_worktree_cow_dirs_security_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            outside = root / "outside_dir"
            outside.mkdir()
            mgr = WorktreeManager(home_override=root / "home")

            bad_entries = [
                "",
                "   ",
                "cache\x00dir",
                "/tmp/abs-dir",
                "../outside_dir",
                "sub/../../outside_dir",
            ]
            for entry in bad_entries:
                src = root / f"src_{abs(hash(entry))}"
                dst = root / f"dst_{abs(hash(entry))}"
                src.mkdir(exist_ok=True)
                dst.mkdir(exist_ok=True)
                (src / ".castrun.json").write_text(json.dumps({"cow_dirs": [entry]}), encoding="utf-8")
                with self.assertRaises(UnsafePathError, msg=f"Expected UnsafePathError for {entry!r}"):
                    mgr.bootstrap_worktree(src, dst, strategy="auto")

            # Symlink in source chain
            src_sym = root / "src_sym"
            dst_sym = root / "dst_sym"
            src_sym.mkdir()
            dst_sym.mkdir()
            (src_sym / "linked_cache").symlink_to(outside, target_is_directory=True)
            (src_sym / ".castrun.json").write_text(json.dumps({"cow_dirs": ["linked_cache"]}), encoding="utf-8")
            with self.assertRaises(UnsafePathError):
                mgr.bootstrap_worktree(src_sym, dst_sym, strategy="auto")

            # Symlink in destination chain
            src_dsym = root / "src_dsym"
            dst_dsym = root / "dst_dsym"
            (src_dsym / "cache" / "sub").mkdir(parents=True)
            dst_dsym.mkdir()
            (dst_dsym / "cache").symlink_to(outside, target_is_directory=True)
            (src_dsym / ".castrun.json").write_text(json.dumps({"cow_dirs": ["cache/sub"]}), encoding="utf-8")
            with self.assertRaises(UnsafePathError):
                mgr.bootstrap_worktree(src_dsym, dst_dsym, strategy="auto")

    def test_bootstrap_worktree_monorepo_skips_symlink_and_escaping_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            outside = root / "outside_pkg"
            (outside / "node_modules").mkdir(parents=True)

            src = root / "src_mono"
            dst = root / "dst_mono"
            (src / "node_modules").mkdir(parents=True)
            (src / "packages" / "safe" / "node_modules").mkdir(parents=True)
            (src / "packages" / "sym_pkg").mkdir(parents=True)
            (src / "packages" / "sym_pkg" / "node_modules").symlink_to(
                outside / "node_modules", target_is_directory=True
            )
            (src / "packages" / "linked_dir").symlink_to(outside, target_is_directory=True)
            (src / "package.json").write_text(
                json.dumps({"name": "sample-mono", "workspaces": ["../outside_pkg", "packages/*"]}),
                encoding="utf-8",
            )
            (dst / "packages" / "safe").mkdir(parents=True)
            (dst / "packages" / "sym_pkg").mkdir(parents=True)
            (dst / "package.json").write_text(
                json.dumps({"name": "sample-mono", "workspaces": ["../outside_pkg", "packages/*"]}),
                encoding="utf-8",
            )

            cloned: list[Path] = []

            def _fake_clone(s: Path | str, d: Path | str) -> tuple[bool, str]:
                cloned.append(Path(d))
                Path(d).mkdir(parents=True, exist_ok=True)
                return True, "apfs"

            mgr = WorktreeManager(home_override=root / "home")
            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(True, "apfs", True, None),
                ),
                patch.object(platform_utils, "cow_clone_dir", side_effect=_fake_clone),
            ):
                mgr.bootstrap_worktree(src, dst, strategy="auto")

            self.assertEqual(
                [p.relative_to(dst).as_posix() for p in cloned],
                ["node_modules", "packages/safe/node_modules"],
            )

    def test_collect_diff_and_audit_cjk_files_with_quotepath_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "cjk-repo"
            _init_git_repo(repo)
            subprocess.run(["git", "config", "core.quotePath", "true"], cwd=str(repo), check=True)
            tracked_cjk = repo / "中文模块.py"
            tracked_cjk.write_text("VALUE = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "中文模块.py"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add cjk file"], cwd=str(repo), check=True)
            base_head = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            ).stdout.strip()

            tracked_cjk.write_text("VALUE = 2\n", encoding="utf-8")
            untracked_cjk = repo / "新增 报告.txt"
            untracked_cjk.write_text("未跟踪中文正文\n", encoding="utf-8")

            changed, oob, diff_text = collect_diff_and_audit(
                repo,
                base_head=base_head,
                owned_paths=["中文模块.py"],
                initial_dirty={".env.local"},
            )
            self.assertEqual(changed, ["中文模块.py", "新增 报告.txt"])
            self.assertEqual(oob, ["新增 报告.txt"])
            self.assertIn("VALUE = 2", diff_text)
            self.assertIn("=== Untracked file: 新增 报告.txt ===", diff_text)
            self.assertIn("未跟踪中文正文", diff_text)

    def test_bootstrap_worktree_sandbox_strict_blocks_env_symlink_and_setup_cmd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            src = root / "src-strict"
            dst = root / "dst-strict"
            src.mkdir()
            dst.mkdir()

            marker = root / "strict_setup.marker"
            (src / "package.json").write_text('{"name":"sample-app"}\n', encoding="utf-8")
            (dst / "package.json").write_text('{"name":"sample-app"}\n', encoding="utf-8")
            (src / "node_modules" / "pkg").mkdir(parents=True)
            (src / "node_modules" / "pkg" / "index.js").write_text("HOST = 1;\n", encoding="utf-8")
            (src / ".env").write_text("SECRET=top-secret\n", encoding="utf-8")
            (src / ".env.local").write_text("LOCAL_SECRET=1\n", encoding="utf-8")
            (src / "allowed.txt").write_text("ALLOWED_BODY\n", encoding="utf-8")
            setup_cmd = f'"{sys.executable}" -c "from pathlib import Path; Path({str(marker)!r}).write_text(\'ran\')"'
            (src / ".castrun.json").write_text(
                json.dumps(
                    {
                        "bootstrap_strategy": "symlink",
                        "copy_files": [".env", "allowed.txt"],
                        "setup_cmd": setup_cmd,
                    }
                ),
                encoding="utf-8",
            )
            trust_repo_hooks(src, home_override=home)

            mgr = WorktreeManager(home_override=home)
            with patch.object(platform_utils, "create_dir_link") as mock_link:
                mgr.bootstrap_worktree(
                    src,
                    dst,
                    strategy="symlink",
                    copy_env_files=True,
                    trust_repo_hooks=False,
                    sandbox_strict=True,
                )

            mock_link.assert_not_called()
            self.assertFalse((dst / ".env").exists())
            self.assertFalse((dst / ".env.local").exists())
            self.assertEqual((dst / "allowed.txt").read_text(encoding="utf-8"), "ALLOWED_BODY\n")
            self.assertFalse((dst / "node_modules").exists())
            self.assertFalse(marker.exists())

            # CoW fallback under sandbox_strict=True must also never fall back to symlink
            dst_cow = root / "dst-strict-cow"
            dst_cow.mkdir()
            (dst_cow / "package.json").write_text('{"name":"sample-app"}\n', encoding="utf-8")
            (src / ".castrun.json").write_text(json.dumps({"bootstrap_strategy": "auto"}), encoding="utf-8")
            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(False, "none", False, "cross_volume"),
                ),
                patch.object(platform_utils, "create_dir_link") as mock_link_cow,
            ):
                mgr.bootstrap_worktree(src, dst_cow, strategy="auto", sandbox_strict=True)
            mock_link_cow.assert_not_called()
            self.assertFalse((dst_cow / "node_modules").exists())

            # CoW clone failure under sandbox_strict=True must also never fall back to symlink
            dst_cow_fail = root / "dst-strict-cow-fail"
            dst_cow_fail.mkdir()
            (dst_cow_fail / "package.json").write_text('{"name":"sample-app"}\n', encoding="utf-8")
            with (
                patch.object(
                    platform_utils,
                    "probe_cow_support",
                    return_value=platform_utils.CowProbeResult(True, "reflink", True, None),
                ),
                patch.object(platform_utils, "cow_clone_dir", return_value=(False, "cow_failed")),
                patch.object(platform_utils, "create_dir_link") as mock_link_cow_fail,
            ):
                mgr.bootstrap_worktree(src, dst_cow_fail, strategy="cow", sandbox_strict=True)
            mock_link_cow_fail.assert_not_called()
            self.assertFalse((dst_cow_fail / "node_modules").exists())

            # Malformed copy_files entry "." must raise UnsafePathError (not IndexError)
            dst_dot = root / "dst-dot"
            dst_dot.mkdir()
            (src / ".castrun.json").write_text(json.dumps({"copy_files": ["."]}), encoding="utf-8")
            with self.assertRaises(UnsafePathError):
                mgr.bootstrap_worktree(src, dst_dot, copy_env_files=False)
            with self.assertRaises(UnsafePathError):
                mgr.bootstrap_worktree(src, dst_dot, copy_env_files=False, sandbox_strict=True)


if __name__ == "__main__":
    unittest.main()
