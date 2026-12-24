"""Tests for lossless direct-mode git checkpoints, auto-rollback, and pause_writes guard."""

from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun import security
from castrun.checkpoint import (
    CheckpointIntegrityError,
    create_git_checkpoint,
    restore_git_checkpoint,
)
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.engine import DispatcherEngine
from castrun.models import PlanSpec, RunManifest, TaskResult, TaskSpec
from castrun.runners.base import ProcessResult


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _init_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-q")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test")
    (repo_dir / ".gitignore").write_text(".env.local\n", encoding="utf-8")
    (repo_dir / ".env.local").write_text("LOCAL_SECRET=keep-me\n", encoding="utf-8")
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("VALUE = 1\nLINE2 = 'a'\n", encoding="utf-8")
    (repo_dir / "src" / "keep.py").write_text("KEEP = True\n", encoding="utf-8")
    _git(repo_dir, "add", ".gitignore", "src/app.py", "src/keep.py")
    _git(repo_dir, "commit", "-q", "-m", "initial commit")
    return _git(repo_dir, "rev-parse", "HEAD").stdout.strip()


class TestGitCheckpointCore(unittest.TestCase):
    def test_clean_repo_checkpoint_restore_and_reversible_pre_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "clean-repo"
            ckpt_dir = root / "ckpts"
            head0 = _init_repo(repo)

            meta = create_git_checkpoint(repo, ckpt_dir, "clean-repo")
            self.assertEqual(meta["head_sha"], head0)
            self.assertFalse(meta["was_dirty"])
            self.assertIsNone(meta["stash_sha"])
            self.assertIsNone(meta["untracked_archive"])
            self.assertIsNone(meta["untracked_sha256"])
            ckpt_path = Path(meta["checkpoint_path"])
            self.assertEqual(ckpt_path, ckpt_dir / "clean-repo.json")
            self.assertTrue(ckpt_path.is_file())

            # Simulate a task mutating tracked files, creating a commit, and adding untracked files
            (repo / "src" / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
            _git(repo, "add", "src/app.py")
            _git(repo, "commit", "-q", "-m", "task commit")
            (repo / "src" / "extra_untracked.py").write_text("EXTRA = 1\n", encoding="utf-8")
            (repo / "nested" / "note.txt").parent.mkdir(parents=True, exist_ok=True)
            (repo / "nested" / "note.txt").write_text("hello\n", encoding="utf-8")
            head_after_task = _git(repo, "rev-parse", "HEAD").stdout.strip()
            self.assertNotEqual(head_after_task, head0)

            report = restore_git_checkpoint(ckpt_path)
            self.assertTrue(report["restored"])
            self.assertEqual(report["head_sha"], head0)
            pre_rb = Path(report["pre_rollback_checkpoint"])
            self.assertEqual(pre_rb.parent, ckpt_dir)
            self.assertTrue(pre_rb.name.startswith("pre-rollback-"))
            self.assertTrue(pre_rb.is_file())

            # Working tree and HEAD restored cleanly, extra untracked removed, gitignored preserved
            self.assertEqual(_git(repo, "rev-parse", "HEAD").stdout.strip(), head0)
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "VALUE = 1\nLINE2 = 'a'\n")
            self.assertFalse((repo / "src" / "extra_untracked.py").exists())
            self.assertFalse((repo / "nested").exists())
            self.assertEqual((repo / ".env.local").read_text(encoding="utf-8"), "LOCAL_SECRET=keep-me\n")
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

            # Rollback itself is reversible via the generated pre-rollback safety checkpoint
            undo_report = restore_git_checkpoint(pre_rb, create_pre_rollback=False)
            self.assertTrue(undo_report["restored"])
            self.assertEqual(_git(repo, "rev-parse", "HEAD").stdout.strip(), head_after_task)
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "VALUE = 999\n")
            self.assertEqual((repo / "nested" / "note.txt").read_text(encoding="utf-8"), "hello\n")

    def test_dirty_repo_preserves_staged_unstaged_untracked_and_stash_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "dirty-repo"
            ckpt_dir = root / "ckpts"
            head0 = _init_repo(repo)

            # Create a pre-existing user stash entry to verify checkpoint never pollutes git stash list
            (repo / "src" / "keep.py").write_text("TEMP_STASH = 1\n", encoding="utf-8")
            _git(repo, "stash", "push", "-q", "-m", "user-own-stash")
            stash_list_before = _git(repo, "stash", "list").stdout.strip()
            self.assertIn("user-own-stash", stash_list_before)

            # Build rich dirty state:
            # 1) Same file has BOTH staged change AND further unstaged change
            (repo / "src" / "app.py").write_text("VALUE = 2\nLINE2 = 'a'\n", encoding="utf-8")
            _git(repo, "add", "src/app.py")
            (repo / "src" / "app.py").write_text("VALUE = 2\nLINE2 = 'unstaged'\n", encoding="utf-8")
            # 2) Newly staged file
            (repo / "src" / "staged_new.py").write_text("STAGED_NEW = 1\n", encoding="utf-8")
            _git(repo, "add", "src/staged_new.py")
            # 3) Untracked files (including nested directory)
            (repo / "notes.txt").write_text("my original untracked note\n", encoding="utf-8")
            (repo / "drafts" / "sub.txt").parent.mkdir(parents=True, exist_ok=True)
            (repo / "drafts" / "sub.txt").write_text("nested untracked\n", encoding="utf-8")

            staged_diff_before = _git(repo, "diff", "--cached").stdout
            unstaged_diff_before = _git(repo, "diff").stdout
            status_before = _git(repo, "status", "--porcelain=v1", "-uall").stdout

            meta = create_git_checkpoint(repo, ckpt_dir, "dirty-repo")
            self.assertTrue(meta["was_dirty"])
            self.assertEqual(meta["head_sha"], head0)
            self.assertTrue(meta["stash_sha"])
            self.assertTrue(meta["untracked_archive"])
            self.assertTrue(meta["untracked_sha256"])
            self.assertTrue(Path(meta["untracked_archive"]).is_file())

            # Creating checkpoint must NOT touch working tree or git stash list
            self.assertEqual(_git(repo, "stash", "list").stdout.strip(), stash_list_before)
            self.assertEqual(_git(repo, "status", "--porcelain=v1", "-uall").stdout, status_before)
            self.assertEqual(_git(repo, "diff", "--cached").stdout, staged_diff_before)
            self.assertEqual(_git(repo, "diff").stdout, unstaged_diff_before)

            # Now mutate aggressively like a bad task run
            (repo / "src" / "app.py").write_text("BROKEN = True\n", encoding="utf-8")
            (repo / "src" / "keep.py").unlink()
            (repo / "notes.txt").write_text("corrupted note\n", encoding="utf-8")
            (repo / "drafts" / "sub.txt").unlink()
            (repo / "junk_from_task.txt").write_text("junk\n", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "bad task commit")
            (repo / "another_junk.log").write_text("extra junk\n", encoding="utf-8")

            # Restore checkpoint
            report = restore_git_checkpoint(meta["checkpoint_path"])
            self.assertTrue(report["restored"])
            self.assertTrue(report["restored_stash"])
            self.assertEqual(report["restored_untracked_count"], 2)

            # Exact verification of HEAD, staged, unstaged, untracked, junk cleanup, and user stash
            self.assertEqual(_git(repo, "rev-parse", "HEAD").stdout.strip(), head0)
            self.assertEqual(_git(repo, "diff", "--cached").stdout, staged_diff_before)
            self.assertEqual(_git(repo, "diff").stdout, unstaged_diff_before)
            self.assertEqual(_git(repo, "status", "--porcelain=v1", "-uall").stdout, status_before)
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "VALUE = 2\nLINE2 = 'unstaged'\n")
            self.assertEqual((repo / "src" / "staged_new.py").read_text(encoding="utf-8"), "STAGED_NEW = 1\n")
            self.assertEqual((repo / "src" / "keep.py").read_text(encoding="utf-8"), "KEEP = True\n")
            self.assertEqual((repo / "notes.txt").read_text(encoding="utf-8"), "my original untracked note\n")
            self.assertEqual((repo / "drafts" / "sub.txt").read_text(encoding="utf-8"), "nested untracked\n")
            self.assertFalse((repo / "junk_from_task.txt").exists())
            self.assertFalse((repo / "another_junk.log").exists())
            self.assertEqual(_git(repo, "stash", "list").stdout.strip(), stash_list_before)

    def test_restore_rejects_corrupted_untracked_archive_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "sha-repo"
            ckpt_dir = root / "ckpts"
            _init_repo(repo)
            (repo / "untracked.txt").write_text("original\n", encoding="utf-8")

            meta = create_git_checkpoint(repo, ckpt_dir, "sha-repo")
            archive = Path(meta["untracked_archive"])
            # Tamper with archive bytes
            archive.write_bytes(archive.read_bytes() + b"tampered")

            # Mutate repo so we can verify failed restore does not touch working tree
            (repo / "src" / "app.py").write_text("CURRENT_STATE = 42\n", encoding="utf-8")

            with self.assertRaises(CheckpointIntegrityError):
                restore_git_checkpoint(meta["checkpoint_path"])

            # Working tree must remain untouched after integrity failure
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "CURRENT_STATE = 42\n")
            # Pre-rollback safety point was still created before integrity check
            pre_files = list(ckpt_dir.glob("pre-rollback-*.json"))
            self.assertEqual(len(pre_files), 1)


class TestModelsBackwardCompat(unittest.TestCase):
    def test_legacy_plan_and_manifest_deserialization(self) -> None:
        legacy_task = TaskSpec.from_dict(
            {"id": "t1", "prompt": "do it", "workspace": "/tmp/ws"}
        )
        self.assertFalse(legacy_task.rollback_on_verify_fail)

        legacy_res = TaskResult.from_dict(
            {"task_id": "t1", "status": "completed", "worker": "antigravity", "model": "m1"}
        )
        self.assertEqual(legacy_res.checkpoints, {})
        self.assertFalse(legacy_res.rolled_back)

        manifest = RunManifest.from_dict(
            {
                "run_id": "r1",
                "run_name": "legacy",
                "status": "completed",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
                "plan": {
                    "run_name": "legacy",
                    "tasks": [{"id": "t1", "prompt": "x", "workspace": "/tmp/ws"}],
                },
                "results": {
                    "t1": {
                        "task_id": "t1",
                        "status": "completed",
                        "worker": "antigravity",
                        "model": "m1",
                    }
                },
            }
        )
        self.assertFalse(manifest.plan.tasks[0].rollback_on_verify_fail)
        self.assertEqual(manifest.results["t1"].checkpoints, {})
        self.assertFalse(manifest.results["t1"].rolled_back)


class TestEngineCheckpointsRollbackAndPause(unittest.TestCase):
    def test_verify_fail_auto_rollback_saves_failed_patch_and_restores_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "app-repo"
            _init_repo(repo)
            # Pre-existing dirty state before dispatch
            (repo / "local_note.txt").write_text("keep my note\n", encoding="utf-8")

            save_config({**copy.deepcopy(DEFAULT_CONFIG), "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)

            plan = PlanSpec(
                run_name="auto-rb",
                tasks=[
                    TaskSpec(
                        id="t-fail",
                        workspace=str(repo),
                        prompt="make broken change",
                        verify_cmd="python3 -c 'import sys; print(\"boom\"); sys.exit(1)'",
                        verify_strict=True,
                        rollback_on_verify_fail=True,
                    )
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                (Path(ctx.primary_dir) / "src" / "app.py").write_text("VALUE = 'BROKEN'\n", encoding="utf-8")
                (Path(ctx.primary_dir) / "task_added.py").write_text("NEW = 1\n", encoding="utf-8")
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id="sess-rb",
                    response_text="edited",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-auto-rb")

            self.assertEqual(manifest.status, "completed_with_errors")
            res = manifest.results["t-fail"]
            self.assertEqual(res.status, "verify_failed")
            self.assertTrue(res.rolled_back)
            self.assertIn("app-repo", res.checkpoints)
            ckpt_path = Path(res.checkpoints["app-repo"])
            self.assertTrue(ckpt_path.is_file())
            self.assertEqual(
                ckpt_path,
                engine.store.run_dir("run-auto-rb") / "checkpoints" / "t-fail" / "app-repo.json",
            )

            # failed.patch must be saved with the failing changes before rollback
            failed_patch = engine.store.task_dir("run-auto-rb", "t-fail") / "failed.patch"
            self.assertTrue(failed_patch.is_file())
            patch_text = failed_patch.read_text(encoding="utf-8")
            self.assertIn("BROKEN", patch_text)
            self.assertIn("task_added.py", patch_text)

            # Repo working tree must be restored cleanly while preserving pre-existing untracked note
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "VALUE = 1\nLINE2 = 'a'\n")
            self.assertFalse((repo / "task_added.py").exists())
            self.assertEqual((repo / "local_note.txt").read_text(encoding="utf-8"), "keep my note\n")

    def test_manual_rollback_run_restores_direct_changes_and_updates_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "direct-repo"
            _init_repo(repo)

            save_config({**copy.deepcopy(DEFAULT_CONFIG), "default_track": "personal"}, home_override=home)
            engine = DispatcherEngine(home_override=home)

            plan = PlanSpec(
                run_name="direct-manual-rb",
                tasks=[
                    TaskSpec(id="step1", workspace=str(repo), prompt="step1 edit"),
                    TaskSpec(id="step2", workspace=str(repo), depends_on=["step1"], prompt="step2 edit"),
                ],
            )

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                if ctx.task_id == "step1":
                    (Path(ctx.primary_dir) / "src" / "app.py").write_text("STEP = 1\n", encoding="utf-8")
                else:
                    (Path(ctx.primary_dir) / "src" / "app.py").write_text("STEP = 2\n", encoding="utf-8")
                    (Path(ctx.primary_dir) / "step2_file.txt").write_text("hello\n", encoding="utf-8")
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
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-manual-rb")

            self.assertEqual(manifest.status, "completed")
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "STEP = 2\n")
            self.assertIn("direct-repo", manifest.results["step1"].checkpoints)
            self.assertIn("direct-repo", manifest.results["step2"].checkpoints)
            self.assertFalse(manifest.results["step2"].rolled_back)

            # Roll back only step2 -> restores to state after step1
            rep_step2 = engine.rollback_run("run-manual-rb", task_id="step2", repo="direct-repo")
            self.assertTrue(rep_step2["ok"])
            self.assertEqual(rep_step2["rolled_back_count"], 1)
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "STEP = 1\n")
            self.assertFalse((repo / "step2_file.txt").exists())

            reloaded = engine.store.load_manifest("run-manual-rb")
            self.assertTrue(reloaded.results["step2"].rolled_back)
            self.assertFalse(reloaded.results["step1"].rolled_back)

            # Roll back entire run -> reverses step2 then step1 -> restores to original state
            rep_all = engine.rollback_run("run-manual-rb")
            self.assertTrue(rep_all["ok"])
            self.assertEqual(rep_all["rolled_back_count"], 2)
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "VALUE = 1\nLINE2 = 'a'\n")
            reloaded_all = engine.store.load_manifest("run-manual-rb")
            self.assertTrue(reloaded_all.results["step1"].rolled_back)
            self.assertTrue(reloaded_all.results["step2"].rolled_back)

    def test_pause_writes_blocks_writable_tasks_but_allows_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "guarded-repo"
            _init_repo(repo)

            save_config({**copy.deepcopy(DEFAULT_CONFIG), "default_track": "personal"}, home_override=home)
            security.set_writes_paused(True, reason="emergency stop", home_override=home)
            engine = DispatcherEngine(home_override=home)

            plan = PlanSpec(
                run_name="pause-check",
                tasks=[
                    TaskSpec(id="writable-task", workspace=str(repo), prompt="write code"),
                    TaskSpec(id="ro-task", workspace=str(repo), read_only=True, prompt="inspect code"),
                ],
            )

            executed_ids: list[str] = []

            async def _fake_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                executed_ids.append(ctx.task_id)
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id=f"s-{ctx.task_id}",
                    response_text="ok",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                manifest = engine.run_plan(plan, run_id="run-paused")

            self.assertEqual(manifest.status, "completed_with_errors")
            self.assertEqual(executed_ids, ["ro-task"])
            w_res = manifest.results["writable-task"]
            self.assertEqual(w_res.status, "failed")
            self.assertIn("emergency stop", w_res.error or "")
            self.assertEqual(w_res.checkpoints, {})
            self.assertEqual(manifest.results["ro-task"].status, "completed")

            # Unpause and verify writable task executes normally
            security.set_writes_paused(False, reason="resumed", home_override=home)
            single_write = PlanSpec(
                run_name="unpaused-write",
                tasks=[TaskSpec(id="w-ok", workspace=str(repo), prompt="write code")],
            )
            with (
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch("castrun.engine.execute_process", side_effect=_fake_exec),
            ):
                m_ok = engine.run_plan(single_write, run_id="run-unpaused")

            self.assertEqual(m_ok.status, "completed")
            self.assertIn("w-ok", executed_ids)
            self.assertIn("guarded-repo", m_ok.results["w-ok"].checkpoints)


if __name__ == "__main__":
    unittest.main()
