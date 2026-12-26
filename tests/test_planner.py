"""Unit and integration tests for 6 role presets, planner module, and engine role/external-dir support."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun.config import DEFAULT_CONFIG, get_plans_dir, init_origin_config, load_config, save_config
from castrun.engine import DispatcherEngine, apply_role_defaults
from castrun.i18n import use_lang
from castrun.models import PlanSpec, QuotaBucket, QuotaGroup, QuotaSnapshot, RouteDecision, TaskSpec
from castrun.origin import resolve_origin
from castrun.planner import (
    _resolve_task_write_repo_keys,
    _task_write_repo_keys,
    build_planner_plan,
    build_planner_prompt,
    default_plan_out_dir,
    slugify_name,
    validate_serial_exec_plan,
    workspace_dir_key,
)
from castrun.runners.base import ProcessResult


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "main.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/main.py"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


def _healthy_agy_quota() -> QuotaSnapshot:
    return QuotaSnapshot(
        agy_groups=[
            QuotaGroup(
                name="Gemini Models",
                buckets=[QuotaBucket(id="g-w", window="weekly", remaining_fraction=0.90)],
            ),
            QuotaGroup(
                name="Claude and GPT models",
                buckets=[QuotaBucket(id="c-w", window="weekly", remaining_fraction=0.90)],
            ),
        ]
    )


class TestModelsAndConfigRoles(unittest.TestCase):
    def test_models_role_fields_and_legacy_json_compat(self) -> None:
        legacy_task = TaskSpec.from_dict({"id": "t1", "prompt": "hi", "workspace": "/tmp/ws"})
        self.assertIsNone(legacy_task.role)

        role_task = TaskSpec.from_dict(
            {"id": "t2", "prompt": "hi", "workspace": "/tmp/ws", "role": "  builder  "}
        )
        self.assertEqual(role_task.role, "builder")
        self.assertEqual(role_task.to_dict()["role"], "builder")

        legacy_route = RouteDecision.from_dict(
            {
                "task_id": "t1",
                "track": "default",
                "worker": "antigravity",
                "model": "gemini-flash",
                "agy_pool": "Gemini Models",
                "isolation": "direct",
                "reason": "ok",
                "workspace_path": "/tmp/ws",
                "primary_repo": "/tmp/ws",
            }
        )
        self.assertIsNone(legacy_route.role)
        self.assertIsNone(legacy_route.role_label)

        role_route = RouteDecision.from_dict(
            {
                **legacy_route.to_dict(),
                "role": "qa",
                "role_label": "找茬测开",
            }
        )
        self.assertEqual(role_route.role, "qa")
        self.assertEqual(role_route.role_label, "找茬测开")

    def test_planner_track_get_plans_dir_and_six_roles_contract(self) -> None:
        planner_track = DEFAULT_CONFIG["tracks"]["planner"]
        self.assertEqual(planner_track["preferred_workers"], ["antigravity"])
        self.assertIs(planner_track["allow_auto_escalate"], False)
        self.assertEqual(planner_track["default_profile"], "balanced")
        self.assertNotIn("gemini-cli", planner_track["preferred_workers"])

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            self.assertEqual(get_plans_dir(home), home / "plans")

        roles = DEFAULT_CONFIG["roles"]
        expected_labels = {
            "scout": "代码摸底员",
            "planner": "技术架构师",
            "builder": "一线搬砖侠",
            "qa": "找茬测开",
            "chief": "救火大队长",
            "reviewer": "终审主程",
        }
        self.assertEqual({k: v["label"] for k, v in roles.items()}, expected_labels)
        self.assertEqual(roles["scout"]["profile"], "fast")
        self.assertIs(roles["scout"]["read_only"], True)
        self.assertEqual(roles["planner"]["worker"], "antigravity")
        self.assertEqual(roles["planner"]["track"], "planner")
        self.assertEqual(roles["planner"]["profile"], "balanced")
        self.assertEqual(roles["builder"]["profile"], "fast")
        self.assertEqual(roles["builder"]["isolation"], "direct")
        self.assertEqual(roles["qa"]["resource_locks"], ["browser"])
        self.assertEqual(roles["chief"]["track"], "hard")
        self.assertEqual(roles["chief"]["profile"], "strong")
        self.assertIs(roles["chief"]["read_only"], False)
        self.assertEqual(roles["reviewer"]["profile"], "balanced")
        self.assertIs(roles["reviewer"]["read_only"], True)

        example = json.loads(
            (Path(__file__).resolve().parents[1] / "config.example.json").read_text(encoding="utf-8")
        )
        self.assertEqual(example["tracks"]["planner"], DEFAULT_CONFIG["tracks"]["planner"])
        self.assertEqual(example["roles"], DEFAULT_CONFIG["roles"])


class TestPlannerCore(unittest.TestCase):
    def test_workspace_dir_key_and_slugify(self) -> None:
        self.assertEqual(
            workspace_dir_key("/Users/demo/Work/team/sample-portal", home_dir="/Users/demo"),
            "work_team_sample-portal",
        )
        self.assertEqual(
            workspace_dir_key(
                "/Users/demo/Work/team/sample-frontend.code-workspace",
                home_dir="/Users/demo",
            ),
            "work_team_sample-frontend",
        )
        self.assertEqual(
            workspace_dir_key("~/Projects/castrun", home_dir="/Users/demo"),
            "projects_castrun",
        )
        self.assertEqual(
            workspace_dir_key("/opt/Work/My-App/app.code-workspace", home_dir="/Users/demo"),
            "opt_work_my-app_app",
        )
        self.assertEqual(workspace_dir_key("/", home_dir="/Users/demo"), "workspace")

        self.assertEqual(slugify_name("Add Dark Mode Toggle!"), "add-dark-mode-toggle")
        self.assertEqual(slugify_name("两段式 Planner 拆解\n第二行忽略"), "两段式-planner-拆解")
        self.assertEqual(slugify_name("   !!!   "), "plan")
        long_slug = slugify_name("a" * 60, max_len=20)
        self.assertLessEqual(len(long_slug), 20)

    def test_build_planner_prompt_and_plan_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fake_home = root / "home"
            repo_a = fake_home / "Work" / "team" / "sample-portal"
            repo_b = fake_home / "Work" / "team" / "sample-admin"
            _init_git_repo(repo_a)
            _init_git_repo(repo_b)
            ws_file = fake_home / "Work" / "team" / "sample-frontend.code-workspace"
            ws_file.write_text(
                json.dumps({"folders": [{"path": str(repo_a)}, {"path": str(repo_b)}]}),
                encoding="utf-8",
            )
            disp_home = root / ".castrun"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg, home_override=disp_home)

            plan, out_dir = build_planner_plan(
                workspace=str(ws_file),
                requirement="Add login SMS countdown",
                home_override=disp_home,
                today="20261203",
                home_dir=fake_home,
                exec_worker="codebuddy",
                exec_profile="fast",
                max_tasks=4,
            )
            expected_origin = resolve_origin(None)
            expected_out = (
                disp_home
                / "plans"
                / expected_origin
                / "work_team_sample-frontend"
                / "20261203-add-login-sms-countdown"
            )
            self.assertEqual(out_dir, expected_out)
            self.assertEqual(len(plan.tasks), 1)

            task = plan.tasks[0]
            self.assertEqual(task.role, "planner")
            self.assertEqual(task.worker, "antigravity")
            self.assertEqual(task.track, "planner")
            self.assertEqual(task.profile, "balanced")
            self.assertEqual(task.isolation, "direct")
            self.assertEqual(task.write_repos, [str(expected_out)])
            self.assertEqual(task.read_repos, ["sample-portal", "sample-admin"])
            self.assertFalse(task.read_only)

            # Prompt guidance checks
            self.assertIn("depends_on", task.prompt)
            self.assertIn('"isolation": "direct"', task.prompt)
            self.assertIn("worktree", task.prompt)
            self.assertIn("owned_paths", task.prompt)
            self.assertIn("builder", task.prompt)
            self.assertIn("chief", task.prompt)
            self.assertIn("codebuddy", task.prompt)
            self.assertIn("不超过 4 个", task.prompt)

            # Custom out_dir & profile override
            custom_out = root / "custom-plan-out"
            plan2, out_dir2 = build_planner_plan(
                workspace=str(repo_a),
                requirement="Refactor auth",
                home_override=disp_home,
                out_dir=custom_out,
                profile="strong",
            )
            self.assertEqual(out_dir2, custom_out.resolve())
            self.assertEqual(plan2.tasks[0].profile, "strong")
            self.assertEqual(plan2.tasks[0].write_repos, [str(custom_out.resolve())])
            self.assertEqual(plan2.tasks[0].read_repos, ["sample-portal"])

    def test_build_planner_plan_origin_bucketing_and_codebuddy_role(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fake_home = root / "home"
            repo = fake_home / "Projects" / "demo-app"
            _init_git_repo(repo)
            disp_home = root / ".castrun"
            save_config(copy.deepcopy(DEFAULT_CONFIG), home_override=disp_home)
            init_origin_config("codebuddy", home_override=disp_home)

            # CodeBuddy origin loads configs/codebuddy.json overlay and buckets under plans/codebuddy/
            plan_cb, out_cb = build_planner_plan(
                workspace=str(repo),
                requirement="Split auth module",
                home_override=disp_home,
                today="20261203",
                home_dir=fake_home,
                origin="codebuddy",
            )
            self.assertEqual(
                out_cb,
                disp_home / "plans" / "codebuddy" / "projects_demo-app" / "20261203-split-auth-module",
            )
            task_cb = plan_cb.tasks[0]
            self.assertEqual(task_cb.role, "planner")
            self.assertEqual(task_cb.worker, "codebuddy")
            self.assertEqual(task_cb.track, "self")
            self.assertEqual(task_cb.profile, "balanced")
            self.assertEqual(task_cb.write_repos, [str(out_cb)])

            # Explicit profile overrides roles.planner.profile
            plan_cb_strong, _ = build_planner_plan(
                workspace=str(repo),
                requirement="Split auth module",
                home_override=disp_home,
                today="20261203",
                home_dir=fake_home,
                origin="codebuddy",
                profile="strong",
            )
            self.assertEqual(plan_cb_strong.tasks[0].profile, "strong")

            # Explicit cursor origin buckets under plans/cursor/ while keeping base planner role
            plan_cur, out_cur = build_planner_plan(
                workspace=str(repo),
                requirement="Split auth module",
                home_override=disp_home,
                today="20261203",
                home_dir=fake_home,
                origin="cursor",
            )
            self.assertEqual(
                out_cur,
                disp_home / "plans" / "cursor" / "projects_demo-app" / "20261203-split-auth-module",
            )
            self.assertEqual(plan_cur.tasks[0].worker, "antigravity")
            self.assertEqual(plan_cur.tasks[0].track, "planner")

            # Role without worker/track falls back to None and cfg['default_track']
            custom_cfg = copy.deepcopy(DEFAULT_CONFIG)
            custom_cfg["default_track"] = "custom-default"
            custom_cfg["roles"]["planner"] = {"label": "架构师", "profile": "fast"}
            plan_custom, _ = build_planner_plan(
                workspace=str(repo),
                requirement="Fallback check",
                config=custom_cfg,
                home_override=disp_home,
                today="20261203",
                home_dir=fake_home,
                origin="antigravity",
            )
            self.assertIsNone(plan_custom.tasks[0].worker)
            self.assertEqual(plan_custom.tasks[0].track, "custom-default")
            self.assertEqual(plan_custom.tasks[0].profile, "fast")

            # default_plan_out_dir respects explicit origin directly
            from castrun.workspace import resolve_target

            ws_info = resolve_target(str(repo), custom_cfg)
            self.assertEqual(
                default_plan_out_dir(
                    str(repo),
                    ws_info,
                    "Direct Check",
                    home_override=disp_home,
                    today="20261203",
                    home_dir=fake_home,
                    origin="codebuddy",
                ),
                disp_home / "plans" / "codebuddy" / "projects_demo-app" / "20261203-direct-check",
            )

    def test_validate_serial_exec_plan_errors_and_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            _init_git_repo(repo)

            # 1. Valid strict serial plan
            valid_data = {
                "run_name": "serial-ok",
                "tasks": [
                    {
                        "id": "t1",
                        "role": "builder",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["src/a.py"],
                        "prompt": "implement a",
                    },
                    {
                        "id": "t2",
                        "role": "reviewer",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": ["t1"],
                        "owned_paths": [],
                        "prompt": "review a",
                    },
                ],
            }
            valid_file = root / "plan-exec.json"
            valid_file.write_text(json.dumps(valid_data), encoding="utf-8")
            res = validate_serial_exec_plan(valid_file)
            self.assertTrue(res["ok"], res["errors"])
            self.assertEqual(res["errors"], [])
            # reviewer has read_only preset -> should NOT trigger missing_owned_paths
            self.assertEqual(res["warnings"], [])

            # 2. Missing file & broken JSON
            self.assertEqual(
                validate_serial_exec_plan(root / "missing.json")["errors"][0]["code"],
                "invalid_json",
            )
            bad_json = root / "bad.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            self.assertEqual(validate_serial_exec_plan(bad_json)["errors"][0]["code"], "invalid_json")

            # 3. Empty tasks
            empty_res = validate_serial_exec_plan({"run_name": "e", "tasks": []})
            self.assertFalse(empty_res["ok"])
            self.assertEqual(empty_res["errors"][0]["code"], "empty_tasks")

            # 4. Forbidden worktree + invalid role + concurrent same-repo write
            bad_serial = {
                "run_name": "bad",
                "tasks": [
                    {
                        "id": "t1",
                        "role": "builder",
                        "workspace": str(repo),
                        "isolation": "worktree",
                        "depends_on": [],
                        "owned_paths": ["src/a.py"],
                        "prompt": "one",
                    },
                    {
                        "id": "t2",
                        "role": "nonexistent_role",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["src/a.py"],
                        "prompt": "two",
                    },
                ],
            }
            bad_res = validate_serial_exec_plan(bad_serial)
            self.assertFalse(bad_res["ok"])
            err_codes = {e["code"] for e in bad_res["errors"]}
            self.assertIn("worktree_forbidden", err_codes)
            self.assertIn("invalid_role", err_codes)
            self.assertIn("concurrent_same_repo", err_codes)

            warn_codes = {w["code"] for w in bad_res["warnings"]}
            self.assertIn("overlapping_owned_paths", warn_codes)

            # 5. Parallel read-only scouts allowed without concurrent_same_repo
            ro_parallel = {
                "run_name": "ro",
                "tasks": [
                    {
                        "id": "s1",
                        "role": "scout",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "prompt": "read module a",
                    },
                    {
                        "id": "s2",
                        "role": "scout",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "prompt": "read module b",
                    },
                ],
            }
            ro_res = validate_serial_exec_plan(ro_parallel)
            self.assertTrue(ro_res["ok"], ro_res["errors"])

            # 6. Overlapping owned_paths + merged analyze_plan_risks warnings
            risky_serial = {
                "run_name": "risky",
                "tasks": [
                    {
                        "id": "r1",
                        "role": "builder",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["src/app.py", "src/view.ts"],
                        "prompt": "mixed stack",
                    },
                    {
                        "id": "r2",
                        "role": "builder",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": ["r1"],
                        "owned_paths": [
                            "src/app.py",
                            "a.py",
                            "b.py",
                            "c.py",
                            "d.py",
                            "e.py",
                            "f.py",
                        ],
                        "prompt": "overlap and too many",
                    },
                ],
            }
            risky_res = validate_serial_exec_plan(risky_serial)
            self.assertTrue(risky_res["ok"], risky_res["errors"])
            risky_warn_codes = {w["code"] for w in risky_res["warnings"]}
            self.assertIn("overlapping_owned_paths", risky_warn_codes)
            self.assertIn("cross_stack_owned_paths", risky_warn_codes)
            self.assertIn("too_many_owned_paths", risky_warn_codes)

            # 7. Dependency cycle detection
            cyclic = {
                "run_name": "cycle",
                "tasks": [
                    {
                        "id": "c1",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": ["c2"],
                        "owned_paths": ["a.py"],
                        "prompt": "a",
                    },
                    {
                        "id": "c2",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": ["c1"],
                        "owned_paths": ["b.py"],
                        "prompt": "b",
                    },
                ],
            }
            cyc_res = validate_serial_exec_plan(cyclic)
            self.assertFalse(cyc_res["ok"])
            self.assertIn("dependency_cycle", {e["code"] for e in cyc_res["errors"]})

    def test_validate_unresolved_workspace_and_context_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fake_home = root / "home"
            fake_home.mkdir()
            repo_a = root / "repo_a"
            repo_b = root / "repo_b"
            _init_git_repo(repo_a)
            _init_git_repo(repo_b)
            ws_file = root / "multi.code-workspace"
            ws_file.write_text(
                json.dumps({"folders": [{"path": str(repo_a)}, {"path": str(repo_b)}]}),
                encoding="utf-8",
            )

            # 1. _task_write_repo_keys preserves signature & fallback behavior
            missing_ws = str(root / "nonexistent-ws")
            fallback_task = TaskSpec(id="u1", prompt="x", workspace=missing_ws)
            self.assertEqual(_task_write_repo_keys(fallback_task, DEFAULT_CONFIG), {f"{missing_ws}::*"})
            keys_resolved, reason = _resolve_task_write_repo_keys(fallback_task, DEFAULT_CONFIG)
            self.assertEqual(keys_resolved, {f"{missing_ws}::*"})
            self.assertIsNotNone(reason)

            fallback_with_repos = TaskSpec(
                id="u2",
                prompt="x",
                workspace=missing_ws,
                write_repos=["sub", str(repo_a)],
            )
            self.assertEqual(
                _task_write_repo_keys(fallback_with_repos, DEFAULT_CONFIG),
                {f"{missing_ws}::sub", str(repo_a.resolve())},
            )

            # 2. Unresolved workspace emits unresolved_workspace warning and keeps concurrency check
            unresolved_plan = {
                "run_name": "unresolved-ws",
                "tasks": [
                    {
                        "id": "t1",
                        "role": "builder",
                        "workspace": missing_ws,
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["a.py"],
                        "prompt": "one",
                    },
                    {
                        "id": "t2",
                        "role": "builder",
                        "workspace": missing_ws,
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["b.py"],
                        "prompt": "two",
                    },
                ],
            }
            ures = validate_serial_exec_plan(unresolved_plan)
            self.assertFalse(ures["ok"])
            self.assertIn("concurrent_same_repo", {e["code"] for e in ures["errors"]})
            unresolved_warns = [w for w in ures["warnings"] if w["code"] == "unresolved_workspace"]
            self.assertEqual({w["task_id"] for w in unresolved_warns}, {"t1", "t2"})

            # Unknown write_repos inside a valid workspace also emits unresolved_workspace
            bad_repo_plan = {
                "run_name": "bad-write-repo",
                "tasks": [
                    {
                        "id": "t1",
                        "role": "builder",
                        "workspace": str(ws_file),
                        "write_repos": ["no_such_repo"],
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["a.py"],
                        "prompt": "one",
                    }
                ],
            }
            bres = validate_serial_exec_plan(bad_repo_plan)
            self.assertTrue(bres["ok"], bres["errors"])
            self.assertIn("unresolved_workspace", {w["code"] for w in bres["warnings"]})

            # 3. context_files existence checks: absolute, ~, relative to workspace & write_repos
            abs_ctx = root / "abs-brief.md"
            abs_ctx.write_text("# abs\n", encoding="utf-8")
            tilde_ctx = fake_home / "tilde-brief.md"
            tilde_ctx.write_text("# tilde\n", encoding="utf-8")
            ws_rel_ctx = root / "ws-shared.md"
            ws_rel_ctx.write_text("# ws rel\n", encoding="utf-8")
            repo_b_ctx = repo_b / "docs" / "b-brief.md"
            repo_b_ctx.parent.mkdir(parents=True, exist_ok=True)
            repo_b_ctx.write_text("# repo b\n", encoding="utf-8")
            dir_not_file = root / "ctx-dir"
            dir_not_file.mkdir()

            ctx_ok_plan = {
                "run_name": "ctx-ok",
                "tasks": [
                    {
                        "id": "t-ctx-ok",
                        "role": "builder",
                        "workspace": str(ws_file),
                        "write_repos": ["repo_b"],
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["src/main.py"],
                        "context_files": [
                            str(abs_ctx),
                            "~/tilde-brief.md",
                            "ws-shared.md",
                            "docs/b-brief.md",
                        ],
                        "prompt": "all context files exist",
                    }
                ],
            }
            with patch.dict(os.environ, {"HOME": str(fake_home)}):
                ok_res = validate_serial_exec_plan(ctx_ok_plan)
            self.assertTrue(ok_res["ok"], ok_res["errors"])
            self.assertEqual(ok_res["warnings"], [])

            # Missing absolute, missing ~, missing relative, and directory path all emit missing_context_file
            ctx_missing_plan = {
                "run_name": "ctx-missing",
                "tasks": [
                    {
                        "id": "t-ctx-miss",
                        "role": "builder",
                        "workspace": str(ws_file),
                        "write_repos": ["repo_b"],
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["src/main.py"],
                        "context_files": [
                            str(root / "missing-abs.md"),
                            "~/missing-tilde.md",
                            "docs/missing-rel.md",
                            str(dir_not_file),
                        ],
                        "prompt": "missing context files",
                    }
                ],
            }
            with patch.dict(os.environ, {"HOME": str(fake_home)}):
                miss_res = validate_serial_exec_plan(ctx_missing_plan)
            self.assertTrue(miss_res["ok"], miss_res["errors"])
            miss_warns = [w for w in miss_res["warnings"] if w["code"] == "missing_context_file"]
            self.assertEqual(len(miss_warns), 4)
            self.assertTrue(all(w["task_id"] == "t-ctx-miss" for w in miss_warns))


class TestEngineRolesAndPlannerExecution(unittest.TestCase):
    def test_role_precedence_lock_dedup_and_route_labels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "app"
            _init_git_repo(repo)
            restricted_cfg = copy.deepcopy(DEFAULT_CONFIG)
            restricted_cfg["default_track"] = "restricted"
            restricted_cfg["tracks"]["restricted"] = {
                "isolated": True,
                "allow_auto_escalate": False,
                "preferred_workers": ["codebuddy"],
                "default_profile": "fast",
            }
            save_config(restricted_cfg, home_override=home)
            cfg = load_config(home)

            # Precedence unit checks: explicit task field > role preset > track default
            chief_override, chief_label = apply_role_defaults(
                TaskSpec(
                    id="c-override",
                    prompt="fix",
                    workspace=str(repo),
                    role="chief",
                    profile="balanced",
                    track="default",
                ),
                cfg,
            )
            self.assertEqual(chief_label, "救火大队长")
            self.assertEqual(chief_override.profile, "balanced")
            self.assertEqual(chief_override.track, "default")
            self.assertEqual(chief_override.isolation, "direct")

            qa_merged, qa_label = apply_role_defaults(
                TaskSpec(
                    id="qa-1",
                    prompt="e2e",
                    workspace=str(repo),
                    role="qa",
                    resource_locks=["db", "browser"],
                ),
                cfg,
            )
            self.assertEqual(qa_label, "找茬测开")
            self.assertEqual(qa_merged.resource_locks, ["browser", "db"])

            with self.assertRaises(ValueError):
                apply_role_defaults(
                    TaskSpec(id="bad", prompt="x", workspace=str(repo), role="unknown"),
                    cfg,
                )

            # Resolve plan with all roles (chained serially so no worktree upgrade)
            plan = PlanSpec(
                run_name="roles-resolve",
                tasks=[
                    TaskSpec(id="t-scout", prompt="read", workspace=str(repo), role="scout"),
                    TaskSpec(id="t-builder", prompt="code", workspace=str(repo), role="builder", depends_on=["t-scout"]),
                    TaskSpec(id="t-qa", prompt="e2e", workspace=str(repo), role="qa", depends_on=["t-builder"]),
                    TaskSpec(id="t-chief", prompt="hard fix", workspace=str(repo), role="chief", depends_on=["t-qa"]),
                    TaskSpec(id="t-reviewer", prompt="review", workspace=str(repo), role="reviewer", depends_on=["t-chief"]),
                    TaskSpec(id="t-planner", prompt="plan", workspace=str(repo), role="planner", depends_on=["t-reviewer"]),
                    TaskSpec(id="t-plain", prompt="plain", workspace=str(repo), depends_on=["t-planner"]),
                ],
            )
            engine = DispatcherEngine(home_override=home)
            with patch("castrun.engine.get_quota_snapshot", return_value=_healthy_agy_quota()):
                _, routes = engine.resolve_plan(plan)

            by_id = {r.task_id: r for r in routes}
            self.assertEqual((by_id["t-scout"].role, by_id["t-scout"].role_label), ("scout", "代码摸底员"))
            self.assertEqual(by_id["t-scout"].track, "restricted")
            self.assertEqual(by_id["t-scout"].worker, "codebuddy")

            self.assertEqual((by_id["t-builder"].role, by_id["t-builder"].role_label), ("builder", "一线搬砖侠"))
            self.assertEqual(by_id["t-builder"].worker, "codebuddy")

            self.assertEqual((by_id["t-qa"].role, by_id["t-qa"].role_label), ("qa", "找茬测开"))

            self.assertEqual((by_id["t-chief"].role, by_id["t-chief"].role_label), ("chief", "救火大队长"))
            self.assertEqual(by_id["t-chief"].track, "hard")
            self.assertEqual(by_id["t-chief"].worker, "antigravity")
            self.assertEqual(by_id["t-chief"].model, DEFAULT_CONFIG["models"]["antigravity"]["strong"][0])

            self.assertEqual((by_id["t-reviewer"].role, by_id["t-reviewer"].role_label), ("reviewer", "终审主程"))
            self.assertEqual(by_id["t-reviewer"].model, DEFAULT_CONFIG["models"]["codebuddy"]["balanced"])

            self.assertEqual((by_id["t-planner"].role, by_id["t-planner"].role_label), ("planner", "技术架构师"))
            self.assertEqual(by_id["t-planner"].track, "planner")
            self.assertEqual(by_id["t-planner"].worker, "antigravity")
            self.assertEqual(by_id["t-planner"].model, DEFAULT_CONFIG["models"]["antigravity"]["balanced"][0])

            self.assertIsNone(by_id["t-plain"].role)
            self.assertIsNone(by_id["t-plain"].role_label)

    def test_external_context_dirs_added_deduped_and_planner_read_only_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "biz-repo"
            _init_git_repo(repo)
            save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)

            # 1) External context_files parent directories are deduplicated into add_dirs
            ext_dir = home / "plans" / "biz-repo" / "20261203-demo"
            ext_dir.mkdir(parents=True, exist_ok=True)
            brief1 = ext_dir / "task-01-a.md"
            brief2 = ext_dir / "task-02-b.md"
            brief1.write_text("# brief 1\n", encoding="utf-8")
            brief2.write_text("# brief 2\n", encoding="utf-8")
            in_repo_doc = repo / "docs" / "spec.md"
            in_repo_doc.parent.mkdir(parents=True, exist_ok=True)
            in_repo_doc.write_text("# internal\n", encoding="utf-8")

            captured_ctx: list[dict] = []

            async def _fake_exec_stage2(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                captured_ctx.append(
                    {
                        "task_id": ctx.task_id,
                        "primary_dir": ctx.primary_dir,
                        "add_dirs": list(ctx.add_dirs),
                        "read_only": ctx.read_only,
                    }
                )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id="sess-ctx",
                    response_text="ok",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            engine = DispatcherEngine(home_override=home)
            stage2_plan = PlanSpec(
                run_name="stage2-ctx",
                tasks=[
                    TaskSpec(
                        id="s2",
                        role="builder",
                        workspace=str(repo),
                        isolation="direct",
                        context_files=[str(brief1), str(brief2), str(in_repo_doc)],
                        prompt="implement from external briefs",
                    )
                ],
            )
            with (
                patch("castrun.engine.get_quota_snapshot", return_value=_healthy_agy_quota()),
                patch("castrun.engine.execute_process", side_effect=_fake_exec_stage2),
            ):
                m2 = engine.run_plan(stage2_plan, run_id="run-stage2-ctx")

            self.assertEqual(m2.status, "completed")
            self.assertEqual(len(captured_ctx), 1)
            # ext_dir added exactly once; in_repo_doc parent NOT redundantly added
            self.assertEqual(captured_ctx[0]["add_dirs"], [str(ext_dir.resolve())])

            # 2) Stage-1 planner task: external non-git out_dir writable + biz repo read-only audited
            planner_plan, out_dir = build_planner_plan(
                workspace=str(repo),
                requirement="Design caching layer",
                home_override=home,
                today="20261203",
            )
            self.assertFalse(out_dir.exists())  # build_planner_plan stays pure

            planner_ctxs: list[dict] = []

            async def _fake_exec_planner_clean(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                planner_ctxs.append(
                    {
                        "worker": runner.worker_name,
                        "model": ctx.model,
                        "primary_dir": ctx.primary_dir,
                        "add_dirs": list(ctx.add_dirs),
                    }
                )
                # Write planner artifacts strictly inside out_dir
                p_dir = Path(ctx.primary_dir)
                (p_dir / "overview.md").write_text("# Overview\n", encoding="utf-8")
                (p_dir / "task-01-cache.md").write_text("# Task 1\n", encoding="utf-8")
                (p_dir / "plan-exec.json").write_text(
                    json.dumps({"run_name": "exec-cache", "tasks": []}), encoding="utf-8"
                )
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.2,
                    session_id="sess-plan",
                    response_text="planned",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.engine.get_quota_snapshot", return_value=_healthy_agy_quota()),
                patch("castrun.engine.execute_process", side_effect=_fake_exec_planner_clean),
            ):
                mp = engine.run_plan(planner_plan, run_id="run-planner-clean")

            self.assertEqual(mp.status, "completed")
            self.assertEqual(mp.routes[0].role, "planner")
            self.assertEqual(mp.routes[0].role_label, "技术架构师")
            self.assertEqual(mp.routes[0].workspace_path, str(repo.resolve()))
            self.assertEqual(mp.routes[0].primary_repo, str(out_dir))
            self.assertEqual(planner_ctxs[0]["worker"], "antigravity")
            self.assertEqual(planner_ctxs[0]["model"], DEFAULT_CONFIG["models"]["antigravity"]["balanced"][0])
            self.assertEqual(planner_ctxs[0]["primary_dir"], str(out_dir))
            self.assertIn(str(repo.resolve()), planner_ctxs[0]["add_dirs"])

            res_clean = mp.results["plan-analyze"]
            self.assertEqual(res_clean.read_repo_violations, {})
            self.assertEqual(res_clean.out_of_bounds_files, {})
            self.assertEqual(
                res_clean.changed_files.get(out_dir.name),
                ["overview.md", "plan-exec.json", "task-01-cache.md"],
            )

            # 3) If planner accidentally mutates the read-only business repo, read_repo_violations flags it
            async def _fake_exec_planner_dirty(runner, ctx, events_path, stderr_path, resume_session_id=None):
                events_path.parent.mkdir(parents=True, exist_ok=True)
                events_path.write_text('{"ok":true}\n', encoding="utf-8")
                stderr_path.write_text("", encoding="utf-8")
                (repo / "src" / "main.py").write_text("X = 999\n", encoding="utf-8")
                return ProcessResult(
                    exit_code=0,
                    duration_seconds=0.1,
                    session_id="sess-plan-dirty",
                    response_text="oops",
                    filtered_stderr="",
                    rate_limited=False,
                    is_error=False,
                )

            with (
                patch("castrun.engine.get_quota_snapshot", return_value=_healthy_agy_quota()),
                patch("castrun.engine.execute_process", side_effect=_fake_exec_planner_dirty),
            ):
                mp_dirty = engine.run_plan(planner_plan, run_id="run-planner-dirty")

            self.assertEqual(
                mp_dirty.results["plan-analyze"].read_repo_violations,
                {"biz-repo": ["src/main.py"]},
            )


class TestPlannerOptionalQaAndValidation(unittest.TestCase):
    def test_planner_prompt_default_forbids_qa_and_with_qa_injects_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "web-app"
            _init_git_repo(repo)
            out_dir = root / "plan-out"
            home = root / ".castrun"
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["qa"] = {
                **DEFAULT_CONFIG["qa"],
                "artifacts_dir": ".custom-qa",
                "tool": "playwright",
                "skill": "custom-qa-skill",
                "enable_mcp": True,
                "ready_timeout_seconds": 55,
            }
            save_config(cfg, home_override=home)

            # Default with_qa=False forbids automatic qa task insertion
            plan_default, _ = build_planner_plan(
                workspace=str(repo),
                requirement="Add user filter",
                home_override=home,
                out_dir=out_dir,
            )
            default_prompt = plan_default.tasks[0].prompt
            self.assertIn("禁止自动生成 `role: \"qa\"`", default_prompt)
            self.assertNotIn("末尾浏览器 QA 验收任务要求", default_prompt)
            self.assertNotIn('"dev_server":', default_prompt)

            # with_qa=True with qa_start_cmd merges cfg["qa"] and falls back ready_url -> qa_url
            plan_qa, _ = build_planner_plan(
                workspace=str(repo),
                requirement="Add user filter",
                home_override=home,
                out_dir=out_dir,
                with_qa=True,
                qa_url="http://127.0.0.1:5173/users",
                qa_entry="url",
                qa_level="L0+L1",
                qa_start_cmd="pnpm dev --port 5173",
                qa_ready_timeout=60,
            )
            qa_prompt = plan_qa.tasks[0].prompt
            self.assertIn("末尾浏览器 QA 验收任务要求", qa_prompt)
            self.assertIn('"role": "qa"', qa_prompt)
            self.assertIn('"isolation": "direct"', qa_prompt)
            self.assertIn('"read_only": false', qa_prompt)
            self.assertIn('".custom-qa/"', qa_prompt)
            self.assertIn('"resource_locks": ["browser"]', qa_prompt)
            self.assertIn('"enable_mcp": true', qa_prompt)
            self.assertIn("test -f .custom-qa/", qa_prompt)
            self.assertIn("/report.md", qa_prompt)
            self.assertIn('"verify_strict": true', qa_prompt)
            self.assertIn("playwright", qa_prompt)
            self.assertIn("custom-qa-skill", qa_prompt)
            self.assertIn('"start_cmd": "pnpm dev --port 5173"', qa_prompt)
            self.assertIn('"ready_url": "http://127.0.0.1:5173/users"', qa_prompt)
            self.assertIn('"ready_timeout_seconds": 60', qa_prompt)
            self.assertIn("只验收不改业务代码", qa_prompt)
            self.assertIn("禁止执行 L2 写库", qa_prompt)
            self.assertIn("遇登录门禁快速退出", qa_prompt)
            self.assertIn("不要重复向用户提问", qa_prompt)

            # with_qa=True with borrow entry & no start_cmd uses config default timeout and omits dev_server
            plan_borrow, _ = build_planner_plan(
                workspace=str(repo),
                requirement="Check dashboard",
                home_override=home,
                out_dir=out_dir,
                with_qa=True,
                qa_entry="borrow",
                qa_level="L0",
            )
            borrow_prompt = plan_borrow.tasks[0].prompt
            self.assertIn("qa_entry=borrow", borrow_prompt)
            self.assertIn("验收级别：`L0`", borrow_prompt)
            self.assertNotIn('"dev_server":', borrow_prompt)

    def test_validate_serial_exec_plan_qa_and_dev_server_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "app"
            _init_git_repo(repo)

            # 1. Valid trailing QA task with valid dev_server passes cleanly
            valid_qa_plan = {
                "run_name": "exec-with-qa",
                "tasks": [
                    {
                        "id": "impl",
                        "role": "builder",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["src/main.py"],
                        "prompt": "implement feature",
                    },
                    {
                        "id": "qa-verify",
                        "role": "qa",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "read_only": False,
                        "depends_on": ["impl"],
                        "owned_paths": [".qa-artifacts/"],
                        "resource_locks": ["browser"],
                        "dev_server": {
                            "start_cmd": "python3 -m http.server 8000",
                            "ready_url": "http://127.0.0.1:8000/",
                            "ready_timeout_seconds": 30,
                        },
                        "prompt": "执行 L0+L1 验收，禁止 L2 写库。",
                    },
                ],
            }
            ok_res = validate_serial_exec_plan(valid_qa_plan)
            self.assertTrue(ok_res["ok"], ok_res["errors"])
            self.assertEqual(ok_res["errors"], [])
            self.assertEqual(ok_res["warnings"], [])

            # 2. Invalid dev_server variants fail with invalid_dev_server
            bad_dev_servers: list[object] = [
                "pnpm dev",
                {"start_cmd": "   ", "ready_url": "http://127.0.0.1:5173"},
                {"start_cmd": "pnpm dev", "ready_url": "ftp://127.0.0.1:5173"},
                {"start_cmd": "pnpm dev", "ready_url": "http://127.0.0.1:5173", "ready_timeout_seconds": 0},
                {"start_cmd": "pnpm dev", "ready_url": "http://127.0.0.1:5173", "ready_timeout_seconds": True},
            ]
            for idx, bad_ds in enumerate(bad_dev_servers):
                res = validate_serial_exec_plan(
                    {
                        "run_name": f"bad-ds-{idx}",
                        "tasks": [
                            {
                                "id": "qa-1",
                                "role": "qa",
                                "workspace": str(repo),
                                "isolation": "direct",
                                "resource_locks": ["browser"],
                                "owned_paths": [".qa-artifacts/"],
                                "dev_server": bad_ds,
                                "prompt": "verify",
                            }
                        ],
                    }
                )
                self.assertFalse(res["ok"], f"case {idx} should fail")
                self.assertIn(
                    "invalid_dev_server",
                    {e["code"] for e in res["errors"]},
                    f"case {idx}: {res['errors']}",
                )

            # 3. QA worktree -> worktree_forbidden (not qa_invalid_isolation)
            wt_res = validate_serial_exec_plan(
                {
                    "run_name": "qa-wt",
                    "tasks": [
                        {
                            "id": "qa-wt",
                            "role": "qa",
                            "workspace": str(repo),
                            "isolation": "worktree",
                            "resource_locks": ["browser"],
                            "owned_paths": [".qa-artifacts/"],
                            "prompt": "verify",
                        }
                    ],
                }
            )
            wt_codes = {e["code"] for e in wt_res["errors"]}
            self.assertIn("worktree_forbidden", wt_codes)
            self.assertNotIn("qa_invalid_isolation", wt_codes)

            # 4. QA missing direct isolation, read_only=True, and missing browser lock
            bad_qa_res = validate_serial_exec_plan(
                {
                    "run_name": "qa-bad",
                    "tasks": [
                        {
                            "id": "qa-bad",
                            "role": "qa",
                            "workspace": str(repo),
                            "isolation": None,
                            "read_only": True,
                            "resource_locks": ["db"],
                            "owned_paths": [".qa-artifacts/"],
                            "prompt": "verify",
                        }
                    ],
                }
            )
            self.assertFalse(bad_qa_res["ok"])
            bad_qa_codes = {e["code"] for e in bad_qa_res["errors"]}
            self.assertIn("qa_invalid_isolation", bad_qa_codes)
            self.assertIn("qa_must_be_writable", bad_qa_codes)
            self.assertIn("qa_missing_browser_lock", bad_qa_codes)

            # 5. QA effective_read_only via role config also triggers qa_must_be_writable
            ro_cfg = copy.deepcopy(DEFAULT_CONFIG)
            ro_cfg["roles"]["qa"]["read_only"] = True
            ro_qa_res = validate_serial_exec_plan(
                {
                    "run_name": "qa-ro-role",
                    "tasks": [
                        {
                            "id": "qa-ro",
                            "role": "qa",
                            "workspace": str(repo),
                            "isolation": "direct",
                            "resource_locks": ["browser"],
                            "owned_paths": [".qa-artifacts/"],
                            "prompt": "verify",
                        }
                    ],
                },
                config=ro_cfg,
            )
            self.assertFalse(ro_qa_res["ok"])
            self.assertIn("qa_must_be_writable", {e["code"] for e in ro_qa_res["errors"]})

    def test_planner_validation_messages_and_prompt_bilingual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "app"
            _init_git_repo(repo)
            out_dir = root / "plan-out"
            home = root / ".castrun"
            save_config(copy.deepcopy(DEFAULT_CONFIG), home_override=home)

            # 1. Stage-1 system prompt stays single-source Chinese truth, with English response hint in `en`
            with use_lang("zh-CN"):
                plan_zh, _ = build_planner_plan(
                    workspace=str(repo),
                    requirement="Add health endpoint",
                    home_override=home,
                    out_dir=out_dir,
                )
            with use_lang("en"):
                plan_en, _ = build_planner_plan(
                    workspace=str(repo),
                    requirement="Add health endpoint",
                    home_override=home,
                    out_dir=out_dir,
                )

            prompt_zh = plan_zh.tasks[0].prompt
            prompt_en = plan_en.tasks[0].prompt
            self.assertIn("你是技术架构师（planner）", prompt_zh)
            self.assertIn("你是技术架构师（planner）", prompt_en)
            self.assertNotIn("Please respond in English.", prompt_zh)
            self.assertTrue(prompt_en.endswith("\n\nPlease respond in English."))

            # 2. Validation errors and warnings are localized in en vs zh-CN while preserving stable codes
            invalid_plan = {
                "run_name": "bilingual-check",
                "tasks": [
                    {
                        "id": "t1",
                        "role": "builder",
                        "workspace": str(repo),
                        "isolation": "worktree",
                        "depends_on": [],
                        "owned_paths": ["src/main.py"],
                        "context_files": ["docs/missing.md"],
                        "prompt": "first",
                    },
                    {
                        "id": "t2",
                        "role": "bad_role",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": ["src/main.py"],
                        "prompt": "second",
                    },
                    {
                        "id": "qa-1",
                        "role": "qa",
                        "workspace": str(repo),
                        "isolation": None,
                        "read_only": True,
                        "resource_locks": [],
                        "depends_on": ["missing-dep"],
                        "owned_paths": [".qa-artifacts/"],
                        "prompt": "verify",
                    },
                ],
            }

            with use_lang("en"):
                res_en = validate_serial_exec_plan(invalid_plan)
                missing_file_en = validate_serial_exec_plan(root / "nope.json")
                empty_en = validate_serial_exec_plan({"run_name": "empty", "tasks": []})
            with use_lang("zh-CN"):
                res_zh = validate_serial_exec_plan(invalid_plan)
                missing_file_zh = validate_serial_exec_plan(root / "nope.json")
                empty_zh = validate_serial_exec_plan({"run_name": "empty", "tasks": []})

            self.assertFalse(res_en["ok"])
            self.assertFalse(res_zh["ok"])

            en_errs = {e["code"]: e["message"] for e in res_en["errors"]}
            zh_errs = {e["code"]: e["message"] for e in res_zh["errors"]}
            self.assertEqual(set(en_errs.keys()), set(zh_errs.keys()))

            self.assertIn("forbid isolation='worktree'", en_errs["worktree_forbidden"])
            self.assertIn("禁止使用 isolation='worktree'", zh_errs["worktree_forbidden"])

            self.assertIn("Unknown role 'bad_role'", en_errs["invalid_role"])
            self.assertIn("未知角色 'bad_role'", zh_errs["invalid_role"])

            self.assertIn("references non-existent task 'missing-dep'", en_errs["unknown_dependency"])
            self.assertIn("引用了不存在的任务 'missing-dep'", zh_errs["unknown_dependency"])

            self.assertIn("must explicitly include 'browser'", en_errs["qa_missing_browser_lock"])
            self.assertIn("必须显式声明 resource_locks 包含 'browser'", zh_errs["qa_missing_browser_lock"])

            self.assertIn("does not exist", missing_file_en["errors"][0]["message"])
            self.assertIn("执行计划文件不存在", missing_file_zh["errors"][0]["message"])

            self.assertIn("at least 1 task", empty_en["errors"][0]["message"])
            self.assertIn("至少包含 1 个子任务", empty_zh["errors"][0]["message"])

            en_warns = {w["code"]: w["message"] for w in res_en["warnings"]}
            zh_warns = {w["code"]: w["message"] for w in res_zh["warnings"]}
            self.assertIn("does not exist or is not a regular file", en_warns["missing_context_file"])
            self.assertIn("指定的参考文件不存在或不是文件", zh_warns["missing_context_file"])
            self.assertIn("duplicates or overlaps", en_warns["overlapping_owned_paths"])
            self.assertIn("重复或重叠", zh_warns["overlapping_owned_paths"])

    def test_validate_serial_exec_plan_blocks_preflight_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "sample-app"
            _init_git_repo(repo)

            plan_data = {
                "run_name": "exec-missing-venv",
                "tasks": [
                    {
                        "id": "t1",
                        "role": "builder",
                        "workspace": str(repo),
                        "isolation": "direct",
                        "depends_on": [],
                        "owned_paths": [],
                        "verify_cmd": ".venv/bin/python -m pytest tests/test_app.py",
                        "prompt": "implement feature",
                    }
                ],
            }
            res = validate_serial_exec_plan(plan_data)
            self.assertFalse(res["ok"])
            self.assertIn("missing_verify_path_executable", {e["code"] for e in res["errors"]})
            self.assertNotIn("missing_verify_path_executable", {w["code"] for w in res["warnings"]})
            self.assertIn("missing_owned_paths", {w["code"] for w in res["warnings"]})


if __name__ == "__main__":
    unittest.main()
