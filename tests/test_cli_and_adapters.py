"""Tests for context adapters and CLI subcommands."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from castrun.cli import (
    _format_preview_markdown,
    _format_quota_summary,
    build_parser,
)
from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, init_origin_config, save_config
from castrun.context_adapters import (
    analyze_plan_risks,
    classify_context_file,
    compose_task_prompt,
    task_opening_line,
)
from castrun.executor_rules import load_executor_rule
from castrun.engine import (
    DispatcherEngine,
    _final_task_status,
    _resolve_npm_registry_env,
    _resolve_verify,
    task_may_use_antigravity,
)
from castrun.models import (
    PlanSpec,
    QuotaSnapshot,
    RouteDecision,
    RunManifest,
    TaskResult,
    TaskSpec,
)
from castrun.run_guard import WorkspaceRunLock
from castrun.store import RunStore
from castrun.origin import resolve_origin
from castrun.planner import workspace_dir_key


class TestCliAndAdapters(unittest.TestCase):
    def test_cursor_model_tiering_defaults(self) -> None:
        self.assertEqual(
            DEFAULT_CONFIG["models"]["cursor"],
            {
                "fast": "auto",
                "balanced": "auto",
                "strong": "auto",
            },
        )

    def test_codebuddy_model_tiering_and_worker_options_defaults(self) -> None:
        from castrun.engine import _resolve_worker_option
        from castrun.runners import get_runner
        from castrun.runners.base import RunContext

        self.assertEqual(
            DEFAULT_CONFIG["models"]["codebuddy"],
            {
                "fast": "auto",
                "balanced": "auto",
                "strong": "auto",
            },
        )
        self.assertEqual(
            DEFAULT_CONFIG["worker_options"]["codebuddy"],
            {
                "context_window": {
                    "fast": "600k",
                    "balanced": "600k",
                    "strong": "1m",
                },
                "effort": {
                    "fast": None,
                    "balanced": "high",
                    "strong": "max",
                },
            },
        )

        from castrun.runners.acp import AcpRunner

        runner = get_runner("codebuddy")
        self.assertIsInstance(runner, AcpRunner)
        expected = {
            "fast": ("auto", "600k", None),
            "balanced": ("auto", "600k", "high"),
            "strong": ("auto", "1m", "max"),
        }
        for profile, (model_id, ctx_win, effort) in expected.items():
            resolved_ctx = _resolve_worker_option(None, "codebuddy", profile, "context_window", DEFAULT_CONFIG)
            resolved_eff = _resolve_worker_option(None, "codebuddy", profile, "effort", DEFAULT_CONFIG)
            self.assertEqual((resolved_ctx, resolved_eff), (ctx_win, effort))
            argv = runner.build_command(
                RunContext(
                    task_id=f"t-{profile}",
                    prompt="check",
                    primary_dir="/tmp/repo",
                    model=model_id,
                    context_window=resolved_ctx,
                    effort=resolved_eff,
                )
            )
            self.assertEqual(argv, ["codebuddy", "--acp"])

    def test_context_file_classification_and_prompt_composition(self) -> None:
        self.assertEqual(classify_context_file("/repo/docs/context/123-feat.md"), "spec")
        self.assertEqual(classify_context_file("/repo/docs/plans/task-1-brief.md"), "plan")
        self.assertEqual(classify_context_file("/repo/.qa-artifacts/20261126-qa/report.md"), "qa-report")
        self.assertEqual(classify_context_file("/repo/notes/misc.md"), "general")

        task = TaskSpec(
            id="t1",
            workspace="sample-ws",
            context_files=[
                "/repo/docs/context/123-feat.md",
                "/repo/.qa-artifacts/20261126-qa/report.md",
                "/repo/docs/plans/task-1-brief.md",
            ],
            owned_paths=["src/views/export/"],
            verify_cmd="pnpm typecheck",
            verify_strict=True,
            prompt="实现导出",
        )
        route = RouteDecision(
            task_id="t1",
            track="restricted",
            worker="codebuddy",
            model="default-model",
            agy_pool=None,
            isolation="direct",
            reason="restricted",
            workspace_path="/repo/sample-ws.code-workspace",
            primary_repo="/repo/sample-web",
            write_repos=["sample-web"],
            read_repos=["sample-api"],
        )
        prompt = compose_task_prompt(
            task=task,
            route=route,
            execution_write_dirs={"sample-web": "/repo/sample-web"},
            execution_read_dirs={"sample-api": "/repo/sample-api"},
        )
        self.assertIn("spec", prompt)
        self.assertIn("plan", prompt)
        self.assertIn("qa-report", prompt)
        self.assertIn("pnpm typecheck", prompt)
        self.assertIn("只读 `sample-api`", prompt)
        self.assertIn("白名单 `src/views/export/`", prompt)
        self.assertTrue(prompt.startswith("## 边界\n"))
        self.assertFalse(prompt.startswith("实现导出"))
        self.assertLess(prompt.index("## 边界"), prompt.index("## 参考"))
        self.assertLess(prompt.index("## 参考"), prompt.index("## 白名单"))
        self.assertLess(prompt.index("## 白名单"), prompt.index("## 任务"))
        self.assertLess(prompt.index("## 任务"), prompt.index("## 验证"))
        self.assertNotIn("Dispatch Task", prompt)
        self.assertIn("## 任务\n实现导出", prompt)
        self.assertNotIn("执行纪律", prompt)
        self.assertNotIn("编排/流程类 Skill", prompt)
        self.assertNotIn("完成汇报", prompt)
        rule = load_executor_rule()
        self.assertIn("编排/流程类 Skill", rule)
        self.assertIn("浏览器或外部 MCP", rule)
        self.assertIn(".npmrc", rule)
        self.assertIn("只执行与当前任务对应的章节", rule)
        loose = TaskSpec(
            id="loose",
            workspace="sample-ws",
            prompt="改一下",
            verify_cmd="npx eslint src/a.js",
        )
        loose_prompt = compose_task_prompt(task=loose, route=route)
        self.assertNotIn("npx eslint src/a.js", loose_prompt)
        self.assertNotIn("## 验证", loose_prompt)

        ro_task = TaskSpec(
            id="ro",
            workspace="sample-ws",
            read_only=True,
            prompt="只读分析",
        )
        ro_prompt = compose_task_prompt(task=ro_task, route=route)
        self.assertIn("本任务只读", ro_prompt)
        self.assertNotIn("执行纪律", ro_prompt)
        self.assertNotIn(".npmrc", ro_prompt)

    def test_opening_line_is_the_first_sentence(self) -> None:
        text = "隐藏「数据概览」两个示例 Tab。不要 commit，不要改其他文件。"
        self.assertEqual(task_opening_line(text), "隐藏「数据概览」两个示例 Tab。")
        self.assertEqual(task_opening_line("  \n改一下导出\n第二行"), "改一下导出")

    def test_npx_verify_uses_repo_package_manager(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            (repo / "package.json").write_text(
                json.dumps({"packageManager": "pnpm@9.15.0"}),
                encoding="utf-8",
            )
            (repo / "package-lock.json").write_text("{}", encoding="utf-8")
            task = TaskSpec(
                id="lint",
                workspace=str(repo),
                prompt="跑 lint",
                verify_cmd="npx eslint --no-fix src/pages/demo/index.vue",
                verify_strict=True,
            )
            cmd, strict = _resolve_verify(task, [], repo)
            self.assertTrue(strict)
            self.assertEqual(cmd, "pnpm exec eslint --no-fix src/pages/demo/index.vue")

            (repo / "package.json").write_text("{}", encoding="utf-8")
            (repo / "package-lock.json").unlink()
            (repo / "yarn.lock").write_text("", encoding="utf-8")
            yarn_cmd, _ = _resolve_verify(task, [], repo)
            self.assertEqual(yarn_cmd, "yarn exec eslint --no-fix src/pages/demo/index.vue")

            (repo / "yarn.lock").unlink()
            (repo / "package-lock.json").write_text("{}", encoding="utf-8")
            npm_cmd, _ = _resolve_verify(task, [], repo)
            self.assertEqual(npm_cmd, "npm exec -- eslint --no-fix src/pages/demo/index.vue")
            forced = TaskSpec(
                id="forced",
                workspace=str(repo),
                prompt="强制安装",
                verify_cmd="npx --yes eslint src",
            )
            self.assertEqual(_resolve_verify(forced, [], repo)[0], "npm exec -- eslint src")

            pinned = TaskSpec(
                id="pin",
                workspace=str(repo),
                prompt="固定版本",
                verify_cmd="npx eslint@8.57.0 src",
            )
            self.assertEqual(_resolve_verify(pinned, [], repo)[0], "npx eslint@8.57.0 src")

            other = TaskSpec(
                id="py",
                workspace=str(repo),
                prompt="测一下",
                verify_cmd="pytest tests/test_export.py",
            )
            self.assertEqual(_resolve_verify(other, [], repo)[0], "pytest tests/test_export.py")

            bare = Path(tmp) / "plain"
            bare.mkdir()
            self.assertEqual(_resolve_verify(task, [], bare)[0], task.verify_cmd)

    def test_analyze_plan_risks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            big_ctx = root / "big-spec.md"
            big_ctx.write_text("x" * (26 * 1024), encoding="utf-8")
            small_ctx = root / "brief.md"
            small_ctx.write_text("short brief", encoding="utf-8")

            clean_plan = PlanSpec(
                run_name="clean",
                tasks=[
                    TaskSpec(
                        id="clean-1",
                        workspace=str(root),
                        owned_paths=["ui/src/a.ts", "ui/src/b.ts"],
                        context_files=[str(small_ctx)],
                        prompt="实现单个模块",
                    )
                ],
            )
            self.assertEqual(analyze_plan_risks(clean_plan), [])

            missing_plan = PlanSpec(
                run_name="missing",
                tasks=[TaskSpec(id="no-owned", workspace=str(root), prompt="do work")],
            )
            self.assertEqual(
                [w["code"] for w in analyze_plan_risks(missing_plan)],
                ["missing_owned_paths"],
            )

            risky_plan = PlanSpec(
                run_name="risky",
                tasks=[
                    TaskSpec(
                        id="heavy",
                        workspace=str(root),
                        owned_paths=[
                            "a.py",
                            "b.py",
                            "ui/c.ts",
                            "ui/d.ts",
                            "ui/e.css",
                            "ui/f.ts",
                            "ui/g.ts",
                        ],
                        context_files=[str(big_ctx)],
                        prompt="按 Task 1 改后端，再按 Task 2 改前端",
                    )
                ],
            )
            codes = {w["code"] for w in analyze_plan_risks(risky_plan)}
            self.assertEqual(
                codes,
                {
                    "too_many_owned_paths",
                    "cross_stack_owned_paths",
                    "large_context_files",
                    "bundled_multiple_tasks",
                },
            )

    def test_cli_init_and_preview_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "my-proj"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            big_ctx = root / "full-design.md"
            big_ctx.write_text("d" * (30 * 1024), encoding="utf-8")
            plan_file = root / "plan.json"
            plan_file.write_text(
                json.dumps(
                    {
                        "run_name": "cli-smoke",
                        "tasks": [
                            {
                                "id": "t1",
                                "workspace": str(repo),
                                "context_files": [str(big_ctx)],
                                "prompt": "Task 1 then Task 2",
                                "verify_cmd": "echo ok",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            old_env = os.environ.get("CASTRUN_HOME")
            os.environ["CASTRUN_HOME"] = str(home)
            try:
                rc_init = cli_main(["init"])
                self.assertEqual(rc_init, 0)
                self.assertTrue((home / "config.json").is_file())

                buf_json = io.StringIO()
                with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")):
                    with redirect_stdout(buf_json):
                        rc_prev = cli_main(["preview", str(plan_file), "--json"])
                self.assertEqual(rc_prev, 0)
                preview_payload = json.loads(buf_json.getvalue())
                warning_codes = {w["code"] for w in preview_payload.get("warnings", [])}
                self.assertIn("missing_owned_paths", warning_codes)
                self.assertIn("large_context_files", warning_codes)
                self.assertIn("bundled_multiple_tasks", warning_codes)

                buf_md = io.StringIO()
                with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")):
                    with redirect_stdout(buf_md):
                        rc_prev_md = cli_main(["preview", str(plan_file)])
                self.assertEqual(rc_prev_md, 0)
                self.assertIn("任务粒度与上下文风险提示", buf_md.getvalue())

                buf_strict = io.StringIO()
                with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")):
                    with redirect_stdout(buf_strict):
                        rc_prev_strict = cli_main(["preview", str(plan_file), "--strict"])
                self.assertEqual(rc_prev_strict, 2)
            finally:
                if old_env is None:
                    os.environ.pop("CASTRUN_HOME", None)
                else:
                    os.environ["CASTRUN_HOME"] = old_env

    def test_verify_failure_is_advisory_unless_strict(self) -> None:
        self.assertEqual(_final_task_status(False, 1, False), "completed")
        self.assertEqual(_final_task_status(False, 1, True), "verify_failed")
        self.assertEqual(_final_task_status(True, 0, True), "failed")

    def test_restricted_plan_does_not_query_agy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            home = root / ".castrun"
            cfg = {
                **DEFAULT_CONFIG,
                "tracks": {
                    **DEFAULT_CONFIG["tracks"],
                    "restricted": {
                        "isolated": True,
                        "allow_auto_escalate": False,
                        "preferred_workers": ["codebuddy"],
                        "default_profile": "fast",
                    },
                },
            }
            save_config(cfg, home_override=home)
            engine = DispatcherEngine(home_override=home)
            restricted = PlanSpec(
                run_name="re",
                tasks=[TaskSpec(id="t", prompt="x", workspace=str(repo), worker="codebuddy", track="restricted")],
            )
            default_plan = PlanSpec(
                run_name="df",
                tasks=[TaskSpec(id="t", prompt="x", workspace=str(repo), worker="antigravity")],
            )
            with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")) as fetch:
                engine.resolve_plan(restricted, refresh_quota=True)
                fetch.assert_not_called()
                engine.resolve_plan(default_plan, refresh_quota=True)
                fetch.assert_called()

            # allowed_workers without antigravity also disables AGY quota probing
            init_origin_config("codebuddy", home_override=home)
            cb_engine = DispatcherEngine(home_override=home, origin="codebuddy")
            self.assertFalse(
                task_may_use_antigravity(
                    TaskSpec(id="t", prompt="x", workspace=str(repo), worker="antigravity"),
                    "default",
                    {**DEFAULT_CONFIG, "allowed_workers": ["codebuddy"]},
                )
            )
            auto_plan = PlanSpec(
                run_name="cb-auto",
                tasks=[TaskSpec(id="t", prompt="x", workspace=str(repo))],
            )
            with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")) as fetch:
                _, routes = cb_engine.resolve_plan(auto_plan, refresh_quota=True)
                fetch.assert_not_called()
            self.assertEqual(routes[0].track, "self")
            self.assertEqual(routes[0].worker, "codebuddy")

    def test_resolve_npm_registry_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            plain_repo = root / "plain"
            plain_repo.mkdir()
            custom_repo = root / "custom"
            custom_repo.mkdir()
            (custom_repo / ".npmrc").write_text("registry=http://private.npm.local/\n", encoding="utf-8")

            # Default config does not silently override npm_config_registry
            self.assertEqual(_resolve_npm_registry_env("default", [str(plain_repo)]), {})

            # Opt-in mirror registry applies unless isolated track or repo .npmrc overrides it
            mirror_cfg = {
                "bootstrap": {"npm_registry": "https://registry.example.test/"},
                "tracks": {"restricted": {"isolated": True, "allow_auto_escalate": False}},
            }
            self.assertEqual(
                _resolve_npm_registry_env("default", [str(plain_repo)], mirror_cfg),
                {"npm_config_registry": "https://registry.example.test/"},
            )
            self.assertEqual(_resolve_npm_registry_env("restricted", [str(plain_repo)], mirror_cfg), {})
            self.assertEqual(_resolve_npm_registry_env("default", [str(custom_repo)], mirror_cfg), {})

    def test_gemini_cli_parser_and_quota_summary(self) -> None:
        models_args = build_parser().parse_args(["models", "--worker", "gemini-cli"])
        self.assertEqual(models_args.worker, "gemini-cli")
        resume_args = build_parser().parse_args(
            ["resume", "run-1", "task-1", "--prompt", "continue", "--worker", "gemini-cli"]
        )
        self.assertEqual(resume_args.worker, "gemini-cli")

        # Dynamic registry workers without hardcoded 4-worker choices
        qwen_models_args = build_parser().parse_args(["models", "--worker", "qwen"])
        self.assertEqual(qwen_models_args.worker, "qwen")
        claude_resume_args = build_parser().parse_args(
            ["resume", "run-1", "task-1", "--prompt", "continue", "--worker", "claude"]
        )
        self.assertEqual(claude_resume_args.worker, "claude")

        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(
                os.environ,
                {
                    "CASTRUN_HOME": tmp,
                    "CASTRUN_SUBAGENT": "0",
                    "CASTRUN_WORKER": "0",
                },
                clear=False,
            ):
                err_models = io.StringIO()
                with redirect_stderr(err_models):
                    rc_bad_models = cli_main(["models", "--worker", "nonexistent-worker"])
                self.assertEqual(rc_bad_models, 2)
                self.assertIn("Unknown worker", err_models.getvalue())

                err_resume = io.StringIO()
                with redirect_stderr(err_resume):
                    rc_bad_resume = cli_main(
                        ["resume", "run-1", "task-1", "--prompt", "hi", "--worker", "nonexistent-worker"]
                    )
                self.assertEqual(rc_bad_resume, 2)
                self.assertIn("Unknown worker", err_resume.getvalue())

                live_out = io.StringIO()
                with (
                    patch("castrun.cli.is_worker_binary_available", return_value=False),
                    redirect_stdout(live_out),
                ):
                    rc_live = cli_main(["models", "--worker", "qwen", "--live"])
                self.assertEqual(rc_live, 0)
                self.assertIn("Qwen Code", live_out.getvalue())
                self.assertIn("qwen /auth", live_out.getvalue())

        summary = _format_quota_summary(QuotaSnapshot())
        self.assertIn("GeminiCLI[", summary)

    def test_inspect_renders_acp_unavailable_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            with patch.dict(os.environ, {"CASTRUN_HOME": str(home)}, clear=False):
                from castrun.models import PlanSpec, RouteDecision, TaskResult, TaskSpec
                from castrun.store import RunStore

                store = RunStore(home_override=home, origin="cursor")
                plan = PlanSpec(run_name="acp-inspect", tasks=[TaskSpec(id="t1", prompt="x", workspace=tmp)])
                route = RouteDecision(
                    task_id="t1",
                    worker="codebuddy",
                    model="fast-model",
                    track="restricted",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=tmp,
                    primary_repo=tmp,
                )
                store.init_run("run-acp-inspect", plan, [route], status="completed", origin="cursor")
                res = TaskResult(
                    task_id="t1",
                    status="completed",
                    worker="codebuddy",
                    model="fast-model",
                    usage={"acp_unavailable": True, "duration_ms": 4200, "num_turns": 3},
                )
                manifest = store.load_manifest("run-acp-inspect")
                manifest.results["t1"] = res
                store.save_manifest(manifest)

                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli_main(["inspect", "run-acp-inspect", "--origin", "cursor"])
                self.assertEqual(rc, 0)
                self.assertIn(
                    "- Worker 用量：usage: unavailable (acp) | duration=4200ms turns=3",
                    out.getvalue(),
                )

    def test_plan_subcommand_arg_parsing(self) -> None:
        parser = build_parser()
        defaults = parser.parse_args(["plan", "sample-ws", "Implement auth"])
        self.assertEqual(defaults.command, "plan")
        self.assertEqual(defaults.workspace, "sample-ws")
        self.assertEqual(defaults.requirement, "Implement auth")
        self.assertEqual(defaults.profile, "balanced")
        self.assertEqual(defaults.exec_profile, "fast")
        self.assertIsNone(defaults.exec_worker)
        self.assertFalse(defaults.dry_run)
        self.assertFalse(defaults.detach)
        self.assertFalse(defaults.refresh_quota)

        full = parser.parse_args(
            [
                "plan",
                "/tmp/my-ws",
                "--req-file",
                "/tmp/req.md",
                "--name",
                "auth-flow",
                "--profile",
                "strong",
                "--model",
                "claude-opus",
                "--exec-worker",
                "codebuddy",
                "--exec-profile",
                "balanced",
                "--write-repo",
                "repo-a",
                "--write-repo",
                "repo-b",
                "--read-repo",
                "repo-c",
                "--context",
                "/tmp/spec.md",
                "--out-dir",
                "/tmp/out",
                "--timeout",
                "900",
                "--dry-run",
                "--detach",
                "--refresh-quota",
                "--origin",
                "antigravity",
            ]
        )
        self.assertEqual(full.workspace, "/tmp/my-ws")
        self.assertIsNone(full.requirement)
        self.assertEqual(full.req_file, "/tmp/req.md")
        self.assertEqual(full.name, "auth-flow")
        self.assertEqual(full.profile, "strong")
        self.assertEqual(full.model, "claude-opus")
        self.assertEqual(full.exec_worker, "codebuddy")
        self.assertEqual(full.exec_profile, "balanced")
        self.assertEqual(full.write_repo, ["repo-a", "repo-b"])
        self.assertEqual(full.read_repo, ["repo-c"])
        self.assertEqual(full.context, ["/tmp/spec.md"])
        self.assertEqual(full.out_dir, "/tmp/out")
        self.assertEqual(full.timeout, 900)
        self.assertTrue(full.dry_run)
        self.assertTrue(full.detach)
        self.assertTrue(full.refresh_quota)
        self.assertEqual(full.origin, "antigravity")

    def test_preview_displays_role_column_and_scout_has_role(self) -> None:
        plan = PlanSpec(
            run_name="role-preview",
            tasks=[
                TaskSpec(id="p1", prompt="analyze", workspace="/tmp/ws", role="planner"),
                TaskSpec(id="b1", prompt="build", workspace="/tmp/ws", role="builder"),
                TaskSpec(id="plain", prompt="plain", workspace="/tmp/ws"),
            ],
        )
        routes = [
            RouteDecision(
                task_id="p1",
                track="planner",
                worker="antigravity",
                model="gemini-pro",
                agy_pool="Gemini Models",
                isolation="direct",
                reason="planner",
                workspace_path="/tmp/ws",
                primary_repo="/tmp/ws",
                write_repos=["out"],
                role="planner",
                role_label="技术架构师",
            ),
            RouteDecision(
                task_id="b1",
                track="default",
                worker="antigravity",
                model="gemini-flash",
                agy_pool="Gemini Models",
                isolation="direct",
                reason="builder",
                workspace_path="/tmp/ws",
                primary_repo="/tmp/ws",
                write_repos=["ws"],
                role="builder",
                role_label=None,
            ),
            RouteDecision(
                task_id="plain",
                track="default",
                worker="cursor",
                model="model-medium",
                agy_pool=None,
                isolation="direct",
                reason="default",
                workspace_path="/tmp/ws",
                primary_repo="/tmp/ws",
                write_repos=["ws"],
            ),
        ]
        md = _format_preview_markdown(plan, QuotaSnapshot(), routes, config=DEFAULT_CONFIG)
        self.assertIn("| 任务 ID | 角色 | 工作区 |", md)
        self.assertIn("| `p1` | 技术架构师 (planner) |", md)
        self.assertIn("| `b1` | 一线搬砖侠 (builder) |", md)
        self.assertIn("| `plain` | - |", md)

        captured_plans: list[PlanSpec] = []

        def _fake_scout_run(
            _self: DispatcherEngine,
            scout_plan: PlanSpec,
            run_id: str | None = None,
            **_kwargs: object,
        ) -> RunManifest:
            captured_plans.append(scout_plan)
            return RunManifest(
                run_id=run_id or "run-scout",
                run_name=scout_plan.run_name,
                created_at="2026-12-03T00:00:00Z",
                updated_at="2026-12-03T00:00:00Z",
                status="completed",
                plan=scout_plan,
                results={
                    "scout": TaskResult(
                        task_id="scout",
                        status="completed",
                        worker="antigravity",
                        model="gemini-flash",
                        response_summary="summary ok",
                    )
                },
            )

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            save_config(DEFAULT_CONFIG, home_override=home)
            with patch.dict(
                os.environ,
                {
                    "CASTRUN_HOME": str(home),
                    "CASTRUN_SUBAGENT": "0",
                    "CASTRUN_WORKER": "0",
                },
                clear=False,
            ):
                buf = io.StringIO()
                with (
                    patch.object(DispatcherEngine, "run_plan", _fake_scout_run),
                    redirect_stdout(buf),
                ):
                    rc = cli_main(["scout", str(tmp), "find entry point"])
                self.assertEqual(rc, 0)
                self.assertEqual(len(captured_plans), 1)
                self.assertEqual(captured_plans[0].tasks[0].role, "scout")
                self.assertTrue(captured_plans[0].tasks[0].read_only)

    def test_plan_dry_run_detach_and_foreground_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "my-proj"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config(DEFAULT_CONFIG, home_override=home)

            req_file = root / "req.md"
            req_file.write_text("# Login SMS\nAdd countdown button\n", encoding="utf-8")

            with patch.dict(
                os.environ,
                {
                    "CASTRUN_HOME": str(home),
                    "CASTRUN_SUBAGENT": "0",
                    "CASTRUN_WORKER": "0",
                },
                clear=False,
            ):
                # 1. Missing requirement fails cleanly
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc_missing = cli_main(["plan", str(repo)])
                self.assertEqual(rc_missing, 1)

                # 2. --dry-run prints config & default out_dir without writing files
                dry_buf = io.StringIO()
                with (
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                    redirect_stdout(dry_buf),
                ):
                    rc_dry = cli_main(
                        [
                            "plan",
                            str(repo),
                            "Add Dark Mode",
                            "--exec-worker",
                            "codebuddy",
                            "--exec-profile",
                            "fast",
                            "--dry-run",
                        ]
                    )
                self.assertEqual(rc_dry, 0)
                dry_out = dry_buf.getvalue()
                expected_ws_key = workspace_dir_key(repo)
                expected_origin = resolve_origin(None)
                expected_date = datetime.now().strftime("%Y%m%d")
                expected_out_dir = home / "plans" / expected_origin / expected_ws_key / f"{expected_date}-add-dark-mode"
                self.assertIn(str(expected_out_dir), dry_out)
                self.assertIn("技术架构师 (planner)", dry_out)
                self.assertIn("exec_worker=`codebuddy`", dry_out)
                self.assertFalse(expected_out_dir.exists())

                # 3. --detach writes plan-analyze.json into out_dir and spawns background run
                detach_dir = root / "custom-plan-detach"
                detach_buf = io.StringIO()
                fake_proc = SimpleNamespace(pid=43210, poll=lambda: None)
                real_popen = subprocess.Popen
                spawned_cmds: list[list[str]] = []

                def _selective_popen(cmd: list[str], *pargs: object, **pkwargs: object) -> object:
                    if isinstance(cmd, list) and "castrun.cli" in cmd:
                        spawned_cmds.append(cmd)
                        return fake_proc
                    return real_popen(cmd, *pargs, **pkwargs)

                with (
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                    patch("castrun.cli.subprocess.Popen", side_effect=_selective_popen),
                    patch("castrun.cli.time.sleep", return_value=None),
                    redirect_stdout(detach_buf),
                ):
                    rc_detach = cli_main(
                        [
                            "plan",
                            str(repo),
                            "--req-file",
                            str(req_file),
                            "--out-dir",
                            str(detach_dir),
                            "--write-repo",
                            "my-proj",
                            "--detach",
                        ]
                    )
                self.assertEqual(rc_detach, 0)
                self.assertEqual(len(spawned_cmds), 1)
                self.assertIn(str(detach_dir / "plan-analyze.json"), spawned_cmds[0])
                analyze_file = detach_dir / "plan-analyze.json"
                self.assertTrue(analyze_file.is_file())
                analyze_data = json.loads(analyze_file.read_text(encoding="utf-8"))
                self.assertEqual(analyze_data["tasks"][0]["role"], "planner")
                self.assertEqual(analyze_data["tasks"][0]["write_repos"], [str(detach_dir)])
                self.assertIn("my-proj", analyze_data["tasks"][0]["read_repos"])
                detach_payload = json.loads(detach_buf.getvalue())
                self.assertEqual(detach_payload["status"], "queued")
                self.assertEqual(detach_payload["pid"], 43210)
                self.assertEqual(detach_payload["plan_analyze_path"], str(analyze_file))

                # 4. Foreground run validates plan-exec.json, prints Stage-2 table, never autoruns Stage 2
                fg_dir = root / "custom-plan-fg"
                run_calls: list[PlanSpec] = []

                def _fake_stage1_run(
                    _self: DispatcherEngine,
                    p: PlanSpec,
                    run_id: str | None = None,
                    **_kwargs: object,
                ) -> RunManifest:
                    run_calls.append(p)
                    brief = fg_dir / "task-01-impl.md"
                    brief.write_text("# impl brief\n", encoding="utf-8")
                    (fg_dir / "plan-exec.json").write_text(
                        json.dumps(
                            {
                                "run_name": "exec-login-sms",
                                "tasks": [
                                    {
                                        "id": "impl",
                                        "role": "builder",
                                        "workspace": str(repo),
                                        "isolation": "direct",
                                        "owned_paths": ["src/login.py"],
                                        "context_files": [str(brief)],
                                        "verify_cmd": "echo ok",
                                        "verify_strict": True,
                                        "prompt": "Implement login SMS",
                                    },
                                    {
                                        "id": "e2e",
                                        "role": "qa",
                                        "workspace": str(repo),
                                        "isolation": "direct",
                                        "depends_on": ["impl"],
                                        "owned_paths": ["tests/test_login.py"],
                                        "resource_locks": ["browser"],
                                        "context_files": [str(brief)],
                                        "verify_cmd": "echo qa",
                                        "verify_strict": True,
                                        "prompt": "Verify login SMS",
                                    },
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    return RunManifest(
                        run_id=run_id or "run-stage1",
                        run_name=p.run_name,
                        created_at="2026-12-03T00:00:00Z",
                        updated_at="2026-12-03T00:00:00Z",
                        status="completed",
                        plan=p,
                        results={
                            "plan-analyze": TaskResult(
                                task_id="plan-analyze",
                                status="completed",
                                worker="antigravity",
                                model="gemini-pro",
                            )
                        },
                    )

                fg_buf = io.StringIO()
                with (
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                    patch.object(DispatcherEngine, "run_plan", _fake_stage1_run),
                    redirect_stdout(fg_buf),
                ):
                    rc_fg = cli_main(
                        [
                            "plan",
                            str(repo),
                            "Login SMS",
                            "--out-dir",
                            str(fg_dir),
                        ]
                    )
                self.assertEqual(rc_fg, 0)
                self.assertEqual(len(run_calls), 1)
                fg_out = fg_buf.getvalue()
                self.assertIn("调度预演：exec-login-sms", fg_out)
                self.assertIn("一线搬砖侠 (builder)", fg_out)
                self.assertIn("找茬测开 (qa)", fg_out)
                self.assertIn(f"castrun preview {fg_dir / 'plan-exec.json'} --refresh-quota", fg_out)
                self.assertIn(f"castrun run {fg_dir / 'plan-exec.json'} --detach", fg_out)

                # 5. Foreground fails validation if plan-exec.json uses worktree
                bad_dir = root / "custom-plan-bad"

                def _fake_bad_stage1(
                    _self: DispatcherEngine,
                    p: PlanSpec,
                    run_id: str | None = None,
                    **_kwargs: object,
                ) -> RunManifest:
                    (bad_dir / "plan-exec.json").write_text(
                        json.dumps(
                            {
                                "run_name": "bad-exec",
                                "tasks": [
                                    {
                                        "id": "t1",
                                        "workspace": str(repo),
                                        "isolation": "worktree",
                                        "owned_paths": ["a.py"],
                                        "prompt": "bad worktree",
                                    }
                                ],
                            }
                        ),
                        encoding="utf-8",
                    )
                    return RunManifest(
                        run_id=run_id or "run-bad",
                        run_name=p.run_name,
                        created_at="2026-12-03T00:00:00Z",
                        updated_at="2026-12-03T00:00:00Z",
                        status="completed",
                        plan=p,
                        results={},
                    )

                bad_err = io.StringIO()
                with (
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                    patch.object(DispatcherEngine, "run_plan", _fake_bad_stage1),
                    redirect_stderr(bad_err),
                    redirect_stdout(io.StringIO()),
                ):
                    rc_bad = cli_main(["plan", str(repo), "Bad", "--out-dir", str(bad_dir)])
                self.assertEqual(rc_bad, 1)
                self.assertIn("worktree_forbidden", bad_err.getvalue())

    def test_cli_origin_args_init_list_and_invalid_origin_error(self) -> None:
        parser = build_parser()
        # All 17 subcommands accept arbitrary valid origin values (including codebuddy, no 3-value choices cap)
        sample_invocations = [
            ["init", "--origin", "codebuddy"],
            ["workspaces", "--origin", "codebuddy"],
            ["models", "--origin", "codebuddy"],
            ["quota", "--origin", "codebuddy", "show"],
            ["quota", "show", "--origin", "codebuddy"],
            ["plan", "sample-ws", "req", "--origin", "codebuddy"],
            ["preview", "/tmp/p.json", "--origin", "codebuddy"],
            ["run", "/tmp/p.json", "--origin", "codebuddy"],
            ["resume", "r1", "t1", "--prompt", "hi", "--origin", "codebuddy"],
            ["inspect", "r1", "--origin", "codebuddy"],
            ["status", "r1", "--origin", "codebuddy"],
            ["watch", "r1", "--origin", "codebuddy"],
            ["merge", "r1", "--origin", "codebuddy"],
            ["cleanup", "r1", "--origin", "codebuddy"],
            ["handoff", "r1", "--origin", "codebuddy"],
            ["audit", "--origin", "codebuddy"],
            ["scout", "/tmp/ws", "q", "--origin", "codebuddy"],
            ["list", "--limit", "5", "--origin", "codebuddy"],
        ]
        for argv in sample_invocations:
            parsed = parser.parse_args(argv)
            self.assertEqual(parsed.origin, "codebuddy", msg=f"argv={argv}")

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            with patch.dict(os.environ, {"CASTRUN_HOME": str(home)}, clear=False):
                # 1. init --origin codebuddy creates configs/codebuddy.json without touching config.json
                out_init = io.StringIO()
                with redirect_stdout(out_init):
                    rc_init = cli_main(["init", "--origin", "codebuddy"])
                self.assertEqual(rc_init, 0)
                cb_cfg = home / "configs" / "codebuddy.json"
                self.assertTrue(cb_cfg.is_file())
                self.assertFalse((home / "config.json").exists())
                cb_data = json.loads(cb_cfg.read_text(encoding="utf-8"))
                self.assertEqual(cb_data["default_track"], "self")
                self.assertEqual(cb_data["allowed_workers"], ["codebuddy"])

                # 2. list --origin returns only that origin's runs
                from castrun.store import RunStore

                RunStore(home_override=home, origin="codebuddy").init_run(
                    "cb-run-1",
                    PlanSpec(run_name="cb-task", tasks=[]),
                    [],
                    status="completed",
                    origin="codebuddy",
                )
                RunStore(home_override=home, origin="cursor").init_run(
                    "cur-run-1",
                    PlanSpec(run_name="cur-task", tasks=[]),
                    [],
                    status="completed",
                    origin="cursor",
                )

                out_list_json = io.StringIO()
                with redirect_stdout(out_list_json):
                    rc_list = cli_main(["list", "--origin", "codebuddy", "--limit", "10", "--json"])
                self.assertEqual(rc_list, 0)
                rows = json.loads(out_list_json.getvalue())
                self.assertEqual([r["run_id"] for r in rows], ["cb-run-1"])

                out_list_txt = io.StringIO()
                with redirect_stdout(out_list_txt):
                    rc_list_txt = cli_main(["list", "--origin", "cursor"])
                self.assertEqual(rc_list_txt, 0)
                self.assertIn("cur-run-1", out_list_txt.getvalue())
                self.assertNotIn("cb-run-1", out_list_txt.getvalue())

                # 3. Invalid --origin "../x" fails with non-zero exit code and error on stderr
                for bad_argv in (
                    ["init", "--origin", "../x"],
                    ["list", "--origin", "../x"],
                    ["status", "cb-run-1", "--origin", "../x"],
                    ["workspaces", "--origin", "../x"],
                    ["migrate-origins", "--default-origin", "../x"],
                ):
                    err_buf = io.StringIO()
                    with redirect_stderr(err_buf):
                        rc_err = cli_main(bad_argv)
                    self.assertNotEqual(rc_err, 0, msg=f"bad_argv={bad_argv}")
                    self.assertIn("Invalid origin identifier", err_buf.getvalue(), msg=f"bad_argv={bad_argv}")

    def test_analyze_plan_risks_flags_missing_verify_binary_and_handles_quoted_semicolons(self) -> None:
        from castrun.context_adapters import _extract_verify_binaries

        complex_cmd = (
            'python3 -c "import yaml; yaml.safe_load(open(\'compose.yaml\'))" '
            "&& cd packages/backend && FOO=1 nonexistent_verify_tool_xyz test ./..."
        )
        self.assertEqual(
            _extract_verify_binaries(complex_cmd),
            ["python3", "nonexistent_verify_tool_xyz"],
        )
        plan = PlanSpec(
            run_name="verify-bin-check",
            tasks=[
                TaskSpec(
                    id="t-go",
                    prompt="implement backend",
                    workspace="/tmp/ws",
                    owned_paths=["packages/backend/main.go"],
                    verify_cmd=complex_cmd,
                )
            ],
        )
        risks = analyze_plan_risks(plan)
        codes = [r["code"] for r in risks]
        self.assertIn("missing_verify_binary", codes)
        msg = next(r["message"] for r in risks if r["code"] == "missing_verify_binary")
        self.assertIn("nonexistent_verify_tool_xyz", msg)
        self.assertNotIn("yaml.safe_load", msg)

    def test_analyze_plan_risks_verify_cmd_static_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / ".venv" / "bin").mkdir(parents=True)
            (root / ".venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
            (root / "packages" / "backend").mkdir(parents=True)
            (root / "packages" / "backTrade").mkdir(parents=True)
            (root / "tests").mkdir()

            # 1. Redundant cd subpath prefix
            dup_cd_plan = PlanSpec(
                run_name="dup-cd",
                tasks=[
                    TaskSpec(
                        id="t-dup-cd",
                        prompt="wire backend",
                        workspace=str(root),
                        owned_paths=["packages/backend/router.go"],
                        verify_cmd=(
                            "cd packages/backend && go test ./... && "
                            "python3 -c \"open('packages/backend/.env.example')\""
                        ),
                    )
                ],
            )
            dup_codes = {r["code"] for r in analyze_plan_risks(dup_cd_plan)}
            self.assertIn("verify_redundant_cd_path", dup_codes)
            self.assertIn("verify_bare_python_in_venv", dup_codes)

            # Returning via `cd ..` should NOT trigger verify_redundant_cd_path
            clean_cd_plan = PlanSpec(
                run_name="clean-cd",
                tasks=[
                    TaskSpec(
                        id="t-clean-cd",
                        prompt="build ui and ext",
                        workspace=str(root),
                        owned_paths=["ui/src/a.ts"],
                        verify_cmd="cd ui && echo ok && cd ../ide-extension && echo ok && cd .. && test -d ui",
                    )
                ],
            )
            self.assertNotIn(
                "verify_redundant_cd_path",
                {r["code"] for r in analyze_plan_risks(clean_cd_plan)},
            )

            # 2. Bare pytest inside a repo with .venv vs clean venv invocation
            bare_pytest_plan = PlanSpec(
                run_name="bare-pytest",
                tasks=[
                    TaskSpec(
                        id="t-bare-pytest",
                        prompt="implement engine",
                        workspace=str(root),
                        owned_paths=["packages/backTrade/engine.py"],
                        verify_cmd="cd packages/backTrade && pytest tests/test_engine.py -v",
                    )
                ],
            )
            bare_risks = analyze_plan_risks(bare_pytest_plan)
            self.assertIn("verify_bare_python_in_venv", {r["code"] for r in bare_risks})
            self.assertNotIn("verify_repo_wide_check", {r["code"] for r in bare_risks})

            clean_venv_plan = PlanSpec(
                run_name="clean-venv",
                tasks=[
                    TaskSpec(
                        id="t-clean-venv",
                        prompt="implement engine",
                        workspace=str(root),
                        owned_paths=["packages/backTrade/engine.py"],
                        verify_cmd=".venv/bin/python -m pytest -q tests/test_engine.py",
                    )
                ],
            )
            self.assertEqual(analyze_plan_risks(clean_venv_plan), [])

            # Bare pytest without local .venv triggers verify_bare_pytest unless PYTHONPATH is set
            no_venv_root = root / "no_venv_repo"
            no_venv_root.mkdir()
            no_venv_plan = PlanSpec(
                run_name="no-venv-pytest",
                tasks=[
                    TaskSpec(
                        id="t-no-venv",
                        prompt="test",
                        workspace=str(no_venv_root),
                        owned_paths=["app.py"],
                        verify_cmd="pytest tests/test_app.py",
                    ),
                    TaskSpec(
                        id="t-with-pythonpath",
                        prompt="test",
                        workspace=str(no_venv_root),
                        owned_paths=["app.py"],
                        verify_cmd="PYTHONPATH=. pytest tests/test_app.py",
                    ),
                ],
            )
            no_venv_risks = analyze_plan_risks(no_venv_plan)
            self.assertEqual(
                [(r["task_id"], r["code"]) for r in no_venv_risks if r["code"] == "verify_bare_pytest"],
                [("t-no-venv", "verify_bare_pytest")],
            )

            # Bare `python3 -c` importing third-party module vs stdlib-only check
            py_inline_plan = PlanSpec(
                run_name="bare-py-inline",
                tasks=[
                    TaskSpec(
                        id="t-third-party",
                        prompt="validate yaml",
                        workspace=str(no_venv_root),
                        owned_paths=["compose.yaml"],
                        verify_cmd='python3 -c "import yaml; yaml.safe_load(open(\'compose.yaml\'))"',
                    ),
                    TaskSpec(
                        id="t-stdlib-only",
                        prompt="validate json",
                        workspace=str(no_venv_root),
                        owned_paths=["config.json"],
                        verify_cmd='python3 -c "import json, pathlib; json.loads(pathlib.Path(\'config.json\').read_text())"',
                    ),
                ],
            )
            self.assertEqual(
                [
                    (r["task_id"], r["code"])
                    for r in analyze_plan_risks(py_inline_plan)
                    if r["code"] == "verify_bare_python_third_party"
                ],
                [("t-third-party", "verify_bare_python_third_party")],
            )

            # 3. `python -m unittest tests.test_foo` when tests/__init__.py is missing vs present
            unittest_plan = PlanSpec(
                run_name="unittest-dotted",
                tasks=[
                    TaskSpec(
                        id="t-ut",
                        prompt="add runner",
                        workspace=str(root),
                        owned_paths=["castrun/runners/foo.py"],
                        verify_cmd=".venv/bin/python -m unittest tests.test_foo",
                    )
                ],
            )
            self.assertIn(
                "verify_unittest_dotted_tests",
                {r["code"] for r in analyze_plan_risks(unittest_plan)},
            )
            (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
            self.assertNotIn(
                "verify_unittest_dotted_tests",
                {r["code"] for r in analyze_plan_risks(unittest_plan)},
            )

            # 4. Repo-wide lint / pytest on scoped writable tasks vs targeted checks & read_only
            wide_plan = PlanSpec(
                run_name="wide-checks",
                tasks=[
                    TaskSpec(
                        id="t-wide-lint",
                        prompt="tweak sprite",
                        workspace=str(root),
                        owned_paths=["src/sprite.js"],
                        verify_cmd="pnpm lint && pnpm build",
                    ),
                    TaskSpec(
                        id="t-wide-eslint",
                        prompt="tweak view",
                        workspace=str(root),
                        owned_paths=["src/view.ts"],
                        verify_cmd="eslint .",
                    ),
                    TaskSpec(
                        id="t-wide-pytest",
                        prompt="tweak doc",
                        workspace=str(root),
                        owned_paths=["README.md"],
                        verify_cmd=".venv/bin/python -m pytest -q",
                    ),
                    TaskSpec(
                        id="t-wide-discover",
                        prompt="tweak core",
                        workspace=str(root),
                        owned_paths=["castrun/core.py"],
                        verify_cmd='.venv/bin/python -m unittest discover -s tests -p "test_*.py" -q',
                    ),
                    TaskSpec(
                        id="t-targeted-lint",
                        prompt="tweak sprite",
                        workspace=str(root),
                        owned_paths=["src/sprite.js"],
                        verify_cmd="pnpm exec eslint src/sprite.js",
                    ),
                    TaskSpec(
                        id="t-targeted-k",
                        prompt="tweak core",
                        workspace=str(root),
                        owned_paths=["castrun/core.py"],
                        verify_cmd=".venv/bin/python -m pytest -q -k test_core",
                    ),
                    TaskSpec(
                        id="t-ro-wide",
                        prompt="audit",
                        workspace=str(root),
                        read_only=True,
                        owned_paths=["README.md"],
                        verify_cmd=".venv/bin/python -m pytest -q",
                    ),
                ],
            )
            wide_ids = [
                r["task_id"]
                for r in analyze_plan_risks(wide_plan)
                if r["code"] == "verify_repo_wide_check"
            ]
            self.assertEqual(
                wide_ids,
                ["t-wide-lint", "t-wide-eslint", "t-wide-pytest", "t-wide-discover"],
            )

    def test_analyze_plan_risks_qa_with_worktree_and_l2_detection(self) -> None:
        from castrun.context_adapters import _prompt_declares_l2_write

        # Positive L2 declarations
        for positive in (
            "执行 L2 写库验收",
            "验收级别：L0+L1+L2",
            "Run L2 write tests against staging",
            "不要修改业务代码，执行 L2 写库测试",
            "qa_level=L2",
        ):
            self.assertTrue(_prompt_declares_l2_write(positive), msg=f"expected True: {positive}")

        # Negative / negated L2 contexts must not false-positive
        for negative in (
            "严格遵守 L0+L1，禁止 L2 写库",
            "严禁 L2 数据变更",
            "验收范围仅 L0+L1，不含 L2",
            "不做 L2 写库，仅只读验证",
            "no L2 writes allowed",
            "not L2, run L0+L1 only",
            "L2 is forbidden in inline QA",
            "L2 写库禁止",
            "只执行 L0+L1 验收",
        ):
            self.assertFalse(_prompt_declares_l2_write(negative), msg=f"expected False: {negative}")

        # Plan with worktree + multiple QA tasks emits qa_with_worktree for each QA task,
        # and only flags affirmative L2 prompt
        plan = PlanSpec(
            run_name="qa-risks",
            tasks=[
                TaskSpec(
                    id="dev-wt",
                    role="builder",
                    workspace="/tmp/ws",
                    isolation="worktree",
                    owned_paths=["src/app.py"],
                    prompt="实现功能（不涉及 L2 写库）",
                ),
                TaskSpec(
                    id="qa-safe",
                    role="qa",
                    workspace="/tmp/ws",
                    isolation="direct",
                    depends_on=["dev-wt"],
                    owned_paths=[".qa-artifacts/"],
                    resource_locks=["browser"],
                    prompt="按 L0+L1 验收，禁止 L2 写库。",
                ),
                TaskSpec(
                    id="qa-l2",
                    role="qa",
                    workspace="/tmp/ws",
                    isolation="direct",
                    depends_on=["qa-safe"],
                    owned_paths=[".qa-artifacts/"],
                    resource_locks=["browser"],
                    prompt="执行 L0+L1+L2 写库提交验收。",
                ),
            ],
        )
        risks = analyze_plan_risks(plan)
        wt_task_ids = [r["task_id"] for r in risks if r["code"] == "qa_with_worktree"]
        l2_task_ids = [r["task_id"] for r in risks if r["code"] == "qa_inline_l2_forbidden"]
        self.assertEqual(wt_task_ids, ["qa-safe", "qa-l2"])
        self.assertEqual(l2_task_ids, ["qa-l2"])

        # Without worktree tasks, qa_with_worktree is not emitted
        direct_plan = PlanSpec(
            run_name="qa-direct-clean",
            tasks=[
                TaskSpec(
                    id="dev-direct",
                    role="builder",
                    workspace="/tmp/ws",
                    isolation="direct",
                    owned_paths=["src/app.py"],
                    prompt="实现功能",
                ),
                TaskSpec(
                    id="qa-clean",
                    role="qa",
                    workspace="/tmp/ws",
                    isolation="direct",
                    depends_on=["dev-direct"],
                    owned_paths=[".qa-artifacts/"],
                    resource_locks=["browser"],
                    prompt="仅 L0+L1，严禁 L2 写库。",
                ),
            ],
        )
        self.assertEqual(analyze_plan_risks(direct_plan), [])

    def test_analyze_plan_risks_warns_when_explicit_model_overrides_profile(self) -> None:
        cfg = {
            "default_track": "personal",
            "tracks": {
                "personal": {
                    "preferred_workers": ["antigravity"],
                    "default_profile": "fast",
                }
            },
            "roles": {
                "reviewer": {
                    "profile": "balanced",
                    "read_only": True,
                }
            },
            "models": {
                "antigravity": {
                    "fast": ["model-fast-primary", "model-fast-alt"],
                    "balanced": ["model-balanced-primary", "model-balanced-fallback"],
                }
            },
        }
        plan = PlanSpec(
            run_name="explicit-model-override-check",
            tasks=[
                TaskSpec(
                    id="override-profile",
                    workspace="/tmp/ws",
                    profile="balanced",
                    model="model-balanced-fallback",
                    owned_paths=["src/a.py"],
                    prompt="Implement module A",
                ),
                TaskSpec(
                    id="override-role-profile",
                    workspace="/tmp/ws",
                    role="reviewer",
                    read_only=True,
                    model="model-balanced-fallback",
                    prompt="Review module A",
                ),
                TaskSpec(
                    id="same-as-primary",
                    workspace="/tmp/ws",
                    profile="balanced",
                    model="model-balanced-primary",
                    owned_paths=["src/b.py"],
                    prompt="Implement module B",
                ),
                TaskSpec(
                    id="dynamic-profile",
                    workspace="/tmp/ws",
                    profile="balanced",
                    owned_paths=["src/c.py"],
                    prompt="Implement module C",
                ),
                TaskSpec(
                    id="model-only-pin",
                    workspace="/tmp/ws",
                    model="model-balanced-fallback",
                    owned_paths=["src/d.py"],
                    prompt="Implement module D",
                ),
            ],
        )
        risks = analyze_plan_risks(plan, config=cfg)
        override_risks = [r for r in risks if r["code"] == "explicit_model_overrides_profile"]
        self.assertEqual(
            [r["task_id"] for r in override_risks],
            ["override-profile", "override-role-profile"],
        )
        self.assertTrue(all(r["severity"] == "warning" for r in override_risks))
        self.assertIn("model-balanced-primary", override_risks[0]["message"])
        self.assertIn("model-balanced-fallback", override_risks[0]["message"])

        # RouteDecision worker takes precedence when routes are passed (e.g., from preview)
        routes = [
            RouteDecision(
                task_id="override-profile",
                track="personal",
                worker="antigravity",
                model="model-balanced-fallback",
                agy_pool=None,
                isolation="direct",
                reason="explicit",
                workspace_path="/tmp/ws",
                primary_repo="/tmp/ws",
                write_repos=["ws"],
                read_repos=[],
            )
        ]
        risks_with_routes = analyze_plan_risks(plan, config=cfg, routes=routes)
        self.assertEqual(
            [r["task_id"] for r in risks_with_routes if r["code"] == "explicit_model_overrides_profile"],
            ["override-profile", "override-role-profile"],
        )

    def test_plan_cli_qa_validation_l2_rejection_and_dry_run_passthrough(self) -> None:
        parser = build_parser()
        # --qa-level L2 is rejected by argparse choices
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                parser.parse_args(
                    ["plan", "/tmp/ws", "req", "--with-qa", "--qa-url", "http://127.0.0.1:5173", "--qa-level", "L2"]
                )
        self.assertEqual(cm.exception.code, 2)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "web-repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config(DEFAULT_CONFIG, home_override=home)

            env_patch = {
                "CASTRUN_HOME": str(home),
                "CASTRUN_SUBAGENT": "0",
                "CASTRUN_WORKER": "0",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                # 1. --with-qa with default entry=url but missing --qa-url -> exit 1
                err1 = io.StringIO()
                with redirect_stderr(err1):
                    rc1 = cli_main(["plan", str(repo), "Add page", "--with-qa", "--dry-run"])
                self.assertEqual(rc1, 1)
                self.assertIn("--qa-url", err1.getvalue())

                # 2. --qa-start-cmd without --qa-ready-url or --qa-url -> exit 1
                err2 = io.StringIO()
                with redirect_stderr(err2):
                    rc2 = cli_main(
                        [
                            "plan",
                            str(repo),
                            "Add page",
                            "--with-qa",
                            "--qa-entry",
                            "borrow",
                            "--qa-start-cmd",
                            "pnpm dev",
                            "--dry-run",
                        ]
                    )
                self.assertEqual(rc2, 1)
                self.assertIn("--qa-ready-url", err2.getvalue())

                # 3. Non-http(s) URL scheme -> exit 1
                for bad_url_argv in (
                    ["plan", str(repo), "Add page", "--with-qa", "--qa-url", "ftp://127.0.0.1:5173", "--dry-run"],
                    [
                        "plan",
                        str(repo),
                        "Add page",
                        "--with-qa",
                        "--qa-url",
                        "http://127.0.0.1:5173",
                        "--qa-start-cmd",
                        "pnpm dev",
                        "--qa-ready-url",
                        "file:///etc/hosts",
                        "--dry-run",
                    ],
                ):
                    err_u = io.StringIO()
                    with redirect_stderr(err_u):
                        rc_u = cli_main(bad_url_argv)
                    self.assertEqual(rc_u, 1, msg=f"argv={bad_url_argv}")
                    self.assertIn("非法", err_u.getvalue())

                # 4. --qa-ready-timeout <= 0 -> exit 1
                for bad_to in ("0", "-5"):
                    err_t = io.StringIO()
                    with redirect_stderr(err_t):
                        rc_t = cli_main(
                            [
                                "plan",
                                str(repo),
                                "Add page",
                                "--with-qa",
                                "--qa-url",
                                "http://127.0.0.1:5173",
                                "--qa-ready-timeout",
                                bad_to,
                                "--dry-run",
                            ]
                        )
                    self.assertEqual(rc_t, 1)
                    self.assertIn("--qa-ready-timeout", err_t.getvalue())

                # 5. Valid --with-qa --dry-run forwards QA args and prints QA summary line
                captured_kwargs: list[dict[str, object]] = []
                from castrun.planner import build_planner_plan as real_build_planner_plan

                def _spy_build_planner_plan(*pargs: object, **pkwargs: object) -> object:
                    captured_kwargs.append(dict(pkwargs))
                    return real_build_planner_plan(*pargs, **pkwargs)  # type: ignore[arg-type]

                dry_out = io.StringIO()
                with (
                    patch("castrun.cli.build_planner_plan", side_effect=_spy_build_planner_plan),
                    patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                    redirect_stdout(dry_out),
                ):
                    rc_ok = cli_main(
                        [
                            "plan",
                            str(repo),
                            "Add page",
                            "--with-qa",
                            "--qa-url",
                            "http://127.0.0.1:5173/demo",
                            "--qa-level",
                            "L0",
                            "--qa-start-cmd",
                            "pnpm dev",
                            "--qa-ready-url",
                            "http://127.0.0.1:5173/health",
                            "--qa-ready-timeout",
                            "30",
                            "--dry-run",
                        ]
                    )
                self.assertEqual(rc_ok, 0)
                self.assertEqual(len(captured_kwargs), 1)
                self.assertTrue(captured_kwargs[0]["with_qa"])
                self.assertEqual(captured_kwargs[0]["qa_url"], "http://127.0.0.1:5173/demo")
                self.assertEqual(captured_kwargs[0]["qa_entry"], "url")
                self.assertEqual(captured_kwargs[0]["qa_level"], "L0")
                self.assertEqual(captured_kwargs[0]["qa_start_cmd"], "pnpm dev")
                self.assertEqual(captured_kwargs[0]["qa_ready_url"], "http://127.0.0.1:5173/health")
                self.assertEqual(captured_kwargs[0]["qa_ready_timeout"], 30)
                summary_text = dry_out.getvalue()
                self.assertIn("末尾 QA 验收", summary_text)
                self.assertIn("level=`L0`", summary_text)
                self.assertIn("http://127.0.0.1:5173/demo", summary_text)
                self.assertIn("pnpm dev", summary_text)

    def test_cli_bilingual_preview_inspect_discover_handoff_and_json_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "demo-repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            save_config(DEFAULT_CONFIG, home_override=home)

            plan_file = root / "bilingual-plan.json"
            plan_file.write_text(
                json.dumps(
                    {
                        "run_name": "用户自定义任务名",
                        "tasks": [
                            {
                                "id": "t-arch",
                                "role": "planner",
                                "workspace": str(repo),
                                "prompt": "Analyze",
                            },
                            {
                                "id": "t-build",
                                "role": "builder",
                                "workspace": str(repo),
                                "prompt": "Build",
                                "verify_cmd": "echo ok",
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            from castrun.store import RunStore

            store = RunStore(home_override=home, origin="antigravity")
            run_plan = PlanSpec(
                run_name="用户自定义任务名",
                tasks=[
                    TaskSpec(id="t1", role="builder", prompt="Build feature", workspace=str(repo)),
                    TaskSpec(id="t-qa", role="qa", prompt="Run QA", workspace=str(repo)),
                ],
            )
            routes = [
                RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="antigravity",
                    model="gemini-flash",
                    agy_pool="Gemini Models",
                    isolation="direct",
                    reason="builder",
                    workspace_path=str(repo),
                    primary_repo=str(repo),
                    write_repos=["demo-repo"],
                    role="builder",
                    role_label="一线搬砖侠",
                ),
                RouteDecision(
                    task_id="t-qa",
                    track="default",
                    worker="antigravity",
                    model="gemini-flash",
                    agy_pool="Gemini Models",
                    isolation="direct",
                    reason="qa",
                    workspace_path=str(repo),
                    primary_repo=str(repo),
                    write_repos=["demo-repo"],
                    role="qa",
                    role_label="找茬测开",
                ),
            ]
            manifest = store.init_run("run-i18n-1", run_plan, routes, status="completed", origin="antigravity")
            manifest.results["t1"] = TaskResult(
                task_id="t1",
                status="completed",
                worker="antigravity",
                model="gemini-flash",
                duration_seconds=3.2,
                changed_files={"demo-repo": ["src/app.py"]},
                verify_exit_code=0,
                response_summary="RAW_WORKER_SUMMARY_原文不翻译",
            )
            manifest.results["t-qa"] = TaskResult(
                task_id="t-qa",
                status="completed",
                worker="antigravity",
                model="gemini-flash",
                duration_seconds=2.0,
                changed_files={"demo-repo": [".qa-artifacts/20261222/report.md", ".qa-artifacts/20261222/home.png"]},
                verify_exit_code=0,
                response_summary="无阻塞，0 个缺陷",
            )
            store.save_manifest(manifest)

            env_base = {
                "CASTRUN_HOME": str(home),
                "CASTRUN_SUBAGENT": "0",
                "CASTRUN_WORKER": "0",
            }
            with patch.dict(os.environ, env_base, clear=False):
                # 1. preview --lang en vs --lang zh-CN + CASTRUN_LANG=en + --json contract invariance
                with patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")):
                    out_en = io.StringIO()
                    with redirect_stdout(out_en):
                        rc_en = cli_main(["preview", str(plan_file), "--lang", "en"])
                    self.assertEqual(rc_en, 0)
                    txt_en = out_en.getvalue()
                    self.assertIn("### Dispatch Preview: 用户自定义任务名", txt_en)
                    self.assertIn("| Task ID | Role | Workspace |", txt_en)
                    self.assertIn("Architect (planner)", txt_en)
                    self.assertIn("Builder (builder)", txt_en)
                    self.assertIn("Task Granularity & Context Risk Warnings", txt_en)

                    out_zh = io.StringIO()
                    with redirect_stdout(out_zh):
                        rc_zh = cli_main(["preview", str(plan_file), "--lang", "zh-CN"])
                    self.assertEqual(rc_zh, 0)
                    txt_zh = out_zh.getvalue()
                    self.assertIn("### 调度预演：用户自定义任务名", txt_zh)
                    self.assertIn("| 任务 ID | 角色 | 工作区 |", txt_zh)
                    self.assertIn("技术架构师 (planner)", txt_zh)
                    self.assertIn("一线搬砖侠 (builder)", txt_zh)
                    self.assertIn("任务粒度与上下文风险提示", txt_zh)

                    # CASTRUN_LANG=en without --lang flag
                    out_env_en = io.StringIO()
                    with (
                        patch.dict(os.environ, {"CASTRUN_LANG": "en"}, clear=False),
                        redirect_stdout(out_env_en),
                    ):
                        rc_env_en = cli_main(["preview", str(plan_file)])
                    self.assertEqual(rc_env_en, 0)
                    self.assertIn("### Dispatch Preview: 用户自定义任务名", out_env_en.getvalue())

                    # --json output schema & values remain identical across languages
                    json_en_buf, json_zh_buf = io.StringIO(), io.StringIO()
                    with redirect_stdout(json_en_buf):
                        rc_je = cli_main(["preview", str(plan_file), "--json", "--lang", "en"])
                    with redirect_stdout(json_zh_buf):
                        rc_jz = cli_main(["preview", str(plan_file), "--json", "--lang", "zh-CN"])
                    self.assertEqual((rc_je, rc_jz), (0, 0))
                    payload_en = json.loads(json_en_buf.getvalue())
                    payload_zh = json.loads(json_zh_buf.getvalue())
                    self.assertEqual(set(payload_en.keys()), set(payload_zh.keys()))
                    self.assertEqual(payload_en["run_name"], payload_zh["run_name"])
                    self.assertEqual(
                        [r["task_id"] for r in payload_en["routes"]],
                        [r["task_id"] for r in payload_zh["routes"]],
                    )
                    self.assertEqual(
                        [w["code"] for w in payload_en["warnings"]],
                        [w["code"] for w in payload_zh["warnings"]],
                    )

                # 2. inspect & handoff preserve raw worker output and user run_name while localizing chrome
                insp_en, insp_zh = io.StringIO(), io.StringIO()
                with redirect_stdout(insp_en):
                    self.assertEqual(cli_main(["inspect", "run-i18n-1", "--origin", "antigravity", "--lang", "en"]), 0)
                with redirect_stdout(insp_zh):
                    self.assertEqual(cli_main(["inspect", "run-i18n-1", "--origin", "antigravity", "--lang", "zh-CN"]), 0)
                self.assertIn("### Acceptance Report: `run-i18n-1` (用户自定义任务名) — completed", insp_en.getvalue())
                self.assertIn("- Changed files:", insp_en.getvalue())
                self.assertIn("RAW_WORKER_SUMMARY_原文不翻译", insp_en.getvalue())
                self.assertIn("### 验收报告：`run-i18n-1` (用户自定义任务名) — completed", insp_zh.getvalue())
                self.assertIn("RAW_WORKER_SUMMARY_原文不翻译", insp_zh.getvalue())

                insp_je, insp_jz = io.StringIO(), io.StringIO()
                with redirect_stdout(insp_je):
                    self.assertEqual(
                        cli_main(["inspect", "run-i18n-1", "--origin", "antigravity", "--json", "--lang", "en"]), 0
                    )
                with redirect_stdout(insp_jz):
                    self.assertEqual(
                        cli_main(["inspect", "run-i18n-1", "--origin", "antigravity", "--json", "--lang", "zh-CN"]), 0
                    )
                self.assertEqual(json.loads(insp_je.getvalue()), json.loads(insp_jz.getvalue()))

                hand_en, hand_zh = io.StringIO(), io.StringIO()
                with redirect_stdout(hand_en):
                    self.assertEqual(cli_main(["handoff", "run-i18n-1", "--origin", "antigravity", "--lang", "en"]), 0)
                with redirect_stdout(hand_zh):
                    self.assertEqual(cli_main(["handoff", "run-i18n-1", "--origin", "antigravity", "--lang", "zh-CN"]), 0)
                self.assertIn("Please review castrun run `run-i18n-1`", hand_en.getvalue())
                self.assertIn("**QA Acceptance Artifacts**", hand_en.getvalue())
                self.assertIn("请验收 castrun run `run-i18n-1`", hand_zh.getvalue())
                self.assertIn("**QA 验收产物**", hand_zh.getvalue())

                # 3. discover, list, quota, run-not-found hint, and error prefix under --lang en / zh-CN
                disc_en, disc_zh = io.StringIO(), io.StringIO()
                with redirect_stdout(disc_en):
                    self.assertEqual(cli_main(["discover", "--all", "--lang", "en"]), 0)
                with redirect_stdout(disc_zh):
                    self.assertEqual(cli_main(["discover", "--all", "--lang", "zh-CN"]), 0)
                self.assertIn("### Agent Tool Discovery", disc_en.getvalue())
                self.assertIn("| ID | Name | Transport | Status |", disc_en.getvalue())
                self.assertIn("### Agent 工具发现", disc_zh.getvalue())

                list_en, list_zh = io.StringIO(), io.StringIO()
                with redirect_stdout(list_en):
                    self.assertEqual(cli_main(["list", "--origin", "antigravity", "--lang", "en"]), 0)
                with redirect_stdout(list_zh):
                    self.assertEqual(cli_main(["list", "--origin", "antigravity", "--lang", "zh-CN"]), 0)
                self.assertIn("### Dispatch Runs (origin=`antigravity`", list_en.getvalue())
                self.assertIn("### 调度列表（origin=`antigravity`", list_zh.getvalue())

                err_nf_en, err_nf_zh = io.StringIO(), io.StringIO()
                with redirect_stderr(err_nf_en):
                    rc_nf_en = cli_main(["status", "run-i18n-1", "--origin", "cursor", "--lang", "en"])
                with redirect_stderr(err_nf_zh):
                    rc_nf_zh = cli_main(["status", "run-i18n-1", "--origin", "cursor", "--lang", "zh-CN"])
                self.assertEqual((rc_nf_en, rc_nf_zh), (1, 1))
                self.assertIn("Error:", err_nf_en.getvalue())
                self.assertIn("Hint: Found this run in another origin bucket (antigravity)", err_nf_en.getvalue())
                self.assertIn("错误:", err_nf_zh.getvalue())
                self.assertIn("提示: 在其他 origin 桶中找到该 run（antigravity）", err_nf_zh.getvalue())

                # 4. Custom role label is preserved across languages in _format_preview_markdown
                custom_cfg = json.loads(json.dumps(DEFAULT_CONFIG))
                custom_cfg["roles"]["builder"]["label"] = "Custom Builder Lead"
                custom_route = RouteDecision(
                    task_id="t1",
                    track="default",
                    worker="antigravity",
                    model="gemini-flash",
                    agy_pool="Gemini Models",
                    isolation="direct",
                    reason="custom",
                    workspace_path=str(repo),
                    primary_repo=str(repo),
                    write_repos=["demo-repo"],
                    role="builder",
                    role_label="Custom Builder Lead",
                )
                with patch.dict(os.environ, {"CASTRUN_LANG": "en"}, clear=False):
                    custom_md = _format_preview_markdown(
                        PlanSpec(run_name="custom-role", tasks=[TaskSpec(id="t1", role="builder", prompt="x", workspace=str(repo))]),
                        QuotaSnapshot(),
                        [custom_route],
                        config=custom_cfg,
                    )
                self.assertIn("Custom Builder Lead (builder)", custom_md)

            # 5. PYTHONIOENCODING=cp1252 subprocess smoke test does not throw UnicodeEncodeError
            repo_root = str(Path(__file__).resolve().parent.parent)
            for lang in ("zh-CN", "en"):
                sub_env = os.environ.copy()
                sub_env.update(
                    {
                        "CASTRUN_HOME": str(home),
                        "CASTRUN_LANG": lang,
                        "PYTHONIOENCODING": "cp1252",
                        "PYTHONPATH": repo_root,
                    }
                )
                proc = subprocess.run(
                    [sys.executable, "-m", "castrun.cli", "inspect", "run-i18n-1", "--origin", "antigravity"],
                    env=sub_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=f"lang={lang} stderr={proc.stderr}")
                self.assertNotIn("UnicodeEncodeError", proc.stderr)

    def test_cli_bilingual_help_top_level_and_subcommands(self) -> None:
        def _capture_help(argv: list[str]) -> tuple[int, str]:
            buf = io.StringIO()
            with (
                patch.dict(
                    os.environ,
                    {"CASTRUN_SUBAGENT": "0", "CASTRUN_WORKER": "0"},
                    clear=False,
                ),
                redirect_stdout(buf),
            ):
                try:
                    rc = cli_main(argv)
                except SystemExit as exc:
                    rc = int(exc.code) if isinstance(exc.code, int) else 1
            return rc, buf.getvalue()

        # 1. Top-level --help under --lang zh-CN vs --lang en
        rc_zh, out_zh = _capture_help(["--lang", "zh-CN", "--help"])
        self.assertEqual(rc_zh, 0)
        self.assertIn("多 Agent 编程编排器", out_zh)
        self.assertIn("覆盖 CLI 输出语言", out_zh)
        self.assertIn("执行计划前预演任务路由分配表", out_zh)

        rc_en, out_en = _capture_help(["--lang", "en", "--help"])
        self.assertEqual(rc_en, 0)
        self.assertIn("Multi-agent coding orchestrator", out_en)
        self.assertIn("CLI output language override", out_en)
        self.assertIn("Preview routing table before running a plan", out_en)

        # 2. Subcommand --help (plan & self install-ide & cast show) under zh-CN and en
        rc_plan_zh, out_plan_zh = _capture_help(["--lang", "zh-CN", "plan", "--help"])
        self.assertEqual(rc_plan_zh, 0)
        self.assertIn("阶段 1 只读需求分析与串行执行计划生成", out_plan_zh)
        self.assertIn("调度主脑来源", out_plan_zh)
        self.assertIn("--with-qa", out_plan_zh)

        rc_plan_en, out_plan_en = _capture_help(["plan", "--lang", "en", "--help"])
        self.assertEqual(rc_plan_en, 0)
        self.assertIn("Stage-1 read-only requirement analysis", out_plan_en)
        self.assertIn("Dispatching client origin", out_plan_en)
        self.assertIn("--with-qa", out_plan_en)

        rc_ide_zh, out_ide_zh = _capture_help(["--lang", "zh-CN", "self", "install-ide", "--help"])
        self.assertEqual(rc_ide_zh, 0)
        self.assertIn("向 IDE 安装打包好的 .vsix 扩展", out_ide_zh)
        self.assertIn("IDE 目标", out_ide_zh)

        rc_ide_en, out_ide_en = _capture_help(["--lang", "en", "self", "install-ide", "--help"])
        self.assertEqual(rc_ide_en, 0)
        self.assertIn("Install packaged .vsix extension into IDE", out_ide_en)
        self.assertIn("IDE target", out_ide_en)

        rc_cast_zh, out_cast_zh = _capture_help(["--lang", "zh-CN", "cast", "show", "--help"])
        self.assertEqual(rc_cast_zh, 0)
        self.assertIn("主控 Agent 身份", out_cast_zh)
        self.assertIn("用于推断当前赛道的工作区/目录路径", out_cast_zh)

        rc_cast_en, out_cast_en = _capture_help(["--lang", "en", "cast", "show", "--help"])
        self.assertEqual(rc_cast_en, 0)
        self.assertIn("Caller agent identity", out_cast_en)
        self.assertIn("Workspace/directory path used to infer current track", out_cast_en)

    def test_preview_warns_non_blocking_on_active_concurrent_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo = root / "demo-repo"
            repo.mkdir(parents=True)
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)

            plan_file = root / "plan.json"
            plan_file.write_text(
                json.dumps(
                    {
                        "run_name": "preview-conflict",
                        "tasks": [
                            {
                                "id": "t1",
                                "workspace": str(repo),
                                "worker": "cursor",
                                "isolation": "direct",
                                "prompt": "edit file",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            wt_plan_file = root / "plan-wt.json"
            wt_plan_file.write_text(
                json.dumps(
                    {
                        "run_name": "preview-wt",
                        "tasks": [
                            {
                                "id": "t1",
                                "workspace": str(repo),
                                "worker": "cursor",
                                "isolation": "worktree",
                                "prompt": "edit in worktree",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            env = {
                "CASTRUN_HOME": str(home),
                "CASTRUN_SUBAGENT": "0",
                "CASTRUN_WORKER": "0",
            }
            with (
                patch.dict(os.environ, env, clear=False),
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                WorkspaceRunLock(
                    [repo],
                    run_id="run-active-holder",
                    run_name="holder-job",
                    origin="cursor",
                    home_override=home,
                ),
            ):
                out_zh = io.StringIO()
                with redirect_stdout(out_zh):
                    rc_zh = cli_main(["preview", str(plan_file), "--lang", "zh-CN"])
                self.assertEqual(rc_zh, 0)
                self.assertIn("活跃并发写入告警", out_zh.getvalue())
                self.assertIn("run-active-holder", out_zh.getvalue())
                self.assertIn("holder-job", out_zh.getvalue())
                self.assertIn(f"pid={os.getpid()}", out_zh.getvalue())
                self.assertIn(str(repo.resolve()), out_zh.getvalue())

                out_en = io.StringIO()
                with redirect_stdout(out_en):
                    rc_en = cli_main(["preview", str(plan_file), "--lang", "en"])
                self.assertEqual(rc_en, 0)
                self.assertIn("Active Concurrent Write Warning", out_en.getvalue())
                self.assertIn("run-active-holder", out_en.getvalue())
                self.assertIn("holder-job", out_en.getvalue())
                self.assertIn(f"pid={os.getpid()}", out_en.getvalue())

                out_json = io.StringIO()
                with redirect_stdout(out_json):
                    rc_json = cli_main(["preview", str(plan_file), "--json", "--lang", "en"])
                self.assertEqual(rc_json, 0)
                payload = json.loads(out_json.getvalue())
                self.assertEqual(len(payload["concurrency_conflicts"]), 1)
                conflict = payload["concurrency_conflicts"][0]
                self.assertEqual(conflict["run_id"], "run-active-holder")
                self.assertEqual(conflict["run_name"], "holder-job")
                self.assertEqual(conflict["origin"], "cursor")
                self.assertEqual(conflict["pid"], os.getpid())

                # worktree isolation should not trigger conflict warnings
                out_wt = io.StringIO()
                with redirect_stdout(out_wt):
                    rc_wt = cli_main(["preview", str(wt_plan_file), "--json"])
                self.assertEqual(rc_wt, 0)
                self.assertEqual(json.loads(out_wt.getvalue())["concurrency_conflicts"], [])

    def test_run_and_resume_run_concurrency_gate_and_allow_concurrent_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".castrun"
            repo_a = root / "repo-a"
            repo_b = root / "repo-b"
            repo_a.mkdir(parents=True)
            repo_b.mkdir(parents=True)
            save_config({**DEFAULT_CONFIG, "default_track": "personal"}, home_override=home)

            plan_file = root / "plan.json"
            plan_file.write_text(
                json.dumps(
                    {
                        "run_name": "cli-gate-run",
                        "tasks": [
                            {
                                "id": "t1",
                                "workspace": str(repo_a),
                                "worker": "cursor",
                                "isolation": "direct",
                                "prompt": "edit a",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            seen_run_calls: list[dict[str, object]] = []

            def _fake_run_plan(_self: DispatcherEngine, plan: PlanSpec, run_id: str | None = None, **kwargs: object) -> RunManifest:
                seen_run_calls.append({"run_id": run_id, **kwargs})
                return RunManifest(
                    run_id=run_id or "r-ok",
                    run_name=plan.run_name,
                    created_at="2026-12-26T00:00:00Z",
                    updated_at="2026-12-26T00:00:00Z",
                    status="completed",
                    plan=plan,
                    routes=[],
                    results={},
                    origin="cursor",
                )

            spawned_cmds: list[list[str]] = []
            real_popen = subprocess.Popen

            class _FakeDetachedProc:
                def __init__(self, pid: int) -> None:
                    self.pid = pid

                def poll(self) -> None:
                    return None

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> object:
                if isinstance(cmd, (list, tuple)) and len(cmd) >= 3 and cmd[1:3] == ["-m", "castrun.cli"]:
                    spawned_cmds.append(list(cmd))
                    return _FakeDetachedProc(os.getpid())
                return real_popen(cmd, *args, **kwargs)

            env = {
                "CASTRUN_HOME": str(home),
                "CASTRUN_SUBAGENT": "0",
                "CASTRUN_WORKER": "0",
            }
            with (
                patch.dict(os.environ, env, clear=False),
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch.object(DispatcherEngine, "run_plan", _fake_run_plan),
                patch("castrun.cli.subprocess.Popen", side_effect=_fake_popen),
                patch("castrun.cli.time.sleep", return_value=None),
                WorkspaceRunLock(
                    [repo_a],
                    run_id="run-holder-a",
                    run_name="holder-a",
                    origin="antigravity",
                    home_override=home,
                ),
            ):
                err_zh = io.StringIO()
                with redirect_stderr(err_zh):
                    rc_blk_zh = cli_main(["run", str(plan_file), "--origin", "cursor", "--no-notify", "--lang", "zh-CN"])
                self.assertEqual(rc_blk_zh, 2)
                self.assertIn("并发写入冲突", err_zh.getvalue())
                self.assertIn("run-holder-a", err_zh.getvalue())
                self.assertIn("--allow-concurrent", err_zh.getvalue())
                self.assertIn('isolation: "worktree"', err_zh.getvalue())
                self.assertEqual(seen_run_calls, [])

                err_en = io.StringIO()
                with redirect_stderr(err_en):
                    rc_blk_en = cli_main(["run", str(plan_file), "--origin", "cursor", "--no-notify", "--lang", "en"])
                self.assertEqual(rc_blk_en, 2)
                self.assertIn("concurrency conflict detected", err_en.getvalue())
                self.assertIn("run-holder-a", err_en.getvalue())
                self.assertIn("--allow-concurrent", err_en.getvalue())
                self.assertEqual(seen_run_calls, [])

                out_ok = io.StringIO()
                with redirect_stdout(out_ok):
                    rc_ok = cli_main(
                        [
                            "run",
                            str(plan_file),
                            "--origin",
                            "cursor",
                            "--no-notify",
                            "--allow-concurrent",
                        ]
                    )
                self.assertEqual(rc_ok, 0)
                self.assertEqual(len(seen_run_calls), 1)
                self.assertTrue(seen_run_calls[0]["allow_concurrent"])

                out_det = io.StringIO()
                with redirect_stdout(out_det):
                    rc_det = cli_main(
                        [
                            "run",
                            str(plan_file),
                            "--origin",
                            "cursor",
                            "--no-notify",
                            "--detach",
                            "--allow-concurrent",
                        ]
                    )
                self.assertEqual(rc_det, 0)
                self.assertEqual(len(spawned_cmds), 1)
                self.assertIn("--allow-concurrent", spawned_cmds[0])
                det_payload = json.loads(out_det.getvalue())
                det_store = RunStore(home_override=home, origin="cursor")
                det_manifest = det_store.load_manifest(det_payload["run_id"])
                det_manifest.status = "completed"
                det_store.save_manifest(det_manifest)

            # TOCTOU race: WorkspaceConflictError thrown by engine.run_plan exits with code 2
            def _raise_conflict(*_args: object, **_kwargs: object) -> RunManifest:
                with WorkspaceRunLock([repo_a], run_id="run-race", run_name="race", origin="cursor", home_override=home):
                    with WorkspaceRunLock([repo_a], run_id="run-other", run_name="other", origin="cursor", home_override=home):
                        pass
                raise AssertionError("unreachable")

            with (
                patch.dict(os.environ, env, clear=False),
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch.object(DispatcherEngine, "run_plan", _raise_conflict),
            ):
                err_race = io.StringIO()
                with redirect_stderr(err_race):
                    rc_race = cli_main(["run", str(plan_file), "--origin", "cursor", "--no-notify", "--lang", "en"])
                self.assertEqual(rc_race, 2)
                self.assertIn("run-race", err_race.getvalue())

            # resume-run: excludes self and checks only pending rerun tasks
            store = RunStore(home_override=home, origin="cursor")
            resume_plan = PlanSpec(
                run_name="resume-gate",
                tasks=[
                    TaskSpec(id="t-done", workspace=str(repo_a), worker="cursor", isolation="direct", prompt="done"),
                    TaskSpec(id="t-fail", workspace=str(repo_b), worker="cursor", isolation="direct", prompt="fail"),
                ],
            )
            resume_routes = [
                RouteDecision(
                    task_id="t-done",
                    track="personal",
                    worker="cursor",
                    model="auto",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(repo_a),
                    primary_repo=str(repo_a),
                ),
                RouteDecision(
                    task_id="t-fail",
                    track="personal",
                    worker="cursor",
                    model="auto",
                    agy_pool=None,
                    isolation="direct",
                    reason="test",
                    workspace_path=str(repo_b),
                    primary_repo=str(repo_b),
                ),
            ]
            manifest = store.init_run("run-resume-cli", resume_plan, resume_routes, status="failed", origin="cursor")
            manifest.results["t-done"] = TaskResult(task_id="t-done", status="completed", worker="cursor", model="auto")
            manifest.results["t-fail"] = TaskResult(task_id="t-fail", status="failed", worker="cursor", model="auto")
            store.save_manifest(manifest)

            seen_resume_calls: list[dict[str, object]] = []

            def _fake_resume_run(_self: DispatcherEngine, run_id: str, **kwargs: object) -> RunManifest:
                seen_resume_calls.append({"run_id": run_id, **kwargs})
                loaded = store.load_manifest(run_id)
                loaded.status = "completed"
                return loaded

            spawned_cmds.clear()
            with (
                patch.dict(os.environ, env, clear=False),
                patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
                patch.object(DispatcherEngine, "resume_run", _fake_resume_run),
                patch("castrun.cli.subprocess.Popen", side_effect=_fake_popen),
                patch("castrun.cli.time.sleep", return_value=None),
            ):
                # Lock on repo_a (completed task) + own lock on repo_b (same run_id) must NOT block
                with (
                    WorkspaceRunLock([repo_a], run_id="run-other-a", run_name="other-a", origin="cursor", home_override=home),
                    WorkspaceRunLock([repo_b], run_id="run-resume-cli", run_name="self", origin="cursor", home_override=home),
                ):
                    out_self = io.StringIO()
                    with redirect_stdout(out_self):
                        rc_self = cli_main(["resume-run", "run-resume-cli", "--origin", "cursor"])
                    self.assertEqual(rc_self, 0)
                    self.assertEqual(len(seen_resume_calls), 1)
                    self.assertFalse(seen_resume_calls[0]["allow_concurrent"])

                # Another run holding repo_b (pending rerun task) MUST block with exit code 2
                with WorkspaceRunLock([repo_b], run_id="run-other-b", run_name="other-b", origin="cursor", home_override=home):
                    err_rb = io.StringIO()
                    with redirect_stderr(err_rb):
                        rc_rb = cli_main(["resume-run", "run-resume-cli", "--origin", "cursor", "--lang", "zh-CN"])
                    self.assertEqual(rc_rb, 2)
                    self.assertIn("run-other-b", err_rb.getvalue())
                    self.assertEqual(len(seen_resume_calls), 1)

                    out_rb_ok = io.StringIO()
                    with redirect_stdout(out_rb_ok):
                        rc_rb_ok = cli_main(
                            ["resume-run", "run-resume-cli", "--origin", "cursor", "--allow-concurrent"]
                        )
                    self.assertEqual(rc_rb_ok, 0)
                    self.assertEqual(len(seen_resume_calls), 2)
                    self.assertTrue(seen_resume_calls[1]["allow_concurrent"])

                    out_rb_det = io.StringIO()
                    with redirect_stdout(out_rb_det):
                        rc_rb_det = cli_main(
                            [
                                "resume-run",
                                "run-resume-cli",
                                "--origin",
                                "cursor",
                                "--detach",
                                "--allow-concurrent",
                            ]
                        )
                    self.assertEqual(rc_rb_det, 0)
                    self.assertEqual(len(spawned_cmds), 1)
                    self.assertIn("--allow-concurrent", spawned_cmds[0])


    def test_plan_spec_shared_context_round_trip(self) -> None:
        base_task = {"id": "t1", "prompt": "do work", "workspace": "/tmp/repo"}

        # Missing shared_context defaults to None
        legacy = PlanSpec.from_dict({"run_name": "legacy-plan", "tasks": [base_task]})
        self.assertIsNone(legacy.shared_context)
        self.assertIsNone(legacy.to_dict()["shared_context"])

        # Whitespace-only shared_context is stripped to None
        blank = PlanSpec.from_dict(
            {"run_name": "blank-ctx", "tasks": [base_task], "shared_context": "   \n\t "}
        )
        self.assertIsNone(blank.shared_context)

        # Populated shared_context round-trips cleanly
        populated = PlanSpec.from_dict(
            {
                "run_name": "with-ctx",
                "tasks": [base_task],
                "shared_context": "  全局约束：仅使用 stdlib，保持 UTF-8。\n",
            }
        )
        self.assertEqual(populated.shared_context, "全局约束：仅使用 stdlib，保持 UTF-8。")
        reloaded = PlanSpec.from_dict(populated.to_dict())
        self.assertEqual(reloaded.shared_context, "全局约束：仅使用 stdlib，保持 UTF-8。")

    def test_task_result_new_fields_backward_compat_and_round_trip(self) -> None:
        # Legacy manifest dict without effort / step_report / report_diff_check
        legacy = TaskResult.from_dict(
            {
                "task_id": "t-legacy",
                "status": "completed",
                "worker": "cursor",
                "model": "auto",
            }
        )
        self.assertIsNone(legacy.effort)
        self.assertIsNone(legacy.step_report)
        self.assertIsNone(legacy.report_diff_check)

        # Round-trip when all three fields are populated
        step_report = {
            "status": "done",
            "files_changed": ["castrun/models.py"],
            "commands_run": ["pytest"],
            "notes": "all green",
        }
        diff_check = {
            "claimed_not_changed": [],
            "changed_not_claimed": ["tests/test_cli_and_adapters.py"],
        }
        full = TaskResult(
            task_id="t-full",
            status="completed",
            worker="antigravity",
            model="gemini-4-neon",
            effort="high",
            step_report=step_report,
            report_diff_check=diff_check,
        )
        reloaded = TaskResult.from_dict(full.to_dict())
        self.assertEqual(reloaded.effort, "high")
        self.assertEqual(reloaded.step_report, step_report)
        self.assertEqual(reloaded.report_diff_check, diff_check)

    def test_compose_task_prompt_prefix_cache_order(self) -> None:
        shared_ctx = "全局约定：保持纯标准库，不要改无关文件。"
        shared_refs = ["/repo/docs/context/shared-spec.md"]
        write_dirs = {"sample-web": "/repo/sample-web"}
        read_dirs = {"sample-api": "/repo/sample-api"}

        dep_res = TaskResult(
            task_id="t0",
            status="completed",
            worker="antigravity",
            model="gemini-4-neon",
            changed_files={"sample-web": ["src/base.ts"]},
            response_summary="base ready",
        )
        task_a = TaskSpec(
            id="ta",
            workspace="sample-ws",
            context_files=shared_refs,
            owned_paths=["src/feature-a/"],
            verify_cmd="pnpm test:a",
            verify_strict=True,
            prompt="实现功能 A。补充单测。",
        )
        task_b = TaskSpec(
            id="tb",
            workspace="sample-ws",
            context_files=shared_refs,
            owned_paths=["src/feature-b/"],
            verify_cmd="pnpm test:b",
            verify_strict=True,
            prompt="实现功能 B。检查边界。",
        )
        route = RouteDecision(
            task_id="ta",
            track="default",
            worker="antigravity",
            model="gemini-4-neon",
            agy_pool="Gemini Models",
            isolation="direct",
            reason="default",
            workspace_path="/repo/sample-ws.code-workspace",
            primary_repo="/repo/sample-web",
            write_repos=["sample-web"],
            read_repos=["sample-api"],
        )

        prompt_a = compose_task_prompt(
            task=task_a,
            route=route,
            dependency_summaries={"t0": dep_res},
            execution_write_dirs=write_dirs,
            execution_read_dirs=read_dirs,
            shared_context=shared_ctx,
        )
        prompt_b = compose_task_prompt(
            task=task_b,
            route=route,
            dependency_summaries=None,
            execution_write_dirs=write_dirs,
            execution_read_dirs=read_dirs,
            shared_context=shared_ctx,
        )

        # Neither starts with task opening line; both start with ## 公共上下文
        self.assertTrue(prompt_a.startswith("## 公共上下文\n"))
        self.assertTrue(prompt_b.startswith("## 公共上下文\n"))
        self.assertFalse(prompt_a.startswith(task_opening_line(task_a.prompt)))
        self.assertFalse(prompt_b.startswith(task_opening_line(task_b.prompt)))

        # Byte-for-byte identical prefix through ## 公共上下文, ## 边界, and ## 参考
        marker = "\n\n## 白名单\n"
        prefix_a = prompt_a.split(marker, 1)[0]
        prefix_b = prompt_b.split(marker, 1)[0]
        self.assertEqual(prefix_a, prefix_b)
        self.assertIn("## 公共上下文", prefix_a)
        self.assertIn("## 边界", prefix_a)
        self.assertIn("## 参考", prefix_a)

        # Strict section order on prompt_a
        order = [
            "## 公共上下文",
            "## 边界",
            "## 参考",
            "## 白名单",
            "## 上游",
            "## 任务",
            "## 验证",
        ]
        positions = [prompt_a.index(h) for h in order]
        self.assertEqual(positions, sorted(positions))

        # Blank or None shared_context omits ## 公共上下文
        for empty_ctx in (None, "", "   \n  "):
            p = compose_task_prompt(
                task=task_b,
                route=route,
                execution_write_dirs=write_dirs,
                execution_read_dirs=read_dirs,
                shared_context=empty_ctx,
            )
            self.assertNotIn("## 公共上下文", p)
            self.assertTrue(p.startswith("## 边界\n"))


if __name__ == "__main__":
    unittest.main()
