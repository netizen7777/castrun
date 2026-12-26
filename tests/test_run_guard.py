"""Unit tests for cross-process workspace write guard (castrun.run_guard)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from castrun import platform_utils
from castrun.config import DEFAULT_CONFIG
from castrun.models import PlanSpec, RouteDecision, TaskSpec
from castrun.run_guard import (
    WorkspaceConflictError,
    WorkspaceRunLock,
    canonical_repo_path,
    collect_direct_write_repos,
    find_active_workspace_conflicts,
    get_workspace_locks_dir,
    lock_file_path,
)
from castrun.store import RunStore


def _make_route(
    task_id: str,
    repo_dir: Path,
    *,
    isolation: str = "direct",
    write_repos: list[str] | None = None,
    read_repos: list[str] | None = None,
    workspace_path: Path | None = None,
    role: str | None = None,
) -> RouteDecision:
    return RouteDecision(
        task_id=task_id,
        track="default",
        worker="cursor",
        model="auto",
        agy_pool=None,
        isolation=isolation,
        reason="test",
        workspace_path=str(workspace_path or repo_dir),
        primary_repo=str(repo_dir),
        write_repos=list(write_repos) if write_repos is not None else [repo_dir.name],
        read_repos=list(read_repos or []),
        role=role,
    )


def test_atomic_lock_acquire_and_release_verifies_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "sample-app"
    repo.mkdir()
    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid == 1001)

    expected_lock = lock_file_path(repo, home_override=home)
    assert expected_lock.parent == get_workspace_locks_dir(home)

    with WorkspaceRunLock(
        [repo],
        run_id="run-alpha",
        run_name="alpha-run",
        origin="cursor",
        home_override=home,
        pid=1001,
    ) as guard:
        assert expected_lock.is_file()
        assert guard.lock_paths == [expected_lock]
        payload = json.loads(expected_lock.read_text(encoding="utf-8"))
        assert payload["repo_path"] == canonical_repo_path(repo)
        assert payload["run_id"] == "run-alpha"
        assert payload["run_name"] == "alpha-run"
        assert payload["origin"] == "cursor"
        assert payload["pid"] == 1001
        assert isinstance(payload["started_at"], float)
        assert isinstance(payload["started_at_iso"], str)

    assert not expected_lock.exists()


def test_release_does_not_delete_lock_owned_by_another_run_or_pid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "sample-app"
    repo.mkdir()
    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid in {1001, 2002})

    lp = lock_file_path(repo, home_override=home)
    guard = WorkspaceRunLock([repo], run_id="run-1", home_override=home, pid=1001).acquire()
    assert lp.is_file()

    # Simulate handoff / takeover by another PID for the same run_id.
    with WorkspaceRunLock([repo], run_id="run-1", home_override=home, pid=2002):
        data = json.loads(lp.read_text(encoding="utf-8"))
        assert data["pid"] == 2002

        # Original holder releasing must NOT delete the updated pid=2002 lock.
        guard.release()
        assert lp.is_file()
        still = json.loads(lp.read_text(encoding="utf-8"))
        assert still["pid"] == 2002

    # Once pid=2002 exits its context manager, the lock is properly removed.
    assert not lp.exists()


def test_live_pid_conflict_blocks_lock_and_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "sample-app"
    repo.mkdir()
    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid in {3100, 3200})

    with WorkspaceRunLock(
        [repo],
        run_id="run-holder",
        run_name="holder-plan",
        origin="antigravity",
        home_override=home,
        pid=3100,
    ):
        conflicts = find_active_workspace_conflicts([repo], home_override=home)
        assert len(conflicts) == 1
        assert conflicts[0].run_id == "run-holder"
        assert conflicts[0].run_name == "holder-plan"
        assert conflicts[0].origin == "antigravity"
        assert conflicts[0].pid == 3100
        assert conflicts[0].source == "lock"
        assert conflicts[0].repo_path == canonical_repo_path(repo)

        # exclude_run_id filters out self
        assert find_active_workspace_conflicts(
            [repo], home_override=home, exclude_run_id="run-holder"
        ) == []

        # Second distinct run is rejected with WorkspaceConflictError
        with pytest.raises(WorkspaceConflictError) as exc_info:
            with WorkspaceRunLock(
                [repo],
                run_id="run-challenger",
                home_override=home,
                pid=3200,
            ):
                pass
        assert len(exc_info.value.conflicts) == 1
        assert exc_info.value.conflicts[0].run_id == "run-holder"
        assert exc_info.value.conflicts[0].pid == 3100

        # Original lock must remain intact
        lp = lock_file_path(repo, home_override=home)
        assert json.loads(lp.read_text(encoding="utf-8"))["run_id"] == "run-holder"


def test_dead_pid_and_corrupted_zombie_locks_are_reclaimed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "sample-app"
    repo.mkdir()
    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid == 4200)

    lp = lock_file_path(repo, home_override=home)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(
        json.dumps(
            {
                "repo_path": canonical_repo_path(repo),
                "run_id": "run-zombie",
                "run_name": "crashed",
                "origin": "cursor",
                "pid": 99999,
            }
        ),
        encoding="utf-8",
    )

    # Dead PID is ignored by conflict scanner
    assert find_active_workspace_conflicts([repo], home_override=home) == []

    # Acquiring reclaims the dead lock cleanly
    with WorkspaceRunLock([repo], run_id="run-fresh", home_override=home, pid=4200):
        data = json.loads(lp.read_text(encoding="utf-8"))
        assert data["run_id"] == "run-fresh"
        assert data["pid"] == 4200
    assert not lp.exists()

    # Corrupted lock file is also reclaimed
    lp.write_text("{not-valid-json", encoding="utf-8")
    with WorkspaceRunLock([repo], run_id="run-after-corrupt", home_override=home, pid=4200):
        data = json.loads(lp.read_text(encoding="utf-8"))
        assert data["run_id"] == "run-after-corrupt"
    assert not lp.exists()


def test_symlink_path_matches_canonical_repo_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    real_repo = tmp_path / "real-repo"
    real_repo.mkdir()
    link_repo = tmp_path / "link-repo"
    try:
        os.symlink(real_repo, link_repo, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")

    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid in {5100, 5200})
    assert canonical_repo_path(link_repo) == canonical_repo_path(real_repo)

    with WorkspaceRunLock([real_repo], run_id="run-real", home_override=home, pid=5100):
        conflicts = find_active_workspace_conflicts([link_repo], home_override=home)
        assert len(conflicts) == 1
        assert conflicts[0].run_id == "run-real"
        with pytest.raises(WorkspaceConflictError):
            with WorkspaceRunLock([link_repo], run_id="run-link", home_override=home, pid=5200):
                pass


def test_collect_direct_write_repos_skips_read_only_and_worktree(tmp_path: Path) -> None:
    repo_direct = tmp_path / "repo-direct"
    repo_worktree = tmp_path / "repo-worktree"
    repo_ro = tmp_path / "repo-ro"
    repo_role_ro = tmp_path / "repo-role-ro"
    repo_ws_a = tmp_path / "ws-a"
    repo_ws_b = tmp_path / "ws-b"
    for d in (repo_direct, repo_worktree, repo_ro, repo_role_ro, repo_ws_a, repo_ws_b):
        d.mkdir()

    ws_file = tmp_path / "multi.code-workspace"
    ws_file.write_text(
        json.dumps(
            {
                "folders": [
                    {"name": "ws-a", "path": str(repo_ws_a)},
                    {"name": "ws-b", "path": str(repo_ws_b)},
                ]
            }
        ),
        encoding="utf-8",
    )

    plan = PlanSpec(
        run_name="mixed-plan",
        tasks=[
            TaskSpec(id="t-direct", prompt="edit", workspace=str(repo_direct)),
            TaskSpec(
                id="t-wt",
                prompt="edit in wt",
                workspace=str(repo_worktree),
                isolation="worktree",
            ),
            TaskSpec(
                id="t-ro",
                prompt="inspect",
                workspace=str(repo_ro),
                read_only=True,
            ),
            TaskSpec(
                id="t-scout",
                prompt="scout",
                workspace=str(repo_role_ro),
                role="scout",
            ),
            TaskSpec(
                id="t-multi",
                prompt="edit ws-a only",
                workspace=str(ws_file),
                write_repos=["ws-a"],
                read_repos=["ws-b"],
            ),
        ],
    )
    routes = [
        _make_route("t-direct", repo_direct, isolation="direct"),
        _make_route("t-wt", repo_worktree, isolation="worktree"),
        _make_route("t-ro", repo_ro, isolation="direct"),
        _make_route("t-scout", repo_role_ro, isolation="direct", role="scout"),
        _make_route(
            "t-multi",
            repo_ws_a,
            isolation="direct",
            workspace_path=ws_file,
            write_repos=["ws-a"],
            read_repos=["ws-b"],
        ),
    ]

    direct_repos = collect_direct_write_repos(plan, routes, DEFAULT_CONFIG)
    assert direct_repos == sorted(
        [canonical_repo_path(repo_direct), canonical_repo_path(repo_ws_a)],
        key=os.path.normcase,
    )

    # Task subset filtering (used by resume-run)
    subset = collect_direct_write_repos(plan, routes, DEFAULT_CONFIG, task_ids={"t-wt", "t-ro"})
    assert subset == []


def test_multi_repo_lock_rolls_back_acquired_locks_on_partial_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    repo_a = tmp_path / "alpha-repo"
    repo_b = tmp_path / "beta-repo"
    repo_c = tmp_path / "gamma-repo"
    for d in (repo_a, repo_b, repo_c):
        d.mkdir()

    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid in {6100, 6200})

    # Hold beta-repo with another live run; pass unsorted [gamma, alpha, beta] to second run.
    with WorkspaceRunLock([repo_b], run_id="run-blocker", home_override=home, pid=6100):
        with pytest.raises(WorkspaceConflictError) as exc_info:
            with WorkspaceRunLock(
                [repo_c, repo_a, repo_b],
                run_id="run-multi",
                home_override=home,
                pid=6200,
            ):
                pass
        assert exc_info.value.conflicts[0].repo_path == canonical_repo_path(repo_b)

        # alpha-repo was acquired first in sorted order and must be rolled back; gamma never acquired.
        assert not lock_file_path(repo_a, home_override=home).exists()
        assert not lock_file_path(repo_c, home_override=home).exists()
        # blocker's beta-repo lock remains untouched.
        assert lock_file_path(repo_b, home_override=home).is_file()


def test_cross_origin_manifest_fallback_and_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    repo_target = tmp_path / "shared-repo"
    repo_other = tmp_path / "other-repo"
    repo_target.mkdir()
    repo_other.mkdir()

    live_pids = {7100, 7200, 7300, 7400, 7500}
    monkeypatch.setattr(platform_utils, "pid_alive", lambda pid: pid in live_pids)

    # 1. Active direct-write run in origin "cursor" WITHOUT a workspace-lock file -> must be detected via manifest.
    cursor_store = RunStore(home_override=home, origin="cursor")
    plan_cursor = PlanSpec(
        run_name="cursor-active",
        tasks=[TaskSpec(id="t1", prompt="write", workspace=str(repo_target))],
    )
    cursor_store.init_run(
        "run-cursor-live",
        plan_cursor,
        [_make_route("t1", repo_target, isolation="direct")],
        status="running",
        origin="cursor",
    )
    cursor_store.save_runner_pid("run-cursor-live", 7100)

    # 2. Active worktree run in origin "claude" -> must NOT conflict.
    claude_store = RunStore(home_override=home, origin="claude")
    plan_wt = PlanSpec(
        run_name="claude-wt",
        tasks=[TaskSpec(id="t1", prompt="wt", workspace=str(repo_target), isolation="worktree")],
    )
    claude_store.init_run(
        "run-claude-wt",
        plan_wt,
        [_make_route("t1", repo_target, isolation="worktree")],
        status="running",
        origin="claude",
    )
    claude_store.save_runner_pid("run-claude-wt", 7200)

    # 3. Active read_only run in origin "codex" -> must NOT conflict.
    codex_store = RunStore(home_override=home, origin="codex")
    plan_ro = PlanSpec(
        run_name="codex-ro",
        tasks=[TaskSpec(id="t1", prompt="ro", workspace=str(repo_target), read_only=True)],
    )
    codex_store.init_run(
        "run-codex-ro",
        plan_ro,
        [_make_route("t1", repo_target, isolation="direct")],
        status="queued",
        origin="codex",
    )
    codex_store.save_runner_pid("run-codex-ro", 7300)

    # 4. Completed run (even with live pid) and dead-pid running run -> must NOT conflict.
    agy_store = RunStore(home_override=home, origin="antigravity")
    agy_store.init_run(
        "run-agy-done",
        plan_cursor,
        [_make_route("t1", repo_target, isolation="direct")],
        status="completed",
        origin="antigravity",
    )
    agy_store.save_runner_pid("run-agy-done", 7400)

    agy_store.init_run(
        "run-agy-dead",
        plan_cursor,
        [_make_route("t1", repo_target, isolation="direct")],
        status="running",
        origin="antigravity",
    )
    agy_store.save_runner_pid("run-agy-dead", 99998)

    # 5. Active run with BOTH lock file and manifest -> must deduplicate to a single "lock" entry.
    agy_store.init_run(
        "run-agy-both",
        plan_cursor,
        [_make_route("t1", repo_target, isolation="direct")],
        status="running",
        origin="antigravity",
    )
    agy_store.save_runner_pid("run-agy-both", 7500)
    lp = lock_file_path(repo_target, home_override=home)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(
        json.dumps(
            {
                "repo_path": canonical_repo_path(repo_target),
                "run_id": "run-agy-both",
                "run_name": "cursor-active",
                "origin": "antigravity",
                "pid": 7500,
            }
        ),
        encoding="utf-8",
    )

    conflicts = find_active_workspace_conflicts([repo_target, repo_other], home_override=home)
    by_run_id = {c.run_id: c for c in conflicts}
    assert set(by_run_id) == {"run-agy-both", "run-cursor-live"}
    assert by_run_id["run-agy-both"].source == "lock"
    assert by_run_id["run-agy-both"].origin == "antigravity"
    assert by_run_id["run-cursor-live"].source == "manifest"
    assert by_run_id["run-cursor-live"].origin == "cursor"
    assert by_run_id["run-cursor-live"].pid == 7100

    # Even if lock file is removed, WorkspaceRunLock still refuses to enter because
    # run-cursor-live is active in manifest, and cleans up its temporary lock file.
    lp.unlink()
    with pytest.raises(WorkspaceConflictError) as exc_info:
        with WorkspaceRunLock(
            [repo_target],
            run_id="run-new-attempt",
            home_override=home,
            pid=7400,
        ):
            pass
    assert any(c.run_id == "run-cursor-live" and c.source == "manifest" for c in exc_info.value.conflicts)
    assert not lp.exists()
