"""Tests for read-only fs_guard snapshots, engine enforcement, and inspect alerts."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.fs_guard import SKIP_DIRS, capture_snapshot, diff_snapshot
from castrun.models import PlanSpec, TaskResult, TaskSpec
from castrun.runners.base import ProcessResult


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / "src" / "dirty_tracked.py").write_text("DIRTY = 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/app.py", "src/dirty_tracked.py"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


class TestFsGuard(unittest.TestCase):
    def test_task_result_backward_compatibility(self) -> None:
        legacy = {
            "task_id": "t1",
            "status": "completed",
            "worker": "cursor",
            "model": "model-medium",
        }
        res = TaskResult.from_dict(legacy)
        self.assertEqual(res.touched_files, [])
        self.assertFalse(res.read_only_violation)

        populated = TaskResult(
            task_id="t2",
            status="completed",
            worker="cursor",
            model="model-medium",
            touched_files=["a.py"],
            read_only_violation=True,
        )
        rt = TaskResult.from_dict(populated.to_dict())
        self.assertEqual(rt.touched_files, ["a.py"])
        self.assertTrue(rt.read_only_violation)

    def test_git_repo_preexisting_dirty_no_false_positive_and_detects_all_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "git-repo"
            _init_git_repo(repo)

            # Create pre-existing dirty tracked file and pre-existing untracked file before snapshot
            dirty_tracked = repo / "src" / "dirty_tracked.py"
            dirty_tracked.write_text("DIRTY = 1\n", encoding="utf-8")
            dirty_untracked = repo / "pre_untracked.txt"
            dirty_untracked.write_text("preexisting\n", encoding="utf-8")

            snap = capture_snapshot(repo)
            self.assertTrue(snap.is_git)
            self.assertIn("src/dirty_tracked.py", snap.git_status)
            self.assertIn("pre_untracked.txt", snap.git_status)
            self.assertIn("src/dirty_tracked.py", snap.file_stats)
            self.assertIn("pre_untracked.txt", snap.file_stats)

            # Untouched pre-existing dirty files must not trigger false positives
            self.assertEqual(diff_snapshot(snap), [])

            # 1) Modify tracked clean file
            (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            # 2) Secondary modification on pre-existing dirty tracked & untracked files
            dirty_tracked.write_text("DIRTY = 2222\n", encoding="utf-8")
            dirty_untracked.write_text("preexisting-modified\n", encoding="utf-8")
            # 3) Create new untracked file
            (repo / "newly_created.md").write_text("new\n", encoding="utf-8")

            touched = diff_snapshot(snap)
            self.assertEqual(
                touched,
                [
                    "newly_created.md",
                    "pre_untracked.txt",
                    "src/app.py",
                    "src/dirty_tracked.py",
                ],
            )

    def test_git_repo_detects_head_commit_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "git-head-repo"
            _init_git_repo(repo)

            snap = capture_snapshot(repo)
            (repo / "src" / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
            subprocess.run(["git", "add", "src/app.py"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "sneaky commit"], cwd=str(repo), check=True)

            self.assertEqual(diff_snapshot(snap), ["src/app.py"])

    def test_fs_guard_ignores_heavy_dirs_and_flags_untracked_write(self) -> None:
        self.assertEqual(
            SKIP_DIRS,
            frozenset({".git", "node_modules", ".venv", "__pycache__", ".pytest_cache"}),
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            non_git = root / "plain-workspace"
            non_git.mkdir(parents=True)

            # Pre-populate heavy ignored dirs and files beyond max_depth=2
            (non_git / "node_modules" / "pkg").mkdir(parents=True)
            (non_git / "node_modules" / "pkg" / "index.js").write_text("v1", encoding="utf-8")
            (non_git / ".venv" / "lib").mkdir(parents=True)
            (non_git / ".venv" / "lib" / "site.py").write_text("v1", encoding="utf-8")
            (non_git / "__pycache__").mkdir()
            (non_git / "__pycache__" / "mod.pyc").write_bytes(b"123")
            (non_git / ".pytest_cache").mkdir()
            (non_git / ".pytest_cache" / "state").write_text("v1", encoding="utf-8")

            # Depth 1 -> d1, Depth 2 -> d1/d2, Depth 3 -> d1/d2/d3 (beyond max_depth=2)
            deep_dir = non_git / "d1" / "d2" / "d3"
            deep_dir.mkdir(parents=True)
            (deep_dir / "existing_deep.txt").write_text("deep-1\n", encoding="utf-8")
            (non_git / "d1" / "d2" / "keep.txt").write_text("keep\n", encoding="utf-8")

            snap = capture_snapshot(non_git, max_depth=2)
            self.assertFalse(snap.is_git)
            self.assertIn("d1/d2/keep.txt", snap.file_stats)
            self.assertNotIn("d1/d2/d3/existing_deep.txt", snap.file_stats)

            # Mutate ignored heavy dirs and deep files (> max_depth=2) -> must NOT trigger
            (non_git / "node_modules" / "pkg" / "index.js").write_text("v2-mutated", encoding="utf-8")
            (non_git / "node_modules" / "pkg" / "added.js").write_text("added", encoding="utf-8")
            (non_git / ".venv" / "lib" / "site.py").write_text("v2-mutated", encoding="utf-8")
            (non_git / "__pycache__" / "mod.pyc").write_bytes(b"123456")
            (non_git / ".pytest_cache" / "state").write_text("v2-mutated", encoding="utf-8")
            (deep_dir / "existing_deep.txt").write_text("deep-2-mutated\n", encoding="utf-8")
            (deep_dir / "new_deep.txt").write_text("deep-new\n", encoding="utf-8")
            self.assertEqual(diff_snapshot(snap), [])

            # Create a new file within depth 2 -> must be detected
            (non_git / "d1" / "d2" / "new_shallow.txt").write_text("caught!\n", encoding="utf-8")
            self.assertEqual(diff_snapshot(snap), ["d1/d2/new_shallow.txt"])

            # End-to-end DispatcherEngine read_only=True task + CLI inspect alert
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home, origin="unknown")

            plan = PlanSpec(
                run_name="ro-guard-check",
                tasks=[
                    TaskSpec(
                        id="ro-task",
                        workspace=str(non_git),
                        read_only=True,
                        prompt="analyze workspace without modifying files",
                    )
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                (Path(ctx.primary_dir) / "ro_leak.txt").write_text("unexpected write\n", encoding="utf-8")
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id="sess-ro",
                    response_text="Done",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-ro-guard")

            res = manifest.results["ro-task"]
            self.assertTrue(res.read_only_violation)
            self.assertIn("ro_leak.txt", res.touched_files)

            # Verify persisted manifest retains touched_files and read_only_violation
            reloaded = engine.store.load_manifest("run-ro-guard")
            self.assertTrue(reloaded.results["ro-task"].read_only_violation)
            self.assertIn("ro_leak.txt", reloaded.results["ro-task"].touched_files)

            # Verify CLI inspect prints prominent violation warning
            out_buf = io.StringIO()
            with (
                patch.dict(os.environ, {"CASTRUN_HOME": str(home)}, clear=False),
                redirect_stdout(out_buf),
            ):
                rc = cli_main(["inspect", "run-ro-guard", "--origin", "unknown"])
            self.assertEqual(rc, 0)
            inspect_out = out_buf.getvalue()
            self.assertIn("只读任务违规修改文件", inspect_out)
            self.assertIn("ro_leak.txt", inspect_out)

    def test_max_files_limit_and_clean_read_only_engine_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            capped_dir = root / "capped"
            capped_dir.mkdir()
            for i in range(6):
                (capped_dir / f"f{i}.txt").write_text(f"{i}\n", encoding="utf-8")

            snap_capped = capture_snapshot(capped_dir, max_files=3)
            self.assertEqual(len(snap_capped.file_stats), 3)
            self.assertTrue(snap_capped.truncated)
            self.assertIsNotNone(snap_capped.truncated_reason)
            self.assertIn("max_files", snap_capped.truncated_reason or "")

            # Clean read_only=True engine run should have read_only_violation=False
            home = root / ".castrun"
            repo = root / "clean-git"
            _init_git_repo(repo)
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home, origin="unknown")
            plan = PlanSpec(
                run_name="ro-clean",
                tasks=[
                    TaskSpec(
                        id="ro-clean-task",
                        workspace=str(repo),
                        read_only=True,
                        prompt="read only check",
                    )
                ],
            )

            async def _fake_clean_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id="sess-clean",
                    response_text="All clean",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_clean_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-ro-clean")

            res = manifest.results["ro-clean-task"]
            self.assertFalse(res.read_only_violation)
            self.assertEqual(res.touched_files, [])

            out_buf = io.StringIO()
            with (
                patch.dict(os.environ, {"CASTRUN_HOME": str(home)}, clear=False),
                redirect_stdout(out_buf),
            ):
                rc = cli_main(["inspect", "run-ro-clean", "--origin", "unknown"])
            self.assertEqual(rc, 0)
            self.assertNotIn("只读任务违规修改文件", out_buf.getvalue())

    def test_non_git_snapshot_truncation_flags_and_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            # Exact max_files boundary (3 files with max_files=3) -> not truncated
            exact_dir = root / "exact"
            exact_dir.mkdir()
            for i in range(3):
                (exact_dir / f"f{i}.txt").write_text(f"{i}\n", encoding="utf-8")
            snap_exact = capture_snapshot(exact_dir, max_files=3, max_depth=2)
            self.assertEqual(len(snap_exact.file_stats), 3)
            self.assertFalse(snap_exact.truncated)
            self.assertIsNone(snap_exact.truncated_reason)

            # Only SKIP_DIRS beyond max_depth -> not truncated
            skip_only = root / "skip-only"
            (skip_only / "d1" / "node_modules" / "pkg").mkdir(parents=True)
            (skip_only / "d1" / "node_modules" / "pkg" / "a.js").write_text("x", encoding="utf-8")
            (skip_only / "d1" / "keep.txt").write_text("ok", encoding="utf-8")
            snap_skip = capture_snapshot(skip_only, max_depth=1)
            self.assertFalse(snap_skip.truncated)
            self.assertIsNone(snap_skip.truncated_reason)

            # Real subdirectory beyond max_depth -> truncated with max_depth reason
            depth_dir = root / "depth-capped"
            (depth_dir / "a" / "b" / "c").mkdir(parents=True)
            (depth_dir / "a" / "b" / "c" / "deep.txt").write_text("deep", encoding="utf-8")
            snap_depth = capture_snapshot(depth_dir, max_depth=2, max_files=100)
            self.assertTrue(snap_depth.truncated)
            self.assertIsNotNone(snap_depth.truncated_reason)
            self.assertIn("max_depth", snap_depth.truncated_reason or "")
            self.assertNotIn("max_files", snap_depth.truncated_reason or "")

            # Both max_depth and max_files triggered
            both_dir = root / "both-capped"
            (both_dir / "sub" / "nested").mkdir(parents=True)
            (both_dir / "sub" / "nested" / "deep.txt").write_text("deep", encoding="utf-8")
            for i in range(4):
                (both_dir / "sub" / f"f{i}.txt").write_text(f"{i}", encoding="utf-8")
            snap_both = capture_snapshot(both_dir, max_depth=1, max_files=2)
            self.assertTrue(snap_both.truncated)
            self.assertIsNotNone(snap_both.truncated_reason)
            self.assertIn("max_depth", snap_both.truncated_reason or "")
            self.assertIn("max_files", snap_both.truncated_reason or "")

    def test_git_mode_detects_top_level_ignored_env_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "git-env-repo"
            _init_git_repo(repo)

            # Ignore .env, .env.*, and *.log in git
            (repo / ".gitignore").write_text(".env\n.env.*\n*.log\n", encoding="utf-8")
            subprocess.run(["git", "add", ".gitignore"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add gitignore"], cwd=str(repo), check=True)

            # Pre-existing ignored .env, .env.local, ignored .env.d/ dir, and ignored debug.log
            env_file = repo / ".env"
            env_file.write_text("SECRET=old\n", encoding="utf-8")
            env_local = repo / ".env.local"
            env_local.write_text("LOCAL=1\n", encoding="utf-8")
            (repo / ".env.d").mkdir()
            (repo / ".env.d" / "child.txt").write_text("dir-entry\n", encoding="utf-8")
            (repo / "debug.log").write_text("log1\n", encoding="utf-8")

            snap = capture_snapshot(repo)
            self.assertTrue(snap.is_git)
            self.assertFalse(snap.truncated)
            self.assertIsNone(snap.truncated_reason)
            self.assertIn(".env", snap.file_stats)
            self.assertIn(".env.local", snap.file_stats)
            self.assertNotIn(".env.d", snap.file_stats)
            self.assertNotIn("debug.log", snap.file_stats)

            # Untouched pre-existing ignored .env files must not trigger false positives
            self.assertEqual(diff_snapshot(snap), [])

            # Mutate non-.env ignored file -> still not flagged
            (repo / "debug.log").write_text("log2-modified\n", encoding="utf-8")
            self.assertEqual(diff_snapshot(snap), [])

            # 1) Modify pre-existing ignored .env
            env_file.write_text("SECRET=leaked-new-value\n", encoding="utf-8")
            # 2) Delete pre-existing ignored .env.local
            env_local.unlink()
            # 3) Create new ignored .env.production
            (repo / ".env.production").write_text("PROD_KEY=xyz\n", encoding="utf-8")

            self.assertEqual(
                diff_snapshot(snap),
                [".env", ".env.local", ".env.production"],
            )


if __name__ == "__main__":
    unittest.main()
