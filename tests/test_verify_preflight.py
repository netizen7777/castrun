"""Tests for path- and script-aware verify_cmd preflight checks and severity splitting."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, get_runs_dir, save_config
from castrun.context_adapters import analyze_plan_risks, split_plan_risks
from castrun.engine import DispatcherEngine
from castrun.models import PlanSpec, RouteDecision, RunManifest, TaskResult, TaskSpec
from castrun.store import RunStore


def _single_task_plan(
    workspace: str,
    verify_cmd: str,
    *,
    owned_paths: list[str] | None = None,
    isolation: str | None = None,
    bootstrap_strategy: str = "auto",
) -> PlanSpec:
    return PlanSpec(
        run_name="preflight-test",
        tasks=[
            TaskSpec(
                id="t1",
                prompt="implement feature",
                workspace=workspace,
                owned_paths=["src/app.py"] if owned_paths is None else owned_paths,
                verify_cmd=verify_cmd,
                isolation=isolation,
                bootstrap_strategy=bootstrap_strategy,
            )
        ],
    )


def test_missing_verify_path_executable_with_and_without_venv(tmp_path: Path) -> None:
    repo = tmp_path / "sample-app"
    repo.mkdir()

    # Missing .venv/bin/python in repo root triggers error with python3/python fallback suggestion
    missing_plan = _single_task_plan(str(repo), ".venv/bin/python -m pytest tests/test_app.py")
    risks = analyze_plan_risks(missing_plan)
    hit = next((r for r in risks if r["code"] == "missing_verify_path_executable"), None)
    assert hit is not None
    assert hit["severity"] == "error"
    assert ".venv/bin/python" in hit["message"]
    assert ("python3" in hit["message"]) or ("python" in hit["message"])
    # Path-qualified command must not be misclassified as missing_verify_binary
    assert all(r["code"] != "missing_verify_binary" for r in risks)

    # Create stub file at .venv/bin/python (no +x required for cross-platform compatibility)
    venv_py = repo / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
    assert analyze_plan_risks(missing_plan) == []

    # Subdirectory referencing missing local .venv/bin/python suggests repo-root ../.venv/bin/python
    sub = repo / "packages" / "api"
    sub.mkdir(parents=True)
    sub_plan = _single_task_plan(
        str(repo),
        "cd packages/api && .venv/bin/python -m pytest tests/test_api.py",
        owned_paths=["packages/api/main.py"],
    )
    sub_risks = analyze_plan_risks(sub_plan)
    sub_hit = next((r for r in sub_risks if r["code"] == "missing_verify_path_executable"), None)
    assert sub_hit is not None
    assert sub_hit["severity"] == "error"
    assert "../../.venv/bin/python" in sub_hit["message"]

    # Windows-style backslash path is also checked as a path executable, not a bare binary
    win_plan = _single_task_plan(str(repo), r".venv\Scripts\python.exe -m pytest tests/test_app.py")
    win_risks = analyze_plan_risks(win_plan)
    assert any(r["code"] == "missing_verify_path_executable" and r["severity"] == "error" for r in win_risks)
    assert all(r["code"] != "missing_verify_binary" for r in win_risks)

    # Dynamic expansion ($VAR / backticks) and unresolved repo_root do not false-positive
    dyn_plan = _single_task_plan(str(repo), "$VENV_DIR/bin/python -m pytest tests/test_app.py")
    assert all(r["code"] != "missing_verify_path_executable" for r in analyze_plan_risks(dyn_plan))

    unresolved_plan = _single_task_plan(
        str(tmp_path / "does-not-exist-ws"),
        ".venv/bin/python -m pytest tests/test_app.py",
    )
    assert all(r["code"] != "missing_verify_path_executable" for r in analyze_plan_risks(unresolved_plan))


def test_missing_verify_cwd_respects_owned_paths_and_missing_repo_root(tmp_path: Path) -> None:
    repo = tmp_path / "sample-app"
    repo.mkdir()
    (repo / "packages" / "existing").mkdir(parents=True)

    # Missing cd target -> error
    bad_plan = _single_task_plan(str(repo), "cd packages/missing && echo ok")
    bad_risks = analyze_plan_risks(bad_plan)
    hit = next((r for r in bad_risks if r["code"] == "missing_verify_cwd"), None)
    assert hit is not None
    assert hit["severity"] == "error"
    assert "packages/missing" in hit["message"]

    # Existing directory -> no error
    ok_plan = _single_task_plan(str(repo), "cd packages/existing && echo ok")
    assert all(r["code"] != "missing_verify_cwd" for r in analyze_plan_risks(ok_plan))

    # New directory covered by owned_paths (exact dir or file inside dir) -> no false positive
    for owned in (["packages/newpkg"], ["packages/newpkg/"], ["packages/newpkg/index.ts"]):
        covered_plan = _single_task_plan(
            str(repo),
            "cd packages/newpkg && echo ok",
            owned_paths=owned,
        )
        assert all(
            r["code"] != "missing_verify_cwd" for r in analyze_plan_risks(covered_plan)
        ), f"owned={owned}"

    # Special cd targets (-, ~, $VAR) are skipped
    for cmd in ("cd - && echo ok", "cd ~ && echo ok", "cd $TARGET_DIR && echo ok"):
        special_plan = _single_task_plan(str(repo), cmd)
        assert all(r["code"] != "missing_verify_cwd" for r in analyze_plan_risks(special_plan))

    # When repo_root cannot be resolved (None), cd check does not false-positive
    missing_ws_plan = _single_task_plan(str(tmp_path / "unknown-ws"), "cd packages/missing && echo ok")
    assert all(r["code"] != "missing_verify_cwd" for r in analyze_plan_risks(missing_ws_plan))


def test_missing_package_script_checks_scripts_and_skips_builtins(tmp_path: Path) -> None:
    repo = tmp_path / "sample-web"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps(
            {
                "name": "sample-web",
                "scripts": {
                    "dev": "vite",
                    "build": "vite build",
                    "test": "vitest run",
                    "typecheck": "tsc --noEmit",
                    "lint": "eslint .",
                    "format": "prettier --write .",
                    "extra": "echo extra",
                },
            }
        ),
        encoding="utf-8",
    )

    for bad_cmd in (
        "npm run bad-script",
        "pnpm bad-script",
        "pnpm run bad-script",
        "yarn bad-script",
        "yarn run bad-script",
    ):
        plan = _single_task_plan(str(repo), bad_cmd, owned_paths=["src/index.ts"])
        risks = analyze_plan_risks(plan)
        hit = next((r for r in risks if r["code"] == "missing_package_script"), None)
        assert hit is not None, f"expected missing_package_script for {bad_cmd}"
        assert hit["severity"] == "error"
        assert "bad-script" in hit["message"]
        # Lists at most 6 available scripts (7th script 'extra' should be truncated)
        assert "`dev`" in hit["message"]
        assert "`extra`" not in hit["message"]

    # Valid scripts and built-in package manager subcommands do not trigger missing_package_script
    for ok_cmd in (
        "npm run test",
        "pnpm test",
        "pnpm run typecheck",
        "yarn build",
        "pnpm install",
        "npm ci",
        "pnpm exec eslint src/index.ts",
        "yarn add -D vitest",
        "pnpm --filter web bad-script",
    ):
        plan = _single_task_plan(str(repo), ok_cmd, owned_paths=["src/index.ts"])
        assert all(
            r["code"] != "missing_package_script" for r in analyze_plan_risks(plan)
        ), f"unexpected missing_package_script for {ok_cmd}"

    # Respects cd into a subpackage with its own package.json
    sub = repo / "ui"
    sub.mkdir()
    (sub / "package.json").write_text(
        json.dumps({"name": "ui", "scripts": {"check": "echo ok"}}),
        encoding="utf-8",
    )
    sub_bad = _single_task_plan(str(repo), "cd ui && pnpm missing-ui-script", owned_paths=["ui/src/a.ts"])
    assert any(
        r["code"] == "missing_package_script" and r["severity"] == "error"
        for r in analyze_plan_risks(sub_bad)
    )
    sub_ok = _single_task_plan(str(repo), "cd ui && pnpm check", owned_paths=["ui/src/a.ts"])
    assert all(r["code"] != "missing_package_script" for r in analyze_plan_risks(sub_ok))


def test_probe_detects_missing_python_module(tmp_path: Path) -> None:
    repo = tmp_path / "sample-py"
    repo.mkdir()

    bad_mod_cmd = f'"{sys.executable}" -m nonexistent_mod_xyz_123'
    bad_plan = _single_task_plan(str(repo), bad_mod_cmd)

    # Static mode (probe=False) does not run the Python subprocess probe
    assert all(r["code"] != "missing_python_module" for r in analyze_plan_risks(bad_plan, probe=False))

    # Probe mode (probe=True) flags nonexistent module as error
    probed = analyze_plan_risks(bad_plan, probe=True)
    hit = next((r for r in probed if r["code"] == "missing_python_module"), None)
    assert hit is not None
    assert hit["severity"] == "error"
    assert "nonexistent_mod_xyz_123" in hit["message"]

    # Existing stdlib module passes probe cleanly
    ok_plan = _single_task_plan(str(repo), f'"{sys.executable}" -m json --help')
    assert all(r["code"] != "missing_python_module" for r in analyze_plan_risks(ok_plan, probe=True))


def test_worktree_unbootstrapped_venv_warning(tmp_path: Path) -> None:
    repo = tmp_path / "sample-wt"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")

    # worktree + bootstrap_strategy='none' + .venv/bin/python -> warning
    wt_none_plan = _single_task_plan(
        str(repo),
        ".venv/bin/python -m pytest tests/test_app.py",
        isolation="worktree",
        bootstrap_strategy="none",
    )
    risks = analyze_plan_risks(wt_none_plan)
    hit = next((r for r in risks if r["code"] == "verify_worktree_unbootstrapped_venv"), None)
    assert hit is not None
    assert hit["severity"] == "warning"

    # node_modules/.bin also triggers the warning
    (repo / "node_modules" / ".bin").mkdir(parents=True)
    (repo / "node_modules" / ".bin" / "vitest").write_text("#!/bin/sh\n", encoding="utf-8")
    wt_node_plan = _single_task_plan(
        str(repo),
        "./node_modules/.bin/vitest run src/a.test.ts",
        owned_paths=["src/a.ts"],
        isolation="worktree",
        bootstrap_strategy="none",
    )
    assert any(
        r["code"] == "verify_worktree_unbootstrapped_venv" and r["severity"] == "warning"
        for r in analyze_plan_risks(wt_node_plan)
    )

    # bootstrap_strategy='auto' or isolation='direct' does not trigger
    wt_auto_plan = _single_task_plan(
        str(repo),
        ".venv/bin/python -m pytest tests/test_app.py",
        isolation="worktree",
        bootstrap_strategy="auto",
    )
    assert all(r["code"] != "verify_worktree_unbootstrapped_venv" for r in analyze_plan_risks(wt_auto_plan))

    direct_none_plan = _single_task_plan(
        str(repo),
        ".venv/bin/python -m pytest tests/test_app.py",
        isolation="direct",
        bootstrap_strategy="none",
    )
    assert all(r["code"] != "verify_worktree_unbootstrapped_venv" for r in analyze_plan_risks(direct_none_plan))


def test_split_plan_risks_and_severity_contract(tmp_path: Path) -> None:
    repo = tmp_path / "sample-mixed"
    repo.mkdir()

    plan = PlanSpec(
        run_name="mixed-severity",
        tasks=[
            TaskSpec(
                id="t-mix",
                prompt="do work",
                workspace=str(repo),
                owned_paths=[],  # warning: missing_owned_paths
                verify_cmd="nonexistent_bin_xyz_999 && .venv/bin/python -m pytest",
            )
        ],
    )
    risks = analyze_plan_risks(plan)
    assert risks
    for item in risks:
        assert set(item.keys()) == {"task_id", "code", "severity", "message"}
        assert item["severity"] in ("error", "warning")

    errors, warnings = split_plan_risks(risks)
    assert {r["code"] for r in errors} == {"missing_verify_binary", "missing_verify_path_executable"}
    assert {r["code"] for r in warnings} == {"missing_owned_paths"}
    assert all(r["severity"] == "error" for r in errors)
    assert all(r["severity"] == "warning" for r in warnings)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)


def _cli_env(home: Path) -> dict[str, str]:
    return {
        "CASTRUN_HOME": str(home),
        "CASTRUN_SUBAGENT": "0",
        "CASTRUN_WORKER": "0",
    }


def test_cli_preview_blocks_on_preflight_errors_and_supports_probe(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "sample-app"
    _init_git_repo(repo)
    save_config(DEFAULT_CONFIG, home_override=home)

    # Plan with both an error (missing .venv/bin/python) and a warning (missing owned_paths)
    plan_file = tmp_path / "plan-error.json"
    plan_file.write_text(
        json.dumps(
            {
                "run_name": "preview-err",
                "tasks": [
                    {
                        "id": "t1",
                        "workspace": str(repo),
                        "prompt": "implement feature",
                        "verify_cmd": ".venv/bin/python -m pytest tests/test_app.py",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with (
        patch.dict(os.environ, _cli_env(home), clear=False),
        patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
    ):
        # Without --strict, preview still exits 2 on preflight errors and prints separate blocks
        md_buf = io.StringIO()
        with redirect_stdout(md_buf):
            rc_md = cli_main(["preview", str(plan_file), "--lang", "zh-CN"])
        assert rc_md == 2
        md_out = md_buf.getvalue()
        assert "预检阻塞错误" in md_out
        assert "任务粒度与上下文风险提示" in md_out

        # --json includes both errors and warnings and exits 2 without --strict
        json_buf = io.StringIO()
        with redirect_stdout(json_buf):
            rc_json = cli_main(["preview", str(plan_file), "--json", "--lang", "en"])
        assert rc_json == 2
        payload = json.loads(json_buf.getvalue())
        assert {e["code"] for e in payload["errors"]} == {"missing_verify_path_executable"}
        assert {w["code"] for w in payload["warnings"]} == {"missing_owned_paths"}

        # --probe detects missing Python module (static preview exits 0; --probe exits 2)
        probe_plan = tmp_path / "plan-probe.json"
        probe_plan.write_text(
            json.dumps(
                {
                    "run_name": "preview-probe",
                    "tasks": [
                        {
                            "id": "t-mod",
                            "workspace": str(repo),
                            "owned_paths": ["src/app.py"],
                            "prompt": "check module",
                            "verify_cmd": f'"{sys.executable}" -m nonexistent_mod_xyz_987',
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        static_buf = io.StringIO()
        with redirect_stdout(static_buf):
            rc_static = cli_main(["preview", str(probe_plan), "--json"])
        assert rc_static == 0
        static_payload = json.loads(static_buf.getvalue())
        assert static_payload["errors"] == []

        probe_buf = io.StringIO()
        with redirect_stdout(probe_buf):
            rc_probe = cli_main(["preview", str(probe_plan), "--probe", "--json"])
        assert rc_probe == 2
        probe_payload = json.loads(probe_buf.getvalue())
        assert {e["code"] for e in probe_payload["errors"]} == {"missing_python_module"}


def test_cli_run_preflight_blocks_without_creating_run_dir_and_allows_ignore(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "sample-app"
    _init_git_repo(repo)
    save_config(DEFAULT_CONFIG, home_override=home)

    plan_file = tmp_path / "plan-bad-run.json"
    plan_file.write_text(
        json.dumps(
            {
                "run_name": "run-preflight-gate",
                "tasks": [
                    {
                        "id": "t1",
                        "workspace": str(repo),
                        "owned_paths": ["src/app.py"],
                        "prompt": "implement feature",
                        "verify_cmd": ".venv/bin/python -m pytest tests/test_app.py",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    runs_root = get_runs_dir(home, origin="cursor")
    called_run_ids: list[str] = []

    def _fake_run_plan(
        _self: DispatcherEngine,
        plan: PlanSpec,
        run_id: str | None = None,
        **_kwargs: object,
    ) -> RunManifest:
        rid = run_id or "run-fake"
        called_run_ids.append(rid)
        return RunManifest(
            run_id=rid,
            run_name=plan.run_name,
            created_at="2026-12-26T00:00:00Z",
            updated_at="2026-12-26T00:00:00Z",
            status="completed",
            plan=plan,
            results={
                "t1": TaskResult(
                    task_id="t1",
                    status="completed",
                    worker="cursor",
                    model="auto",
                )
            },
        )

    with (
        patch.dict(os.environ, _cli_env(home), clear=False),
        patch.object(DispatcherEngine, "run_plan", _fake_run_plan),
    ):
        # Blocked without --ignore-preflight: exits 2, never runs engine, never creates run dir
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc_blocked = cli_main(
                ["run", str(plan_file), "--run-id", "run-blocked-1", "--origin", "cursor", "--no-notify"]
            )
        assert rc_blocked == 2
        assert "--ignore-preflight" in err_buf.getvalue()
        assert called_run_ids == []
        assert not (runs_root / "run-blocked-1").exists()

        # Also blocked in --detach mode without spawning subprocess or creating run dir
        err_detach = io.StringIO()
        with (
            patch("castrun.cli._start_detached_run") as detach_mock,
            redirect_stderr(err_detach),
        ):
            rc_detach_blocked = cli_main(
                [
                    "run",
                    str(plan_file),
                    "--run-id",
                    "run-blocked-detach",
                    "--origin",
                    "cursor",
                    "--detach",
                ]
            )
        assert rc_detach_blocked == 2
        detach_mock.assert_not_called()
        assert not (runs_root / "run-blocked-detach").exists()

        # Passing --ignore-preflight proceeds
        out_ok = io.StringIO()
        err_ok = io.StringIO()
        with redirect_stdout(out_ok), redirect_stderr(err_ok):
            rc_allowed = cli_main(
                [
                    "run",
                    str(plan_file),
                    "--run-id",
                    "run-ignored-1",
                    "--origin",
                    "cursor",
                    "--no-notify",
                    "--ignore-preflight",
                ]
            )
        assert rc_allowed == 0
        assert called_run_ids == ["run-ignored-1"]
        assert "--ignore-preflight" in err_ok.getvalue()


def test_cli_resume_run_checks_only_rerun_tasks(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "sample-app"
    _init_git_repo(repo)
    save_config(DEFAULT_CONFIG, home_override=home)

    store = RunStore(home_override=home, origin="cursor")

    def _route(tid: str) -> RouteDecision:
        return RouteDecision(
            task_id=tid,
            track="default",
            worker="cursor",
            model="auto",
            agy_pool=None,
            isolation="direct",
            reason="test",
            workspace_path=str(repo),
            primary_repo=str(repo),
        )

    # Case 1: Completed task t1 has stale broken verify_cmd, failed task t2 has valid verify_cmd -> allowed!
    plan_ok_rerun = PlanSpec(
        run_name="resume-skip-completed",
        tasks=[
            TaskSpec(
                id="t1",
                prompt="done task",
                workspace=str(repo),
                owned_paths=["src/a.py"],
                verify_cmd=".venv/bin/python -m pytest tests/test_a.py",
            ),
            TaskSpec(
                id="t2",
                prompt="failed task",
                workspace=str(repo),
                owned_paths=["src/b.py"],
                depends_on=["t1"],
                verify_cmd="echo ok",
            ),
        ],
    )
    m1 = store.init_run("run-resume-ok", plan_ok_rerun, [_route("t1"), _route("t2")], status="failed", origin="cursor")
    m1.results["t1"] = TaskResult(task_id="t1", status="completed", worker="cursor", model="auto")
    m1.results["t2"] = TaskResult(task_id="t2", status="failed", worker="cursor", model="auto")
    store.save_manifest(m1)

    # Case 2: Failed task t2 itself has broken verify_cmd -> blocked unless --ignore-preflight or plan.json fixed
    plan_bad_rerun = PlanSpec(
        run_name="resume-block-rerun",
        tasks=[
            TaskSpec(
                id="t1",
                prompt="done task",
                workspace=str(repo),
                owned_paths=["src/a.py"],
                verify_cmd="echo ok",
            ),
            TaskSpec(
                id="t2",
                prompt="failed task",
                workspace=str(repo),
                owned_paths=["src/b.py"],
                depends_on=["t1"],
                verify_cmd=".venv/bin/python -m pytest tests/test_b.py",
            ),
        ],
    )
    m2 = store.init_run("run-resume-bad", plan_bad_rerun, [_route("t1"), _route("t2")], status="failed", origin="cursor")
    m2.results["t1"] = TaskResult(task_id="t1", status="completed", worker="cursor", model="auto")
    m2.results["t2"] = TaskResult(task_id="t2", status="failed", worker="cursor", model="auto")
    store.save_manifest(m2)

    resumed_ids: list[str] = []

    def _fake_resume_run(
        _self: DispatcherEngine,
        run_id: str,
        **_kwargs: object,
    ) -> RunManifest:
        resumed_ids.append(run_id)
        loaded = store.load_manifest(run_id)
        loaded.status = "completed"
        return loaded

    with (
        patch.dict(os.environ, _cli_env(home), clear=False),
        patch.object(DispatcherEngine, "resume_run", _fake_resume_run),
    ):
        # Case 1 passes because t1 is already completed and only t2 is checked
        out1 = io.StringIO()
        with redirect_stdout(out1):
            rc1 = cli_main(["resume-run", "run-resume-ok", "--origin", "cursor"])
        assert rc1 == 0
        assert resumed_ids == ["run-resume-ok"]

        # Case 2 blocks with exit code 2 because t2 is scheduled to rerun and has a blocking preflight error
        err2 = io.StringIO()
        with redirect_stderr(err2):
            rc2 = cli_main(["resume-run", "run-resume-bad", "--origin", "cursor"])
        assert rc2 == 2
        assert "--ignore-preflight" in err2.getvalue()
        assert resumed_ids == ["run-resume-ok"]

        # Case 2 succeeds with --ignore-preflight
        out2_ig = io.StringIO()
        err2_ig = io.StringIO()
        with redirect_stdout(out2_ig), redirect_stderr(err2_ig):
            rc2_ig = cli_main(["resume-run", "run-resume-bad", "--origin", "cursor", "--ignore-preflight"])
        assert rc2_ig == 0
        assert resumed_ids == ["run-resume-ok", "run-resume-bad"]

        # Case 2 also prefers edited <run_dir>/plan.json over stale manifest.plan
        fixed_plan = PlanSpec.from_dict(plan_bad_rerun.to_dict())
        fixed_plan.tasks[1].verify_cmd = "echo fixed"
        (store.run_dir("run-resume-bad") / "plan.json").write_text(
            json.dumps(fixed_plan.to_dict()),
            encoding="utf-8",
        )
        out2_fixed = io.StringIO()
        with redirect_stdout(out2_fixed):
            rc2_fixed = cli_main(["resume-run", "run-resume-bad", "--origin", "cursor"])
        assert rc2_fixed == 0
        assert resumed_ids == ["run-resume-ok", "run-resume-bad", "run-resume-bad"]


def test_analyze_plan_risks_and_preview_block_unsafe_context_files(tmp_path: Path) -> None:
    from castrun.planner import validate_serial_exec_plan

    fake_home = tmp_path / "home"
    castrun_home = fake_home / ".castrun"
    repo = tmp_path / "sample-app"
    _init_git_repo(repo)
    save_config(DEFAULT_CONFIG, home_override=castrun_home)

    unsafe_brief = fake_home / ".gemini" / "antigravity" / "brain" / "conv-1" / "scratch" / "task-t1-brief.md"
    unsafe_brief.parent.mkdir(parents=True, exist_ok=True)
    unsafe_brief.write_text("# brief\n", encoding="utf-8")

    safe_brief_dir = fake_home / ".castrun" / "plans" / "antigravity" / "demo"
    safe_brief_dir.mkdir(parents=True, exist_ok=True)
    ok_brief = safe_brief_dir / "task-t1-brief.md"
    ok_brief.write_text("# safe brief\n", encoding="utf-8")

    rel_escape = os.path.relpath(unsafe_brief, repo)
    rel_escape_plan = PlanSpec(
        run_name="unsafe-rel-ctx",
        tasks=[
            TaskSpec(
                id="t1",
                prompt="implement fix",
                workspace=str(repo),
                isolation="direct",
                owned_paths=["src/app.py"],
                context_files=[rel_escape],
            )
        ],
    )

    unsafe_plan = PlanSpec(
        run_name="unsafe-ctx",
        tasks=[
            TaskSpec(
                id="t1",
                prompt="implement fix",
                workspace=str(repo),
                isolation="direct",
                owned_paths=["src/app.py"],
                context_files=[str(unsafe_brief)],
            )
        ],
    )
    safe_plan = PlanSpec(
        run_name="safe-ctx",
        tasks=[
            TaskSpec(
                id="t1",
                prompt="implement fix",
                workspace=str(repo),
                isolation="direct",
                owned_paths=["src/app.py"],
                context_files=[str(ok_brief)],
            )
        ],
    )

    env = {
        **_cli_env(fake_home / ".castrun"),
        "HOME": str(fake_home),
        "USERPROFILE": str(fake_home),
    }
    with (
        patch.dict(os.environ, env, clear=False),
        patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
    ):
        risks = analyze_plan_risks(unsafe_plan)
        errors, _warnings = split_plan_risks(risks)
        assert any(r["code"] == "unsafe_context_path" and r["severity"] == "error" for r in errors)
        assert any("~/.castrun/plans/" in r["message"] for r in errors)

        assert analyze_plan_risks(safe_plan) == []

        rel_errors, _ = split_plan_risks(analyze_plan_risks(rel_escape_plan))
        assert any(r["code"] == "unsafe_context_path" and r["severity"] == "error" for r in rel_errors)

        validation = validate_serial_exec_plan(unsafe_plan.to_dict(), config=DEFAULT_CONFIG)
        assert validation["ok"] is False
        assert any(e["code"] == "unsafe_context_path" for e in validation["errors"])

        plan_file = safe_brief_dir / "plan.json"
        plan_file.write_text(json.dumps(unsafe_plan.to_dict()), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli_main(["preview", str(plan_file), "--json"])
        assert rc == 2
        payload = json.loads(out.getvalue())
        assert any(e["code"] == "unsafe_context_path" for e in payload["errors"])

