"""Comprehensive unit tests for retention config merge and core archive engine."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from castrun.archive import (
    BLOCK_ACTIVE_STATUS,
    BLOCK_GIT_TRACKED,
    BLOCK_NON_GIT_DEGRADED,
    BLOCK_PINNED,
    BLOCK_REFERENCED_BY_ACTIVE_RUN,
    BLOCK_UNCLEANED_WORKTREE,
    BLOCK_UNSAFE_PATH,
    BLOCK_WITHIN_RECENT_QUOTA,
    archive_items,
    archive_repo_temp,
    cleanup_stale_previews,
    extract_archive_preview,
    get_archive_summary,
    list_archived,
    list_pins,
    load_retention_config,
    maybe_run_auto_archive,
    purge_items,
    restore_item,
    scan_archive,
    scan_repo_artifacts,
    set_pin,
)
from castrun.config import (
    DEFAULT_CONFIG,
    DEFAULT_RETENTION_CONFIG,
    clear_config_cache,
    get_archive_dir,
    get_archive_meta_path,
    get_plans_dir,
    get_runs_dir,
)
from castrun.monitor_config import (
    DEFAULT_MONITOR_CONFIG,
    clear_monitor_config_cache,
    load_monitor_config,
    normalize_monitor_config,
    save_monitor_config,
)
from castrun.security import UnsafePathError

NOW = 1_800_000_000.0
DAY = 86400.0


@pytest.fixture(autouse=True)
def _reset_caches():
    clear_config_cache()
    clear_monitor_config_cache()
    yield
    clear_config_cache()
    clear_monitor_config_cache()


def _iso_at(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _create_run(
    home: Path,
    run_id: str,
    *,
    origin: str = "antigravity",
    status: str = "completed",
    age_days: float = 10.0,
    workspace: str = "/Users/demo/sample-app",
    context_files: list[str] | None = None,
    worktrees: dict[str, str] | None = None,
    task_status: str = "completed",
    runner_pid: int | None = None,
    extra_manifest: dict | None = None,
) -> Path:
    rdir = get_runs_dir(home, origin=origin) / run_id
    rdir.mkdir(parents=True, exist_ok=True)
    ts = NOW - age_days * DAY
    iso = _iso_at(ts)
    manifest = {
        "run_id": run_id,
        "run_name": f"name-{run_id}",
        "status": status,
        "created_at": iso,
        "updated_at": iso,
        "origin": origin,
        "plan": {
            "run_name": f"name-{run_id}",
            "tasks": [
                {
                    "id": "t1",
                    "prompt": "do work",
                    "workspace": workspace,
                    "context_files": context_files or [],
                }
            ],
        },
        "routes": [
            {
                "task_id": "t1",
                "track": "default",
                "worker": "antigravity",
                "model": "gemini-flash",
                "agy_pool": None,
                "isolation": "direct",
                "reason": "test",
                "workspace_path": workspace,
                "primary_repo": workspace,
            }
        ],
        "results": {
            "t1": {
                "task_id": "t1",
                "status": task_status,
                "worker": "antigravity",
                "model": "gemini-flash",
                "worktrees": worktrees or {},
            }
        },
    }
    if extra_manifest:
        manifest.update(extra_manifest)
    (rdir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (rdir / "notes.txt").write_text(f"payload for {run_id}\n", encoding="utf-8")
    if runner_pid is not None:
        (rdir / "runner.pid").write_text(f"{runner_pid}\n", encoding="utf-8")
    os.utime(rdir / "manifest.json", (ts, ts))
    os.utime(rdir / "notes.txt", (ts, ts))
    os.utime(rdir, (ts, ts))
    return rdir


def _create_plan(
    home: Path,
    plan_key: str,
    *,
    origin: str = "antigravity",
    age_days: float = 10.0,
) -> Path:
    pdir = get_plans_dir(home, origin=origin) / plan_key
    pdir.mkdir(parents=True, exist_ok=True)
    ts = NOW - age_days * DAY
    brief = pdir / "brief.md"
    brief.write_text(f"# Plan {plan_key}\n", encoding="utf-8")
    os.utime(brief, (ts, ts))
    os.utime(pdir, (ts, ts))
    return pdir


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Demo User"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)


# ---------------------------------------------------------------------------
# 1. Config precedence, clamping, paths, and JSONC preservation
# ---------------------------------------------------------------------------


def test_retention_config_precedence_and_jsonc_preservation(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    home.mkdir()

    assert DEFAULT_CONFIG["retention"] == DEFAULT_RETENTION_CONFIG
    assert DEFAULT_MONITOR_CONFIG["retention"] == DEFAULT_RETENTION_CONFIG
    assert get_archive_dir(home) == home.resolve() / "archive"
    assert get_archive_dir(home, "Cursor") == home.resolve() / "archive" / "cursor"
    assert get_archive_meta_path(home) == home.resolve() / "state" / "archive-meta.json"
    with pytest.raises(ValueError):
        get_archive_dir(home, "../escape")

    # Defaults when no files exist
    assert load_retention_config(home_override=home) == DEFAULT_RETENTION_CONFIG

    # config.json with JSONC comments overrides defaults
    jsonc = """// keep my comment
{
  /* block comment */
  "retention": {
    "completed_run_days": 14,
    "failed_run_days": 5,
    "keep_recent_per_workspace": 2,
  },
}
"""
    cfg_path = home / "config.json"
    cfg_path.write_text(jsonc, encoding="utf-8")
    before_bytes = cfg_path.read_bytes()

    from_cfg = load_retention_config(home_override=home)
    assert from_cfg["completed_run_days"] == 14
    assert from_cfg["failed_run_days"] == 5
    assert from_cfg["keep_recent_per_workspace"] == 2
    assert from_cfg["auto_archive"] is False
    assert cfg_path.read_bytes() == before_bytes

    # monitor.json overrides config.json without touching config.json
    save_monitor_config(
        {"retention": {"auto_archive": True, "completed_run_days": 21}},
        home_override=home,
    )
    merged = load_retention_config(home_override=home)
    assert merged["auto_archive"] is True
    assert merged["completed_run_days"] == 21
    assert merged["failed_run_days"] == 5  # inherited from config.json
    assert merged["keep_recent_per_workspace"] == 2
    assert cfg_path.read_bytes() == before_bytes

    # Clamping & invalid value normalization
    clamped = normalize_monitor_config(
        {
            "retention": {
                "auto_archive": "yes",  # invalid bool -> default False
                "completed_run_days": 9999,  # clamp 365
                "failed_run_days": 0,  # clamp 1
                "orphan_plan_days": True,  # bool rejected -> default 7
                "keep_recent_per_workspace": -5,  # clamp 0
                "purge_after_archive_days": 50000,  # clamp 3650
                "repo_tracked_globs": [],  # empty -> fallback to defaults
                "repo_temp_globs": ["  ", 123],  # no valid strings -> fallback to defaults
            }
        }
    )["retention"]
    assert clamped["auto_archive"] is False
    assert clamped["completed_run_days"] == 365
    assert clamped["failed_run_days"] == 1
    assert clamped["orphan_plan_days"] == 7
    assert clamped["keep_recent_per_workspace"] == 0
    assert clamped["purge_after_archive_days"] == 3650
    assert clamped["repo_tracked_globs"] == DEFAULT_RETENTION_CONFIG["repo_tracked_globs"]
    assert clamped["repo_temp_globs"] == DEFAULT_RETENTION_CONFIG["repo_temp_globs"]


# ---------------------------------------------------------------------------
# 2. All 7 guardrails + coupled plan/run archival
# ---------------------------------------------------------------------------


def test_guardrail_active_status_and_uncleaned_worktree(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)

    # 1a. Active run status
    _create_run(home, "run-running", status="running", age_days=20)
    # 1b. Alive runner.pid (current process)
    _create_run(home, "run-live-pid", status="completed", age_days=20, runner_pid=os.getpid())
    # 1c. Non-terminal task status
    _create_run(home, "run-task-active", status="completed", age_days=20, task_status="needs_input")
    # 2. Uncleaned worktree dir still on disk
    wt_dir = tmp_path / "wt-demo"
    wt_dir.mkdir()
    _create_run(home, "run-wt", status="completed", age_days=20, worktrees={"repo": str(wt_dir)})
    # Eligible completed & failed runs
    _create_run(home, "run-ok", status="completed", age_days=10)
    _create_run(home, "run-fail", status="failed", age_days=4)

    scan = scan_archive(home_override=home, origin="antigravity", now=NOW)
    by_id = {r["id"]: r for r in scan["runs"]}

    assert BLOCK_ACTIVE_STATUS in by_id["run-running"]["blocked_reasons"]
    assert BLOCK_ACTIVE_STATUS in by_id["run-live-pid"]["blocked_reasons"]
    assert BLOCK_ACTIVE_STATUS in by_id["run-task-active"]["blocked_reasons"]
    assert BLOCK_UNCLEANED_WORKTREE in by_id["run-wt"]["blocked_reasons"]
    assert by_id["run-ok"]["eligible"] is True
    assert by_id["run-fail"]["eligible"] is True


def test_guardrail_referenced_by_active_run_and_coupled_archive(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)

    plan_dir = _create_plan(home, "20261201-feature", age_days=15)
    brief = plan_dir / "brief.md"
    _create_run(home, "run-ref", status="completed", age_days=15, context_files=[str(brief)])

    # Standalone scan blocks plan because run-ref is still active
    scan = scan_archive(home_override=home, origin="antigravity", now=NOW)
    p_entry = scan["plans"][0]
    assert BLOCK_REFERENCED_BY_ACTIVE_RUN in p_entry["blocked_reasons"]
    assert p_entry["referencing_run_ids"] == ["run-ref"]

    # Explicit plan-only archive is still blocked
    only_plan = archive_items(["plan:20261201-feature"], home_override=home, origin="antigravity", now=NOW)
    assert only_plan["archived"] == []
    assert only_plan["blocked"][0]["blocked_reasons"] == [BLOCK_REFERENCED_BY_ACTIVE_RUN]

    # Coupled archival in the same batch succeeds and records cross-links
    coupled = archive_items(
        ["run:run-ref", "plan:20261201-feature"],
        home_override=home,
        origin="antigravity",
        now=NOW,
    )
    assert len(coupled["archived"]) == 2
    assert not plan_dir.exists()
    assert not (get_runs_dir(home, origin="antigravity") / "run-ref").exists()

    archived_by_id = {e["item_id"]: e for e in list_archived(home_override=home, origin="antigravity")}
    assert archived_by_id["plan:20261201-feature"]["related_run_ids"] == ["run-ref"]
    assert str(plan_dir) in archived_by_id["run:run-ref"]["related_plan_paths"]


def test_guardrail_pinned_and_within_recent_quota(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 2}}, home_override=home)

    _create_run(home, "run-1", age_days=30)
    _create_run(home, "run-2", age_days=20)
    _create_run(home, "run-3", age_days=10)

    # Pin oldest run-1
    set_pin("run:run-1", True, reason="keep baseline", home_override=home, origin="antigravity", now=NOW)
    pins = list_pins(home_override=home, origin="antigravity")
    assert [p["item_id"] for p in pins] == ["run:run-1"]

    scan = scan_archive(home_override=home, origin="antigravity", now=NOW)
    by_id = {r["id"]: r for r in scan["runs"]}
    assert BLOCK_PINNED in by_id["run-1"]["blocked_reasons"]
    assert BLOCK_WITHIN_RECENT_QUOTA in by_id["run-2"]["blocked_reasons"]
    assert BLOCK_WITHIN_RECENT_QUOTA in by_id["run-3"]["blocked_reasons"]

    # Rule archive skips all three
    rule_res = archive_items(None, home_override=home, origin="antigravity", now=NOW)
    assert rule_res["archived"] == []

    # Explicit archive bypasses within_recent_quota for run-2, but still blocks pinned run-1
    explicit_res = archive_items(
        ["run:run-1", "run:run-2"],
        home_override=home,
        origin="antigravity",
        now=NOW,
    )
    assert [e["id"] for e in explicit_res["archived"]] == ["run-2"]
    assert explicit_res["blocked"][0]["item_id"] == "run:run-1"
    assert BLOCK_PINNED in explicit_res["blocked"][0]["blocked_reasons"]

    # Unpinning allows archival
    set_pin("run:run-1", False, home_override=home, origin="antigravity", now=NOW)
    unpinned_res = archive_items(["run:run-1"], home_override=home, origin="antigravity", now=NOW)
    assert [e["id"] for e in unpinned_res["archived"]] == ["run-1"]


def test_guardrail_unsafe_path_external_symlink(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)

    outside = tmp_path / "secret.txt"
    outside.write_text("sensitive\n", encoding="utf-8")
    rdir = _create_run(home, "run-sym", age_days=20)
    os.symlink(outside, rdir / "escape-link")

    scan = scan_archive(home_override=home, origin="antigravity", now=NOW)
    assert BLOCK_UNSAFE_PATH in scan["runs"][0]["blocked_reasons"]

    res = archive_items(["run:run-sym"], home_override=home, origin="antigravity", now=NOW)
    assert res["archived"] == []
    assert BLOCK_UNSAFE_PATH in res["blocked"][0]["blocked_reasons"]
    assert rdir.exists()


# ---------------------------------------------------------------------------
# 3. Atomic failure preservation, stale .tmp cleanup, safe restore & malicious tar
# ---------------------------------------------------------------------------


def test_atomic_archive_preserves_source_on_failure_and_cleans_stale_tmp(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)

    rdir = _create_run(home, "run-fail-pack", age_days=15)
    stale_tmp = get_archive_dir(home, origin="antigravity") / "runs" / "2026-12" / "old.tar.gz.tmp"
    stale_tmp.parent.mkdir(parents=True, exist_ok=True)
    stale_tmp.write_bytes(b"partial")

    # Scan cleans stale .tmp
    scan = scan_archive(home_override=home, origin="antigravity", now=NOW)
    assert str(stale_tmp) in scan["stale_tmp_cleaned"]
    assert not stale_tmp.exists()

    # Simulate failure during index save -> source must remain untouched and no archive left behind
    with patch("castrun.archive._save_index", side_effect=OSError("disk full")):
        res = archive_items(["run:run-fail-pack"], home_override=home, origin="antigravity", now=NOW)
    assert res["archived"] == []
    assert len(res["errors"]) == 1
    assert rdir.is_dir()
    assert (rdir / "notes.txt").read_text(encoding="utf-8") == "payload for run-fail-pack\n"
    assert list_archived(home_override=home, origin="antigravity") == []


def test_restore_and_reject_malicious_tar(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)

    rdir = _create_run(home, "run-restore", age_days=15)
    res = archive_items(["run:run-restore"], home_override=home, origin="antigravity", now=NOW)
    assert len(res["archived"]) == 1
    assert not rdir.exists()

    # Refuse restore if original_path already exists
    rdir.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        restore_item("run:run-restore", home_override=home, origin="antigravity", now=NOW)
    rdir.rmdir()

    # Normal restore succeeds
    restored = restore_item("run:run-restore", home_override=home, origin="antigravity", now=NOW)
    assert restored["restored_path"] == str(rdir)
    assert (rdir / "notes.txt").read_text(encoding="utf-8") == "payload for run-restore\n"
    assert list_archived(home_override=home, origin="antigravity") == []

    # Re-archive and replace tar with malicious payloads (traversal, absolute, escaping symlink)
    res2 = archive_items(["run:run-restore"], home_override=home, origin="antigravity", now=NOW)
    tar_path = Path(res2["archived"][0]["archive_path"])

    def _write_malicious_tar(kind: str) -> None:
        with tarfile.open(tar_path, "w:gz") as tf:
            if kind == "traversal":
                info = tarfile.TarInfo(name="../evil.txt")
                data = b"pwned"
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            elif kind == "absolute":
                info = tarfile.TarInfo(name="/etc/evil.txt")
                data = b"pwned"
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            elif kind == "symlink":
                info = tarfile.TarInfo(name="run-restore/bad-link")
                info.type = tarfile.SYMTYPE
                info.linkname = "../../../../etc/passwd"
                tf.addfile(info)
            elif kind == "hardlink":
                info = tarfile.TarInfo(name="run-restore/bad-hardlink")
                info.type = tarfile.LNKTYPE
                info.linkname = "../../outside"
                tf.addfile(info)

    for attack in ("traversal", "absolute", "symlink", "hardlink"):
        _write_malicious_tar(attack)
        with pytest.raises(UnsafePathError):
            restore_item("run:run-restore", home_override=home, origin="antigravity", now=NOW)
        assert not rdir.exists()


# ---------------------------------------------------------------------------
# 4. Preview cache (30-min TTL) & Purge with audit
# ---------------------------------------------------------------------------


def test_preview_cache_and_ttl_cleanup(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    preview_root = tmp_path / "preview-cache"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)

    _create_run(home, "run-prev", age_days=15)
    archive_items(["run:run-prev"], home_override=home, origin="antigravity", now=NOW)

    first = extract_archive_preview(
        "run:run-prev",
        home_override=home,
        origin="antigravity",
        preview_root=preview_root,
        ttl_seconds=1800,
        now=NOW,
    )
    assert first["cached"] is False
    pdir = Path(first["preview_dir"])
    assert (pdir / "run-prev" / "notes.txt").is_file()

    # Second call within TTL hits cache
    second = extract_archive_preview(
        "run:run-prev",
        home_override=home,
        origin="antigravity",
        preview_root=preview_root,
        ttl_seconds=1800,
        now=NOW + 600,
    )
    assert second["cached"] is True
    assert second["preview_dir"] == first["preview_dir"]

    # After TTL expires (>1800s since last access at NOW+600), cleanup prunes it
    cleaned = cleanup_stale_previews(preview_root=preview_root, ttl_seconds=1800, now=NOW + 600 + 1801)
    assert str(pdir) in cleaned["removed"]
    assert not pdir.exists()


def test_purge_requires_confirm_respects_pin_tolerates_missing_and_audits(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config(
        {"retention": {"keep_recent_per_workspace": 0, "purge_after_archive_days": 30}},
        home_override=home,
    )

    _create_run(home, "run-p1", age_days=15)
    _create_run(home, "run-p2", age_days=15)
    res = archive_items(None, home_override=home, origin="antigravity", now=NOW)
    assert len(res["archived"]) == 2

    # Pin run-p2 while archived
    set_pin("run:run-p2", True, home_override=home, origin="antigravity", now=NOW)

    # Dry-run without apply+confirm deletes nothing
    later = NOW + 35 * DAY
    dry = purge_items(None, apply=True, confirm=False, home_override=home, origin="antigravity", now=later)
    assert dry["dry_run"] is True
    assert [i["item_id"] for i in dry["would_purge"]] == ["run:run-p1"]
    assert dry["blocked"][0]["item_id"] == "run:run-p2"
    assert len(list_archived(home_override=home, origin="antigravity")) == 2

    # Manually remove .tar.gz for run-p1 to verify missing-file tolerance
    p1_tar = Path([e for e in res["archived"] if e["id"] == "run-p1"][0]["archive_path"])
    p1_tar.unlink()

    applied = purge_items(
        None,
        apply=True,
        confirm=True,
        home_override=home,
        origin="antigravity",
        operator_surface="monitor_ui",
        now=later,
    )
    assert applied["dry_run"] is False
    assert len(applied["purged"]) == 1
    assert applied["purged"][0]["item_id"] == "run:run-p1"
    assert applied["purged"][0]["archive_file_existed"] is False
    assert applied["blocked"][0]["item_id"] == "run:run-p2"

    audit_path = get_archive_dir(home, origin="antigravity") / "audit.jsonl"
    audit_rows = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    purge_rows = [r for r in audit_rows if r.get("action") == "purge"]
    assert len(purge_rows) == 1
    assert purge_rows[0]["item_id"] == "run:run-p1"
    assert purge_rows[0]["operator_surface"] == "monitor_ui"


# ---------------------------------------------------------------------------
# 5. Git vs non-Git repo domain rules
# ---------------------------------------------------------------------------


def test_repo_domain_git_tracked_vs_untracked_and_non_git_degradation(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "sample-app"
    _init_git_repo(repo)

    old_ts = NOW - 20 * DAY

    # Git-tracked plan doc -> read-only warning
    tracked_doc = repo / "docs" / "plans" / "2026-demo.md"
    tracked_doc.parent.mkdir(parents=True, exist_ok=True)
    tracked_doc.write_text("# Plan\n", encoding="utf-8")
    # Git-tracked file matching temp glob -> MUST be blocked by git_tracked
    tracked_temp = repo / "tracked.plan.json"
    tracked_temp.write_text('{"run_name": "tracked"}\n', encoding="utf-8")
    subprocess.run(["git", "add", str(tracked_doc), str(tracked_temp)], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add tracked docs"], cwd=str(repo), check=True)
    os.utime(tracked_doc, (old_ts, old_ts))
    os.utime(tracked_temp, (old_ts, old_ts))

    # Untracked temp artifacts -> eligible for archival
    qa_run = repo / ".qa-artifacts" / "20261201-run"
    qa_run.mkdir(parents=True, exist_ok=True)
    qa_report = qa_run / "report.md"
    qa_report.write_text("ok\n", encoding="utf-8")
    os.utime(qa_report, (old_ts, old_ts))
    os.utime(qa_run, (old_ts, old_ts))

    scan = scan_repo_artifacts(repo, home_override=home, origin="antigravity", now=NOW)
    assert scan["is_git"] is True
    assert scan["degraded"] is False
    assert any(w["rel_path"] == "docs/plans/2026-demo.md" and w["git_tracked"] for w in scan["tracked_warnings"])

    cands_by_rel = {c["rel_path"]: c for c in scan["temp_candidates"]}
    assert BLOCK_GIT_TRACKED in cands_by_rel["tracked.plan.json"]["blocked_reasons"]
    assert cands_by_rel[".qa-artifacts/20261201-run"]["eligible"] is True

    # Archive repo temp: archives untracked QA dir, never touches tracked.plan.json
    arch = archive_repo_temp(repo, home_override=home, origin="antigravity", now=NOW)
    assert len(arch["archived"]) == 1
    assert arch["archived"][0]["rel_path"] == ".qa-artifacts/20261201-run"
    assert not qa_run.exists()
    assert tracked_temp.is_file()
    assert tracked_doc.is_file()

    # Non-Git directory degrades to read-only and refuses archival
    non_git = tmp_path / "plain-folder"
    qa_plain = non_git / ".qa-artifacts" / "old-run"
    qa_plain.mkdir(parents=True, exist_ok=True)
    rep_plain = qa_plain / "report.md"
    rep_plain.write_text("plain\n", encoding="utf-8")
    os.utime(rep_plain, (old_ts, old_ts))
    os.utime(qa_plain, (old_ts, old_ts))

    ng_scan = scan_repo_artifacts(non_git, home_override=home, origin="antigravity", now=NOW)
    assert ng_scan["is_git"] is False
    assert ng_scan["degraded"] is True
    assert ng_scan["read_only"] is True
    assert BLOCK_NON_GIT_DEGRADED in ng_scan["temp_candidates"][0]["blocked_reasons"]

    ng_arch = archive_repo_temp(non_git, home_override=home, origin="antigravity", now=NOW)
    assert ng_arch["degraded"] is True
    assert ng_arch["archived"] == []
    assert qa_plain.is_dir()


# ---------------------------------------------------------------------------
# 6. Origin isolation & auto-archive 6-hour cooldown
# ---------------------------------------------------------------------------


def test_origin_isolation_and_summary(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)

    _create_run(home, "run-agy", origin="antigravity", age_days=15)
    _create_run(home, "run-cur", origin="cursor", age_days=15)

    res_agy = archive_items(None, home_override=home, origin="antigravity", now=NOW)
    assert [e["id"] for e in res_agy["archived"]] == ["run-agy"]
    assert (get_runs_dir(home, origin="cursor") / "run-cur").is_dir()

    assert [e["id"] for e in list_archived(home_override=home, origin="antigravity")] == ["run-agy"]
    assert list_archived(home_override=home, origin="cursor") == []

    summary_cur = get_archive_summary(home_override=home, origin="cursor", now=NOW)
    assert summary_cur["active_runs_count"] == 1
    assert summary_cur["eligible_count"] == 1
    assert summary_cur["archived_count"] == 0


def test_auto_archive_cooldown_and_scope(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_monitor_config(
        {"retention": {"auto_archive": False, "keep_recent_per_workspace": 0, "purge_after_archive_days": 1}},
        home_override=home,
    )

    _create_run(home, "run-auto-1", origin="antigravity", age_days=15)
    _create_plan(home, "plan-auto-1", origin="antigravity", age_days=15)

    # Disabled by default
    disabled = maybe_run_auto_archive(home_override=home, origin="antigravity", now=NOW)
    assert disabled["ran"] is False
    assert disabled["reason"] == "disabled"

    # Enable auto_archive
    save_monitor_config({"retention": {"auto_archive": True}}, home_override=home)
    first = maybe_run_auto_archive(home_override=home, origin="antigravity", cooldown_seconds=21600, now=NOW)
    assert first["ran"] is True
    assert {e["id"] for e in first["archived"]} == {"run-auto-1", "plan-auto-1"}
    assert get_archive_meta_path(home).is_file()

    # Within 6h cooldown -> skipped
    _create_run(home, "run-auto-2", origin="antigravity", age_days=15)
    within = maybe_run_auto_archive(
        home_override=home, origin="antigravity", cooldown_seconds=21600, now=NOW + 3600
    )
    assert within["ran"] is False
    assert within["reason"] == "cooldown"
    assert (get_runs_dir(home, origin="antigravity") / "run-auto-2").is_dir()

    # After 6h cooldown -> runs again, archives run-auto-2, and NEVER purges previously archived items
    after = maybe_run_auto_archive(
        home_override=home, origin="antigravity", cooldown_seconds=21600, now=NOW + 2 * DAY
    )
    assert after["ran"] is True
    assert [e["id"] for e in after["archived"]] == ["run-auto-2"]
    assert len(list_archived(home_override=home, origin="antigravity")) == 3
