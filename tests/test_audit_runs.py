"""Tests for cross-run diagnostics (`castrun audit --runs`)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from castrun.audit import _sanitize_error_signature, audit_runs, format_runs_audit
from castrun.cli import main as cli_main
from castrun.i18n import get_runtime_lang, set_runtime_lang


def _write_run(
    root: Path,
    run_id: str,
    *,
    created_at: str = "2026-12-28T10:00:00+00:00",
    mode: str | None = "run",
    status: str = "completed",
    plan_tasks: list[dict[str, Any]] | None = None,
    routes: list[dict[str, Any]] | None = None,
    results: dict[str, dict[str, Any]] | None = None,
    summaries: dict[str, dict[str, Any] | str] | None = None,
) -> Path:
    rdir = root / run_id
    rdir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "run_name": run_id,
        "status": status,
        "created_at": created_at,
        "plan": {"run_name": run_id, "tasks": plan_tasks or []},
        "routes": routes or [],
        "results": results or {},
    }
    if mode is not None:
        manifest["mode"] = mode
    (rdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if summaries:
        for tid, payload in summaries.items():
            tdir = rdir / "tasks" / tid
            tdir.mkdir(parents=True, exist_ok=True)
            spath = tdir / "summary.json"
            if isinstance(payload, str):
                spath.write_text(payload, encoding="utf-8")
            else:
                spath.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                )
    return rdir


def test_empty_dir_and_corrupt_json_tolerance(tmp_path: Path) -> None:
    empty_report = audit_runs(runs_dir=tmp_path / "missing")
    assert empty_report["scope"]["runs_scanned"] == 0
    assert empty_report["scope"]["runs_matched"] == 0
    assert empty_report["scope"]["skipped_corrupt_runs"] == 0
    assert empty_report["overview"]["total_runs"] == 0
    assert empty_report["overview"]["task_success_rate"] == 0.0

    runs_root = tmp_path / "runs"
    runs_root.mkdir()
    corrupt_dir = runs_root / "run-corrupt-1"
    corrupt_dir.mkdir()
    (corrupt_dir / "manifest.json").write_text("{not valid json", encoding="utf-8")

    corrupt_list_dir = runs_root / "run-corrupt-2"
    corrupt_list_dir.mkdir()
    (corrupt_list_dir / "manifest.json").write_text('["not", "a", "dict"]', encoding="utf-8")

    _write_run(
        runs_root,
        "run-good",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "model-a",
                "status": "completed",
                "duration_seconds": 12.5,
                "attempts": [{"worker": "cursor"}],
            }
        },
        summaries={"t1": "{corrupt summary json"},
    )

    report = audit_runs(runs_dir=runs_root)
    assert report["scope"]["runs_scanned"] == 3
    assert report["scope"]["runs_matched"] == 1
    assert report["scope"]["skipped_corrupt_runs"] == 2
    assert report["overview"]["total_tasks"] == 1
    assert report["overview"]["completed_tasks"] == 1


def test_health_metrics_worker_stats_and_cost_aggregation(tmp_path: Path) -> None:
    runs_root = tmp_path / "runs"
    _write_run(
        runs_root,
        "run-01",
        created_at="2026-12-29T10:00:00Z",
        mode="run",
        status="completed_with_errors",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "sonnet",
                "status": "completed",
                "duration_seconds": 10.0,
                "attempts": [{"worker": "cursor"}],
                "usage": {"total_cost_usd": 0.12},
            },
            "t2": {
                "task_id": "t2",
                "worker": "cursor",
                "model": "sonnet",
                "status": "completed",
                "duration_seconds": 20.0,
                "attempts": [{"worker": "cursor"}, {"worker": "cursor"}],
                "out_of_bounds_files": {"sample-app": ["src/shared.py"]},
                "ask_count": 2,
                "report_diff_check": {"mismatch": True, "changed_not_claimed": ["src/shared.py"]},
                "usage": {"total_cost_usd": 0.25},
            },
            "t3": {
                "task_id": "t3",
                "worker": "antigravity",
                "model": "pro",
                "status": "verify_failed",
                "verify_error_kind": "test_failure",
                "duration_seconds": 30.0,
                "attempts": [{"worker": "antigravity"}],
                "read_only_violation": True,
                "rate_limited": True,
                "fallback_from": "cursor",
                "rolled_back": True,
                "usage": {"total_cost_usd": 0.08},
            },
            "t4": {
                "task_id": "t4",
                "worker": "antigravity",
                "model": "pro",
                "status": "failed",
                "error": "Timed out after 300s",
                "duration_seconds": 40.0,
                "attempts": [{"worker": "antigravity"}, {"worker": "antigravity"}],
                "read_repo_violations": {"ref-repo": ["README.md"]},
                "pending_question": {"question": "Which branch?"},
                "usage": {"total_cost_usd": 0.15},
            },
            "t5": {
                "task_id": "t5",
                "worker": "antigravity",
                "model": "pro",
                "status": "skipped",
                "error": "Skipped because an upstream dependency failed",
                "duration_seconds": 0.0,
            },
        },
    )

    report = audit_runs(runs_dir=runs_root)
    ov = report["overview"]
    assert ov["total_runs"] == 1
    assert ov["total_tasks"] == 5
    assert ov["actionable_tasks"] == 4
    assert ov["completed_tasks"] == 2
    assert ov["verify_failed_tasks"] == 1
    assert ov["failed_tasks"] == 1
    assert ov["skipped_tasks"] == 1
    assert ov["task_success_rate"] == pytest.approx(0.5)
    assert ov["first_pass_rate"] == pytest.approx(0.25)
    assert ov["retry_tasks"] == 2
    assert ov["retry_rate"] == pytest.approx(0.5)
    assert ov["oob_tasks"] == 1
    assert ov["oob_rate"] == pytest.approx(0.25)
    assert ov["read_violation_tasks"] == 2
    assert ov["rate_limited_tasks"] == 1
    assert ov["fallback_tasks"] == 1
    assert ov["ask_tasks"] == 2
    assert ov["total_asks"] == 3
    assert ov["rolled_back_tasks"] == 1
    assert ov["report_mismatch_tasks"] == 1
    assert ov["avg_duration_seconds"] == pytest.approx(25.0)

    workers = {(w["worker"], w["model"]): w for w in report["workers"]}
    assert workers[("antigravity", "pro")]["tasks"] == 3
    assert workers[("antigravity", "pro")]["completed"] == 0
    assert workers[("antigravity", "pro")]["failed"] == 1
    assert workers[("antigravity", "pro")]["verify_failed"] == 1
    assert workers[("antigravity", "pro")]["retries"] == 1
    assert workers[("antigravity", "pro")]["rate_limited"] == 1
    assert workers[("antigravity", "pro")]["total_cost_usd"] == pytest.approx(0.23)

    assert workers[("cursor", "sonnet")]["tasks"] == 2
    assert workers[("cursor", "sonnet")]["completed"] == 2
    assert workers[("cursor", "sonnet")]["success_rate"] == pytest.approx(1.0)
    assert workers[("cursor", "sonnet")]["retries"] == 1
    assert workers[("cursor", "sonnet")]["oob"] == 1
    assert workers[("cursor", "sonnet")]["avg_duration_seconds"] == pytest.approx(15.0)
    assert workers[("cursor", "sonnet")]["total_cost_usd"] == pytest.approx(0.37)


def test_mistake_classes_cascade_separation_top_oob_and_recommendations(tmp_path: Path) -> None:
    runs_root = tmp_path / "runs"
    _write_run(
        runs_root,
        "run-a",
        created_at="2026-12-28T10:00:00Z",
        status="failed",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "m1",
                "status": "verify_failed",
                "verify_error_kind": "command_not_found",
                "verify_output": "pytest: command not found",
                "out_of_bounds_files": {"sample-app": ["src/common.py", "src/utils.py"]},
            },
            "t2": {
                "task_id": "t2",
                "worker": "cursor",
                "model": "m1",
                "status": "skipped",
                "error": "Skipped because an upstream dependency failed",
            },
        },
    )
    _write_run(
        runs_root,
        "run-b",
        created_at="2026-12-29T10:00:00Z",
        status="failed",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "m1",
                "status": "verify_failed",
                "verify_error_kind": "command_not_found",
                "verify_output": "pytest: command not found",
                "out_of_bounds_files": {"sample-app": ["src/common.py"]},
                "read_only_violation": True,
            },
            "t2": {
                "task_id": "t2",
                "worker": "cursor",
                "model": "m1",
                "status": "skipped",
                "error": "Skipped because an upstream dependency failed",
            },
        },
    )
    _write_run(
        runs_root,
        "run-c",
        created_at="2026-12-30T01:00:00Z",
        status="failed",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "antigravity",
                "model": "m2",
                "status": "failed",
                "error": "runner process not running",
                "read_only_violation": True,
            },
        },
    )

    report = audit_runs(runs_dir=runs_root)
    by_id = {m["class_id"]: m for m in report["mistake_classes"]}

    assert by_id["verify_failed:command_not_found"]["count"] == 2
    assert by_id["verify_failed:command_not_found"]["repeated"] is True
    assert by_id["verify_failed:command_not_found"]["is_cascade"] is False
    assert by_id["verify_failed:command_not_found"]["recommendation_key"] == "audit.runs.rec.verify_env"

    assert by_id["out_of_bounds"]["count"] == 2
    assert by_id["out_of_bounds"]["repeated"] is True
    assert by_id["read_only_violation"]["count"] == 2
    assert by_id["read_only_violation"]["repeated"] is True
    assert by_id["runner_stopped"]["count"] == 1
    assert by_id["runner_stopped"]["repeated"] is False

    # upstream_skipped is marked as cascade and must not appear in root-cause recommendations
    assert by_id["upstream_skipped"]["count"] == 2
    assert by_id["upstream_skipped"]["repeated"] is True
    assert by_id["upstream_skipped"]["is_cascade"] is True

    assert report["top_oob_paths"] == [
        {"path": "src/common.py", "count": 2},
        {"path": "src/utils.py", "count": 1},
    ]

    rec_ids = [r["class_id"] for r in report["recommendations"]]
    assert "upstream_skipped" not in rec_ids
    assert "runner_stopped" not in rec_ids
    # Lever order: architecture_or_config -> whitelist_or_scope -> verification_or_lint
    assert rec_ids == [
        "read_only_violation",
        "out_of_bounds",
        "verify_failed:command_not_found",
    ]


def test_path_sanitization_unix_and_windows_no_leakage(tmp_path: Path) -> None:
    unix_sig = _sanitize_error_signature(
        "FileNotFoundError: /Users/alice/secret-repo/a.py failed after 120s"
    )
    win_sig = _sanitize_error_signature(
        r"OSError: cannot open C:\Users\alice\secret\b.py at line 42"
    )
    assert "<path>" in unix_sig
    assert "<path>" in win_sig
    for secret in ("alice", "secret-repo", "secret", "a.py", "b.py"):
        assert secret not in unix_sig
        assert secret not in win_sig

    runs_root = tmp_path / "runs"
    _write_run(
        runs_root,
        "run-u1",
        status="failed",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "m1",
                "status": "failed",
                "error": "ImportError in /Users/alice/secret-repo/a.py (code 1)",
            },
            "t2": {
                "task_id": "t2",
                "worker": "cursor",
                "model": "m1",
                "status": "failed",
                "error": r"ImportError in C:\Users\alice\secret\b.py (code 2)",
            },
        },
    )

    report = audit_runs(runs_dir=runs_root)
    assert len(report["mistake_classes"]) == 1
    mc = report["mistake_classes"][0]
    assert mc["count"] == 2
    assert mc["repeated"] is True
    assert "<path>" in mc["class_id"]
    assert "<path>" in mc["sample_detail"]

    rendered = format_runs_audit(report)
    for leaked in ("/Users/alice", r"C:\Users\alice", "secret-repo", "secret", "a.py", "b.py"):
        assert leaked not in mc["class_id"]
        assert leaked not in mc["sample_detail"]
        assert leaked not in rendered


def test_filters_days_limit_workspace_mode_and_origins(tmp_path: Path) -> None:
    home = tmp_path / "castrun_home"
    agy_runs = home / "runs" / "antigravity"
    cur_runs = home / "runs" / "cursor"

    # Legacy manifest without mode -> normalized as "run"
    _write_run(
        agy_runs,
        "run-old",
        created_at="2026-12-01T10:00:00Z",
        mode=None,
        plan_tasks=[{"id": "t1", "workspace": "/Users/demo/repos/sample-app"}],
        results={"t1": {"task_id": "t1", "worker": "cursor", "model": "m1", "status": "completed"}},
    )
    _write_run(
        agy_runs,
        "run-recent-cast",
        created_at="2026-12-28T10:00:00Z",
        mode="cast",
        plan_tasks=[{"id": "t1", "workspace": "sample-app"}],
        results={"t1": {"task_id": "t1", "worker": "cursor", "model": "m1", "status": "completed"}},
    )
    _write_run(
        agy_runs,
        "run-recent-other-ws",
        created_at="2026-12-29T10:00:00Z",
        mode="run",
        routes=[{"task_id": "t1", "workspace_alias": "Other-Repo", "workspace_path": "/Users/demo/other-repo"}],
        results={"t1": {"task_id": "t1", "worker": "cursor", "model": "m1", "status": "completed"}},
    )
    _write_run(
        cur_runs,
        "run-cursor-origin",
        created_at="2026-12-29T12:00:00Z",
        mode="run",
        plan_tasks=[{"id": "t1", "workspace": "sample-app"}],
        results={"t1": {"task_id": "t1", "worker": "antigravity", "model": "m2", "status": "completed"}},
    )

    now = datetime(2026, 12, 30, 0, 0, 0, tzinfo=timezone.utc)

    # Origin isolation
    r_agy = audit_runs(home_override=home, origin="antigravity", now=now)
    assert r_agy["scope"]["origin"] == "antigravity"
    assert r_agy["scope"]["runs_matched"] == 3

    # all_origins=True aggregates across antigravity + cursor
    r_all = audit_runs(home_override=home, origin="antigravity", all_origins=True, now=now)
    assert r_all["scope"]["origin"] == "all"
    assert r_all["scope"]["runs_matched"] == 4

    # days filter excludes run-old (29 days old)
    r_days = audit_runs(home_override=home, origin="antigravity", days=7, now=now)
    assert r_days["scope"]["runs_matched"] == 2

    # limit filter keeps only newest 1
    r_limit = audit_runs(home_override=home, origin="antigravity", limit=1, now=now)
    assert r_limit["scope"]["runs_matched"] == 1
    assert r_limit["overview"]["runs_by_mode"]["run"] == 1

    # workspace filter: case-insensitive match on alias and path leaf
    r_ws_leaf = audit_runs(home_override=home, origin="antigravity", workspace="SAMPLE-APP", now=now)
    assert r_ws_leaf["scope"]["runs_matched"] == 2
    r_ws_alias = audit_runs(home_override=home, origin="antigravity", workspace="other-repo", now=now)
    assert r_ws_alias["scope"]["runs_matched"] == 1

    # mode filter
    r_cast = audit_runs(home_override=home, origin="antigravity", mode="cast", now=now)
    assert r_cast["scope"]["runs_matched"] == 1
    assert r_cast["overview"]["runs_by_mode"]["cast"] == 1

    r_run = audit_runs(home_override=home, origin="antigravity", mode="run", now=now)
    assert r_run["scope"]["runs_matched"] == 2
    assert r_run["overview"]["runs_by_mode"]["run"] == 2


def test_summary_json_backfills_missing_tasks_and_fields(tmp_path: Path) -> None:
    runs_root = tmp_path / "runs"
    _write_run(
        runs_root,
        "run-partial-manifest",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "",
                "status": "completed",
                "duration_seconds": 15.0,
            }
        },
        summaries={
            "t1": {
                "task_id": "t1",
                "worker": "should-not-overwrite",
                "model": "sonnet-backfilled",
                "usage": {"total_cost_usd": 0.11},
            },
            "t2": {
                "task_id": "t2",
                "worker": "antigravity",
                "model": "pro-only-in-summary",
                "status": "failed",
                "error": "Timed out",
                "duration_seconds": 45.0,
            },
        },
    )

    report = audit_runs(runs_dir=runs_root)
    assert report["overview"]["total_tasks"] == 2
    assert report["overview"]["completed_tasks"] == 1
    assert report["overview"]["failed_tasks"] == 1
    workers = {(w["worker"], w["model"]): w for w in report["workers"]}
    assert ("cursor", "sonnet-backfilled") in workers
    assert workers[("cursor", "sonnet-backfilled")]["total_cost_usd"] == pytest.approx(0.11)
    assert ("antigravity", "pro-only-in-summary") in workers


def test_format_runs_audit_bilingual_and_healthy_state(tmp_path: Path) -> None:
    runs_root = tmp_path / "runs"
    _write_run(
        runs_root,
        "run-healthy",
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "m1",
                "status": "completed",
                "duration_seconds": 8.0,
                "attempts": [{"worker": "cursor"}],
            }
        },
    )

    prev_lang = get_runtime_lang()
    try:
        set_runtime_lang("zh-CN")
        report_zh = audit_runs(runs_dir=runs_root)
        text_zh = format_runs_audit(report_zh)
        assert "跨 Run 历史诊断" in text_zh
        assert "执行健康度总览" in text_zh
        assert "未发现重复出现的根因失败模式" in text_zh

        set_runtime_lang("en")
        report_en = audit_runs(runs_dir=runs_root)
        text_en = format_runs_audit(report_en)
        assert "Cross-Run Diagnostics" in text_en
        assert "Execution Health Overview" in text_en
        assert "healthy" in text_en.lower()
    finally:
        set_runtime_lang(prev_lang)


def test_cli_audit_runs_and_validation_and_compat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "castrun_home"
    agy_runs = home / "runs" / "antigravity"
    _write_run(
        agy_runs,
        "run-cli-1",
        plan_tasks=[{"id": "t1", "workspace": "sample-app"}],
        results={
            "t1": {
                "task_id": "t1",
                "worker": "cursor",
                "model": "m1",
                "status": "completed",
                "duration_seconds": 5.0,
            }
        },
    )
    monkeypatch.setenv("CASTRUN_HOME", str(home))

    # --runs text output
    rc = cli_main(["audit", "--runs", "--origin", "antigravity"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "run=1" in captured.out or "1" in captured.out

    # --runs --json output
    rc = cli_main(["audit", "--runs", "--json", "--origin", "antigravity", "--workspace", "sample-app"])
    captured = capsys.readouterr()
    assert rc == 0
    payload = json.loads(captured.out)
    assert payload["scope"]["runs_matched"] == 1
    assert payload["overview"]["completed_tasks"] == 1

    # Conflict: --runs with conversation_id -> exit 2
    rc = cli_main(["audit", "--runs", "conv-123"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err.strip()

    # Runs-only flags without --runs -> exit 2
    for bad_argv in (
        ["audit", "--days", "7"],
        ["audit", "--workspace", "sample-app"],
        ["audit", "--limit", "5"],
        ["audit", "--mode", "run"],
        ["audit", "--all-origins"],
    ):
        rc = cli_main(bad_argv)
        captured = capsys.readouterr()
        assert rc == 2, f"Expected exit 2 for {bad_argv}"
        assert captured.err.strip()

    # Non-positive --days / --limit -> exit 2
    for bad_argv in (
        ["audit", "--runs", "--days", "0"],
        ["audit", "--runs", "--days", "-2"],
        ["audit", "--runs", "--limit", "0"],
        ["audit", "--runs", "--limit", "-5"],
    ):
        rc = cli_main(bad_argv)
        captured = capsys.readouterr()
        assert rc == 2, f"Expected exit 2 for {bad_argv}"
        assert captured.err.strip()

    # Backward compatibility: `castrun audit <conv_id>`
    brain_dir = tmp_path / "brain"
    log_dir = brain_dir / "conv-compat" / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "transcript.jsonl").write_text(
        json.dumps(
            {
                "source": "MODEL",
                "step_index": 1,
                "created_at": "2026-12-29T00:00:00Z",
                "model": "demo-model",
                "input_tokens": 1200,
                "cache_read_tokens": 8800,
                "output_tokens": 300,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    import castrun.audit as audit_mod

    monkeypatch.setattr(audit_mod, "BRAIN_DIR", brain_dir)
    rc = cli_main(["audit", "conv-compat", "--json", "--origin", "antigravity"])
    captured = capsys.readouterr()
    assert rc == 0
    conv_payload = json.loads(captured.out)
    assert conv_payload["conversation_id"] == "conv-compat"
    assert conv_payload["total_steps"] == 1
