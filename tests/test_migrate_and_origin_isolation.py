"""Tests for origin history migration (migrate.py) and dual-origin CLI isolation."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.i18n import use_lang
from castrun.migrate import format_migration_report, migrate_origins
from castrun.models import PlanSpec, RouteDecision, TaskResult, TaskSpec
from castrun.store import RunStore


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _make_legacy_run(
    home: Path,
    run_id: str,
    *,
    manifest_origin: str = "",
    notif_origin: str | None = None,
    plan_ref: str | None = None,
    extra_note: str | None = None,
    runner_pid: int | None = None,
    with_worktree: bool = False,
) -> Path:
    rdir = home / "runs" / run_id
    rdir.mkdir(parents=True, exist_ok=True)

    old_run_str = str(rdir)
    sibling_run_str = str(home / "runs" / f"{run_id}0")
    ctx_files = [f"{plan_ref}/task-01.md"] if plan_ref else []
    prompt_text = f"Implement task from {plan_ref}" if plan_ref else "Implement task"
    if extra_note:
        prompt_text = f"{prompt_text}\n{extra_note}"

    plan_dict = {
        "run_name": f"name-{run_id}",
        "notes": f"plan dir: {plan_ref}" if plan_ref else None,
        "tasks": [
            {
                "id": "t1",
                "prompt": prompt_text,
                "workspace": "/tmp/ws",
                "write_repos": [plan_ref] if plan_ref else [],
                "read_repos": [],
                "context_files": ctx_files,
            }
        ],
    }
    routes_list = [
        {
            "task_id": "t1",
            "track": "default",
            "worker": "cursor",
            "model": "model-medium",
            "agy_pool": None,
            "isolation": "worktree" if with_worktree else "direct",
            "reason": "test",
            "workspace_path": "/tmp/ws",
            "primary_repo": plan_ref or "/tmp/ws",
            "write_repos": ["ws"],
            "read_repos": [],
            "auto_upgraded_worktree": False,
        }
    ]
    summary_dict = {
        "task_id": "t1",
        "status": "completed",
        "worker": "cursor",
        "model": "model-medium",
        "worktrees": {
            "ws": f"{old_run_str}/worktrees/t1/ws",
            "sibling_untouched": f"{sibling_run_str}/worktrees/t1/ws",
        },
        "response_summary": f"diff at {old_run_str}/tasks/t1/diff.patch and sibling {sibling_run_str}/tasks/t1/diff.patch",
    }
    status_dict = {
        "task_id": "t1",
        "status": "completed",
        "log_path": f"{old_run_str}/tasks/t1/events.jsonl",
    }
    manifest_dict = {
        "run_id": run_id,
        "run_name": f"name-{run_id}",
        "status": "completed",
        "created_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-01T00:01:00Z",
        "plan": plan_dict,
        "routes": routes_list,
        "results": {"t1": summary_dict},
        "origin": manifest_origin,
    }

    _write_json(rdir / "manifest.json", manifest_dict)
    _write_json(rdir / "plan.json", plan_dict)
    _write_json(rdir / "routes.json", routes_list)
    _write_json(rdir / "tasks" / "t1" / "summary.json", summary_dict)
    _write_json(rdir / "tasks" / "t1" / "status.json", status_dict)
    if notif_origin is not None:
        _write_json(
            rdir / "notifications.json",
            {
                "run_id": run_id,
                "origin": notif_origin,
                "log_path": f"{old_run_str}/runner.log",
            },
        )
    if runner_pid is not None:
        (rdir / "runner.pid").write_text(f"{runner_pid}\n", encoding="utf-8")
    if with_worktree:
        wt = rdir / "worktrees" / "t1" / "ws"
        wt.mkdir(parents=True, exist_ok=True)
        (wt / "placeholder.txt").write_text("wt\n", encoding="utf-8")
    return rdir


def _make_legacy_plan(home: Path, ws_key: str, slug: str = "20261201-feat") -> Path:
    ws_dir = home / "plans" / ws_key
    slug_dir = ws_dir / slug
    slug_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        slug_dir / "plan-analyze.json",
        {
            "run_name": f"plan-{ws_key}",
            "tasks": [
                {
                    "id": "plan-analyze",
                    "prompt": f"Write to {slug_dir} and do not touch {home / 'plans' / (ws_key + '2')}",
                    "workspace": "/tmp/ws",
                    "write_repos": [str(slug_dir)],
                }
            ],
        },
    )
    (slug_dir / "overview.md").write_text("# Overview\n", encoding="utf-8")
    return ws_dir


class TestMigrateOrigins(unittest.TestCase):
    def test_dry_run_does_not_modify_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            plan_dir = _make_legacy_plan(home, "app")
            plan_slug = str(plan_dir / "20261201-feat")
            run_dir = _make_legacy_run(
                home,
                "run-1",
                manifest_origin="",
                notif_origin="cursor",
                plan_ref=plan_slug,
                with_worktree=True,
            )
            rules_file = home / "plans" / "PLANNER_RULES.md"
            rules_file.write_text("# Planner Rules\n", encoding="utf-8")

            before_manifest = (run_dir / "manifest.json").read_text(encoding="utf-8")
            report = migrate_origins(home_override=home, dry_run=True)

            self.assertTrue(report["dry_run"])
            self.assertEqual(report["summary"]["runs_total"], 1)
            self.assertEqual(report["summary"]["plans_total"], 1)
            self.assertEqual(report["summary"]["runs_migrated"], 0)
            self.assertEqual(report["summary"]["plans_migrated"], 0)
            self.assertEqual(report["summary"]["json_files_rewritten"], 0)
            self.assertGreater(report["summary"]["json_files_to_rewrite"], 0)
            self.assertEqual(report["runs"][0]["target_origin"], "cursor")
            self.assertEqual(report["runs"][0]["origin_source"], "notifications")
            self.assertEqual(report["plans"][0]["target_origin"], "cursor")
            self.assertEqual(report["plans"][0]["origin_source"], "run_ref")
            self.assertTrue(any("git worktree repair" in w["message"] for w in report["warnings"]))

            # Disk untouched
            self.assertTrue(run_dir.is_dir())
            self.assertTrue(plan_dir.is_dir())
            self.assertFalse((home / "runs" / "cursor").exists())
            self.assertFalse((home / "plans" / "cursor").exists())
            self.assertEqual((run_dir / "manifest.json").read_text(encoding="utf-8"), before_manifest)
            self.assertTrue(rules_file.is_file())

            text = format_migration_report(report)
            self.assertIn("dry-run", text)
            self.assertIn("run-1", text)
            self.assertIn("git worktree repair", text)

    def test_full_migration_rewrite_unknown_fallback_planner_rules_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            # 1. Legacy plan referenced by a cursor run
            plan_cursor = _make_legacy_plan(home, "app")
            plan_cursor_slug = str(plan_cursor / "20261201-feat")
            # 2. Legacy plan with similar prefix "app2" (unreferenced -> unknown)
            _make_legacy_plan(home, "app2")
            # 3. PLANNER_RULES.md should remain untouched
            rules_file = home / "plans" / "PLANNER_RULES.md"
            rules_file.write_text("# Shared Rules\n", encoding="utf-8")

            # 4. Run with manifest origin = antigravity
            _make_legacy_run(home, "run-agy", manifest_origin="antigravity")
            # 5. Run with empty manifest origin, notifications origin = cursor, referencing plans/app
            _make_legacy_run(
                home,
                "run-1",
                manifest_origin="",
                notif_origin="cursor",
                plan_ref=plan_cursor_slug,
                with_worktree=True,
            )
            # 6. Run with empty origin everywhere -> unknown
            _make_legacy_run(home, "run-empty", manifest_origin="", notif_origin=None)
            # 7. Already-bucketed run should stay untouched
            existing_store = RunStore(home_override=home, origin="codebuddy")
            existing_store.init_run(
                "run-cb-existing",
                PlanSpec(run_name="cb", tasks=[]),
                [],
                status="completed",
                origin="codebuddy",
            )

            report = migrate_origins(home_override=home, dry_run=False)

            self.assertEqual(report["summary"]["errors"], 0)
            self.assertEqual(report["summary"]["runs_migrated"], 3)
            self.assertEqual(report["summary"]["plans_migrated"], 2)
            self.assertGreater(report["summary"]["json_files_rewritten"], 0)

            # Check moved locations
            agy_dst = home / "runs" / "antigravity" / "run-agy"
            cur_dst = home / "runs" / "cursor" / "run-1"
            unk_dst = home / "runs" / "unknown" / "run-empty"
            self.assertTrue((agy_dst / "manifest.json").is_file())
            self.assertTrue((cur_dst / "manifest.json").is_file())
            self.assertTrue((unk_dst / "manifest.json").is_file())
            self.assertTrue((home / "runs" / "codebuddy" / "run-cb-existing" / "manifest.json").is_file())
            self.assertTrue((home / "plans" / "cursor" / "app" / "20261201-feat" / "plan-analyze.json").is_file())
            self.assertTrue((home / "plans" / "unknown" / "app2" / "20261201-feat" / "plan-analyze.json").is_file())
            self.assertTrue(rules_file.is_file())
            self.assertEqual(rules_file.read_text(encoding="utf-8"), "# Shared Rules\n")

            # Empty manifest.origin filled in
            cur_manifest = json.loads((cur_dst / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(cur_manifest["origin"], "cursor")
            unk_manifest = json.loads((unk_dst / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(unk_manifest["origin"], "unknown")

            # Precise JSON path prefix rewriting inside run-1 (no false rewrite on run-10)
            new_cur_plan_slug = str(home / "plans" / "cursor" / "app" / "20261201-feat")
            cur_plan = json.loads((cur_dst / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(cur_plan["tasks"][0]["write_repos"], [new_cur_plan_slug])
            self.assertEqual(cur_plan["tasks"][0]["context_files"], [f"{new_cur_plan_slug}/task-01.md"])
            self.assertEqual(cur_plan["notes"], f"plan dir: {new_cur_plan_slug}")

            cur_summary = json.loads((cur_dst / "tasks" / "t1" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(cur_summary["worktrees"]["ws"], f"{cur_dst}/worktrees/t1/ws")
            # Sibling prefix run-10 must NOT be rewritten
            self.assertEqual(
                cur_summary["worktrees"]["sibling_untouched"],
                f"{home / 'runs' / 'run-10'}/worktrees/t1/ws",
            )
            self.assertIn(f"{cur_dst}/tasks/t1/diff.patch", cur_summary["response_summary"])
            self.assertIn(f"{home / 'runs' / 'run-10'}/tasks/t1/diff.patch", cur_summary["response_summary"])

            cur_status = json.loads((cur_dst / "tasks" / "t1" / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(cur_status["log_path"], f"{cur_dst}/tasks/t1/events.jsonl")

            cur_notif = json.loads((cur_dst / "notifications.json").read_text(encoding="utf-8"))
            self.assertEqual(cur_notif["log_path"], f"{cur_dst}/runner.log")

            # Plan JSON rewritten precisely without corrupting sibling app2
            migrated_analyze = json.loads(
                (home / "plans" / "cursor" / "app" / "20261201-feat" / "plan-analyze.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(migrated_analyze["tasks"][0]["write_repos"], [new_cur_plan_slug])
            self.assertIn(
                str(home / "plans" / "unknown" / "app2"),
                migrated_analyze["tasks"][0]["prompt"],
            )

            # Worktrees warning recorded
            self.assertTrue(any(w["kind"] == "worktrees_remaining" and w["id"] == "run-1" for w in report["warnings"]))

            # Second run is completely idempotent (0 pending migrations)
            second = migrate_origins(home_override=home, dry_run=False)
            self.assertEqual(second["runs"], [])
            self.assertEqual(second["plans"], [])
            self.assertEqual(second["skipped"], [])
            self.assertEqual(second["errors"], [])
            self.assertEqual(second["summary"]["runs_total"], 0)
            self.assertEqual(second["summary"]["plans_total"], 0)
            self.assertEqual(second["summary"]["json_files_rewritten"], 0)
            self.assertIn("无需迁移", format_migration_report(second))

    def test_live_pid_and_target_conflict_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            # 1. Live runner PID (use current process PID)
            live_run = _make_legacy_run(home, "run-live", manifest_origin="cursor", runner_pid=os.getpid())
            # 2. Target conflict for run
            conflict_run = _make_legacy_run(home, "run-dup", manifest_origin="antigravity")
            existing_dst = home / "runs" / "antigravity" / "run-dup"
            existing_dst.mkdir(parents=True, exist_ok=True)
            sentinel = existing_dst / "manifest.json"
            sentinel.write_text('{"sentinel": true}\n', encoding="utf-8")
            # 3. Target conflict for plan
            conflict_plan = _make_legacy_plan(home, "dup-ws")
            existing_plan_dst = home / "plans" / "unknown" / "dup-ws"
            existing_plan_dst.mkdir(parents=True, exist_ok=True)
            plan_sentinel = existing_plan_dst / "keep.txt"
            plan_sentinel.write_text("keep\n", encoding="utf-8")
            # 4. Normal run still migrates cleanly despite siblings being skipped
            _make_legacy_run(home, "run-ok", manifest_origin="codebuddy")

            report = migrate_origins(home_override=home, dry_run=False)

            self.assertEqual(report["summary"]["runs_migrated"], 1)
            self.assertTrue((home / "runs" / "codebuddy" / "run-ok" / "manifest.json").is_file())

            # Live run skipped and untouched
            self.assertTrue(live_run.is_dir())
            self.assertFalse((home / "runs" / "cursor" / "run-live").exists())
            self.assertTrue(
                any(
                    s["id"] == "run-live" and s["reason"] == "active_runner_pid" and s["pid"] == os.getpid()
                    for s in report["skipped"]
                )
            )

            # Conflict run and plan skipped + error reported, existing targets NOT overwritten
            self.assertTrue(conflict_run.is_dir())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), '{"sentinel": true}\n')
            self.assertTrue(conflict_plan.is_dir())
            self.assertEqual(plan_sentinel.read_text(encoding="utf-8"), "keep\n")
            error_ids = {(e["kind"], e["id"], e["code"]) for e in report["errors"]}
            self.assertIn(("run", "run-dup", "target_exists"), error_ids)
            self.assertIn(("plan", "dup-ws", "target_exists"), error_ids)

    def test_custom_default_origin_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            _make_legacy_run(home, "run-c1", manifest_origin="")
            _make_legacy_plan(home, "ws-c1")

            r1 = migrate_origins(home_override=home, default_origin="myteam")
            self.assertEqual(r1["summary"]["runs_migrated"], 1)
            self.assertEqual(r1["summary"]["plans_migrated"], 1)
            self.assertTrue((home / "runs" / "myteam" / "run-c1" / "manifest.json").is_file())
            self.assertTrue((home / "plans" / "myteam" / "ws-c1" / "20261201-feat" / "overview.md").is_file())

            # Re-running even with default_origin="unknown" must recognize myteam as an existing bucket
            r2 = migrate_origins(home_override=home, default_origin="unknown")
            self.assertEqual(r2["runs"], [])
            self.assertEqual(r2["plans"], [])
            self.assertEqual(r2["errors"], [])

    def test_dual_origin_cli_isolation_and_migrate_subcommand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "demo-repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config(DEFAULT_CONFIG, home_override=home)

            plan_file = root / "plan.json"
            _write_json(
                plan_file,
                {
                    "run_name": "dual-origin-plan",
                    "tasks": [
                        {
                            "id": "t1",
                            "workspace": str(repo),
                            "owned_paths": ["app.py"],
                            "prompt": "do task",
                        }
                    ],
                },
            )

            env_patch = {"CASTRUN_HOME": str(home)}
            with patch.dict(os.environ, env_patch, clear=False):
                # 1. Init codebuddy origin config via CLI
                out_init = io.StringIO()
                with redirect_stdout(out_init):
                    rc_init = cli_main(["init", "--origin", "codebuddy"])
                self.assertEqual(rc_init, 0)
                self.assertTrue((home / "configs" / "codebuddy.json").is_file())

                # 2. Preview same plan under two origins: codebuddy routes to self/codebuddy, antigravity to default
                out_cb_prev = io.StringIO()
                with (
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")) as fetch_mock,
                    redirect_stdout(out_cb_prev),
                ):
                    rc_cb = cli_main(["preview", str(plan_file), "--origin", "codebuddy", "--json"])
                self.assertEqual(rc_cb, 0)
                fetch_mock.assert_not_called()
                cb_prev = json.loads(out_cb_prev.getvalue())
                self.assertEqual(cb_prev["routes"][0]["worker"], "codebuddy")
                self.assertEqual(cb_prev["routes"][0]["track"], "self")

                out_agy_prev = io.StringIO()
                with (
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                    redirect_stdout(out_agy_prev),
                ):
                    rc_agy = cli_main(["preview", str(plan_file), "--origin", "antigravity", "--json"])
                self.assertEqual(rc_agy, 0)
                agy_prev = json.loads(out_agy_prev.getvalue())
                self.assertEqual(agy_prev["routes"][0]["track"], "default")

                # 3. Seed one run in each origin bucket and verify list/status/inspect/handoff isolation
                cb_store = RunStore(home_override=home, origin="codebuddy")
                agy_store = RunStore(home_override=home, origin="antigravity")
                plan_spec = PlanSpec(
                    run_name="iso",
                    tasks=[TaskSpec(id="t1", workspace=str(repo), prompt="hello")],
                )
                route_cb = RouteDecision(
                    task_id="t1",
                    track="self",
                    worker="codebuddy",
                    model="fast-model",
                    agy_pool=None,
                    isolation="direct",
                    reason="self",
                    workspace_path=str(repo),
                    primary_repo=str(repo),
                    write_repos=["demo-repo"],
                )
                route_agy = RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="antigravity",
                    model="gemini-flash",
                    agy_pool="Gemini Models",
                    isolation="direct",
                    reason="default",
                    workspace_path=str(repo),
                    primary_repo=str(repo),
                    write_repos=["demo-repo"],
                )
                m_cb = cb_store.init_run("run-cb-only", plan_spec, [route_cb], status="completed", origin="codebuddy")
                m_cb.results["t1"] = TaskResult(task_id="t1", status="completed", worker="codebuddy", model="fast-model")
                cb_store.save_manifest(m_cb)

                m_agy = agy_store.init_run("run-agy-only", plan_spec, [route_agy], status="completed", origin="antigravity")
                m_agy.results["t1"] = TaskResult(
                    task_id="t1", status="completed", worker="antigravity", model="gemini-flash"
                )
                agy_store.save_manifest(m_agy)

                out_list_cb = io.StringIO()
                with redirect_stdout(out_list_cb):
                    self.assertEqual(cli_main(["list", "--origin", "codebuddy", "--json"]), 0)
                cb_runs = json.loads(out_list_cb.getvalue())
                self.assertEqual([r["run_id"] for r in cb_runs], ["run-cb-only"])

                out_list_agy = io.StringIO()
                with redirect_stdout(out_list_agy):
                    self.assertEqual(cli_main(["list", "--origin", "antigravity", "--json"]), 0)
                agy_runs = json.loads(out_list_agy.getvalue())
                self.assertEqual([r["run_id"] for r in agy_runs], ["run-agy-only"])

                # status / inspect / handoff see own origin run, and fail on other origin run
                out_stat = io.StringIO()
                with redirect_stdout(out_stat):
                    self.assertEqual(cli_main(["status", "run-cb-only", "--origin", "codebuddy", "--json"]), 0)
                self.assertEqual(json.loads(out_stat.getvalue())["run_id"], "run-cb-only")

                err_stat = io.StringIO()
                with redirect_stderr(err_stat):
                    rc_other = cli_main(["status", "run-cb-only", "--origin", "antigravity"])
                self.assertEqual(rc_other, 1)
                self.assertIn("not found", err_stat.getvalue())
                self.assertIn("--origin codebuddy", err_stat.getvalue())

                out_insp = io.StringIO()
                with redirect_stdout(out_insp):
                    self.assertEqual(cli_main(["inspect", "run-agy-only", "--origin", "antigravity", "--json"]), 0)
                self.assertEqual(json.loads(out_insp.getvalue())["run_id"], "run-agy-only")

                out_hand = io.StringIO()
                with redirect_stdout(out_hand):
                    self.assertEqual(cli_main(["handoff", "run-cb-only", "--origin", "codebuddy"]), 0)
                self.assertIn("run-cb-only", out_hand.getvalue())

                # 4. CLI migrate-origins --dry-run and real run
                _make_legacy_run(home, "run-legacy-cli", manifest_origin="")
                out_mig_dry = io.StringIO()
                with redirect_stdout(out_mig_dry):
                    rc_dry = cli_main(["migrate-origins", "--dry-run", "--json"])
                self.assertEqual(rc_dry, 0)
                dry_payload = json.loads(out_mig_dry.getvalue())
                self.assertEqual(dry_payload["summary"]["runs_total"], 1)
                self.assertTrue((home / "runs" / "run-legacy-cli").is_dir())

                out_mig = io.StringIO()
                with redirect_stdout(out_mig):
                    rc_mig = cli_main(["migrate-origins", "--default-origin", "unknown"])
                self.assertEqual(rc_mig, 0)
                self.assertIn("run-legacy-cli", out_mig.getvalue())
                self.assertTrue((home / "runs" / "unknown" / "run-legacy-cli" / "manifest.json").is_file())

                # Verify invalid default-origin fails cleanly
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc_bad = cli_main(["migrate-origins", "--default-origin", "../x"])
                self.assertNotEqual(rc_bad, 0)
                self.assertIn("Invalid origin identifier", err_buf.getvalue())

    def test_non_dry_run_creates_backup_and_restore_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            _write_json(home / "config.json", {"marker": "before-migrate"})
            _write_json(home / "configs" / "cursor.json", {"allowed_workers": ["cursor"]})
            _make_legacy_run(home, "run-bak", manifest_origin="cursor")

            report = migrate_origins(home_override=home, dry_run=False)

            backup_path = report["backup_path"]
            self.assertIsInstance(backup_path, str)
            self.assertTrue(backup_path)
            backup = Path(backup_path)
            self.assertEqual(backup.parent.resolve(), (home / "backups").resolve())
            self.assertTrue((backup / "backup.json").is_file())
            self.assertEqual(
                json.loads((backup / "config.json").read_text(encoding="utf-8"))["marker"],
                "before-migrate",
            )
            self.assertEqual(
                json.loads((backup / "configs" / "cursor.json").read_text(encoding="utf-8"))["allowed_workers"],
                ["cursor"],
            )
            # Snapshot is taken before the move, so the legacy manifest path is in the backup.
            self.assertTrue((backup / "runs" / "run-bak" / "manifest.json").is_file())
            self.assertEqual(report["restore_hint"], f"castrun restore-backup {backup_path}")
            self.assertTrue((home / "runs" / "cursor" / "run-bak" / "manifest.json").is_file())
            self.assertFalse((home / "runs" / "run-bak").exists())

            _make_legacy_run(home, "run-cli-hint", manifest_origin="antigravity")
            env_patch = {"CASTRUN_HOME": str(home)}
            with patch.dict(os.environ, env_patch, clear=False):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli_main(["migrate-origins", "--default-origin", "unknown"])
                self.assertEqual(rc, 0)
                text = out.getvalue()
                self.assertIn("迁移前备份", text)
                self.assertIn(str(home / "backups"), text)
                self.assertIn("castrun restore-backup", text)
                self.assertTrue((home / "runs" / "antigravity" / "run-cli-hint" / "manifest.json").is_file())

    def test_dry_run_writes_no_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            _write_json(home / "config.json", {"marker": "dry"})
            _make_legacy_run(home, "run-dry", manifest_origin="cursor")

            report = migrate_origins(home_override=home, dry_run=True)

            self.assertIsNone(report["backup_path"])
            self.assertIsNone(report["restore_hint"])
            self.assertFalse((home / "backups").exists())
            self.assertTrue((home / "runs" / "run-dry" / "manifest.json").is_file())
            self.assertFalse((home / "runs" / "cursor" / "run-dry").exists())

    def test_create_backup_false_writes_no_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            _write_json(home / "config.json", {"marker": "nobackup"})
            _write_json(home / "configs" / "cursor.json", {"allowed_workers": ["cursor"]})
            _make_legacy_run(home, "run-nobackup", manifest_origin="cursor")

            report = migrate_origins(home_override=home, dry_run=False, create_backup=False)

            self.assertIsNone(report["backup_path"])
            self.assertIsNone(report["restore_hint"])
            self.assertFalse((home / "backups").exists())
            self.assertTrue((home / "runs" / "cursor" / "run-nobackup" / "manifest.json").is_file())

            env_patch = {"CASTRUN_HOME": str(home)}
            with patch.dict(os.environ, env_patch, clear=False):
                _make_legacy_run(home, "run-nobackup-cli", manifest_origin="antigravity")
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli_main(["migrate-origins", "--no-backup", "--json"])
                self.assertEqual(rc, 0)
                payload = json.loads(out.getvalue())
                self.assertIsNone(payload["backup_path"])
                self.assertIsNone(payload["restore_hint"])
                self.assertFalse((home / "backups").exists())
                self.assertTrue((home / "runs" / "antigravity" / "run-nobackup-cli" / "manifest.json").is_file())

    def test_restore_backup_cli_restores_config_and_origin_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            _write_json(home / "config.json", {"marker": "original-config"})
            _write_json(home / "configs" / "cursor.json", {"allowed_workers": ["cursor"]})
            _write_json(home / "configs" / "codebuddy.json", {"allowed_workers": ["codebuddy"]})
            _make_legacy_run(home, "run-restore", manifest_origin="cursor")

            report = migrate_origins(home_override=home, dry_run=False)
            backup_path = report["backup_path"]
            self.assertIsInstance(backup_path, str)

            _write_json(home / "config.json", {"marker": "mutated"})
            (home / "configs" / "cursor.json").unlink()
            _write_json(home / "configs" / "codebuddy.json", {"allowed_workers": ["mutated"]})

            env_patch = {"CASTRUN_HOME": str(home)}
            with patch.dict(os.environ, env_patch, clear=False):
                out_json = io.StringIO()
                with redirect_stdout(out_json):
                    rc = cli_main(["restore-backup", backup_path, "--json"])
                self.assertEqual(rc, 0)
                payload = json.loads(out_json.getvalue())
                self.assertIn("config.json", payload["restored_files"])
                self.assertIn("configs/cursor.json", payload["restored_files"])
                self.assertIn("configs/codebuddy.json", payload["restored_files"])

                _write_json(home / "config.json", {"marker": "mutated-again"})
                (home / "configs" / "cursor.json").unlink()
                out_text = io.StringIO()
                with redirect_stdout(out_text):
                    rc_text = cli_main(["restore-backup", backup_path])
                self.assertEqual(rc_text, 0)
                text = out_text.getvalue()
                self.assertIn("config.json", text)
                self.assertIn("configs/cursor.json", text)
                self.assertIn("configs/codebuddy.json", text)

            self.assertEqual(
                json.loads((home / "config.json").read_text(encoding="utf-8"))["marker"],
                "original-config",
            )
            self.assertEqual(
                json.loads((home / "configs" / "cursor.json").read_text(encoding="utf-8"))["allowed_workers"],
                ["cursor"],
            )
            self.assertEqual(
                json.loads((home / "configs" / "codebuddy.json").read_text(encoding="utf-8"))["allowed_workers"],
                ["codebuddy"],
            )

    def test_migrate_english_locale_has_no_chinese(self) -> None:
        import re

        cjk_re = re.compile(r"[\u4e00-\u9fff]")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            plan_dir = _make_legacy_plan(home, "app")
            plan_slug = str(plan_dir / "20261201-feat")
            _make_legacy_run(
                home,
                "run-en",
                manifest_origin="cursor",
                plan_ref=plan_slug,
                with_worktree=True,
            )
            _make_legacy_run(home, "run-live", manifest_origin="cursor", runner_pid=os.getpid())
            _make_legacy_run(home, "run-dup", manifest_origin="antigravity")
            dup_dst = home / "runs" / "antigravity" / "run-dup"
            dup_dst.mkdir(parents=True, exist_ok=True)
            _write_json(dup_dst / "manifest.json", {"sentinel": True})

            with use_lang("en"):
                dry_report = migrate_origins(home_override=home, dry_run=True)
                dry_text = format_migration_report(dry_report)
                self.assertIn("dry-run", dry_text)
                self.assertIsNone(cjk_re.search(dry_text), msg=dry_text)
                for bucket in ("skipped", "warnings", "errors"):
                    for item in dry_report[bucket]:
                        self.assertIsNone(cjk_re.search(item["message"]), msg=item["message"])

                exec_report = migrate_origins(home_override=home, dry_run=False)
                exec_text = format_migration_report(exec_report)
                self.assertIn("Migration complete", exec_text)
                self.assertIsNone(cjk_re.search(exec_text), msg=exec_text)
                for bucket in ("skipped", "warnings", "errors"):
                    for item in exec_report[bucket]:
                        self.assertIsNone(cjk_re.search(item["message"]), msg=item["message"])

            # Empty idempotent report in English
            empty_home = Path(tmp).resolve() / ".castrun-empty"
            empty_home.mkdir(parents=True, exist_ok=True)
            with use_lang("en"):
                empty_report = migrate_origins(home_override=empty_home, dry_run=False)
                empty_text = format_migration_report(empty_report)
                self.assertIn("Nothing to migrate", empty_text)
                self.assertIsNone(cjk_re.search(empty_text), msg=empty_text)


if __name__ == "__main__":
    unittest.main()
