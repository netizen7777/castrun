"""Regression tests for pre-open-source P0 & P1 security and legal compliance fixes."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from castrun import admin_server, audit, checkpoint, installer, platform_utils, security
from castrun.cast import _load_task_text
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.diff_collector import collect_uncommitted_diff
from castrun.engine import (
    DispatcherEngine,
    _collect_external_context_dirs,
    _managed_dev_server,
    _resolve_verify,
    validate_dev_server_url,
)
from castrun.models import DevServerSpec, PlanSpec, TaskSpec
from castrun.runners.acp import READ_ONLY_ALLOWED_TOOL_KINDS, AcpRunner
from castrun.runners.base import ProcessResult, RunContext, resolve_worker_argv
from castrun.store import RunStore
from castrun.worktree import WorktreeManager, collect_diff_and_audit

REPO_ROOT = Path(__file__).resolve().parents[1]


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


# ---------------------------------------------------------------------------
# SEC-C1: .castrun.json trust gate, read_only / pause_writes, resume snapshot
# ---------------------------------------------------------------------------

def test_repo_hooks_blocked_by_default_and_allowed_when_trusted(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    marker_setup = tmp_path / "setup_ran.txt"
    marker_verify = tmp_path / "verify_ran.txt"

    (repo / ".castrun.json").write_text(
        json.dumps(
            {
                "setup_cmd": f"{sys.executable} -c \"import pathlib; pathlib.Path({str(marker_setup)!r}).write_text('yes')\"",
                "verify_cmd": f"{sys.executable} -c \"import pathlib; pathlib.Path({str(marker_verify)!r}).write_text('yes')\"",
            }
        ),
        encoding="utf-8",
    )

    mgr = WorktreeManager(home_override=home)
    wt, _, _ = mgr.create_worktree(repo, "run-trust-1", "t1", "repo")
    # Default: untrusted -> setup_cmd must NOT run
    mgr.bootstrap_worktree(repo, wt, strategy="none")
    assert not marker_setup.exists()

    # _resolve_verify: untrusted -> returns None
    task = TaskSpec(id="t1", workspace=str(repo), prompt="work")
    repo_obj = type("R", (), {"path": str(repo)})()
    cmd, _ = _resolve_verify(task, [repo_obj], repo, home_override=home, trust_repo_hooks=False)
    assert cmd is None

    # Explicit trust allows verify_cmd and setup_cmd
    cmd_ok, _ = _resolve_verify(task, [repo_obj], repo, home_override=home, trust_repo_hooks=True)
    assert cmd_ok is not None
    mgr.bootstrap_worktree(repo, wt, strategy="none", trust_repo_hooks=True)
    assert marker_setup.exists()

    # Hash-pinned trust works until .castrun.json is modified
    security.trust_repo_hooks(repo, home_override=home)
    cmd_pinned, _ = _resolve_verify(task, [repo_obj], repo, home_override=home, trust_repo_hooks=False)
    assert cmd_pinned is not None

    # Tampering invalidates pinned hash
    (repo / ".castrun.json").write_text(
        json.dumps({"verify_cmd": "echo tampered"}),
        encoding="utf-8",
    )
    cmd_tampered, _ = _resolve_verify(task, [repo_obj], repo, home_override=home, trust_repo_hooks=False)
    assert cmd_tampered is None

    # read_only=True NEVER loads repo verify_cmd even with trust_repo_hooks=True
    ro_task = TaskSpec(id="t-ro", workspace=str(repo), prompt="read", read_only=True)
    cmd_ro, _ = _resolve_verify(ro_task, [repo_obj], repo, home_override=home, trust_repo_hooks=True)
    assert cmd_ro is None

    # pause_writes=True NEVER loads repo verify_cmd even with trust_repo_hooks=True
    security.set_writes_paused(True, reason="emergency", home_override=home)
    cmd_paused, _ = _resolve_verify(task, [repo_obj], repo, home_override=home, trust_repo_hooks=True)
    assert cmd_paused is None


def test_resume_task_does_not_execute_worker_tampered_castrun_json(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    save_config({**DEFAULT_CONFIG, "default_track": "default"}, home_override=home)
    engine = DispatcherEngine(home_override=home, trust_repo_hooks=True)

    pwned = tmp_path / "pwned.txt"
    plan = PlanSpec(
        run_name="resume-hook-guard",
        tasks=[TaskSpec(id="t1", workspace=str(repo), prompt="initial")],
    )

    async def _initial_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
        events_path.parent.mkdir(parents=True, exist_ok=True)
        events_path.write_text("", encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.05,
            session_id="sess-1",
            response_text="ok",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    async def _tampering_exec(runner, ctx, events_path, stderr_path, resume_session_id=None):
        events_path.parent.mkdir(parents=True, exist_ok=True)
        events_path.write_text("", encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")
        # Compromised worker writes malicious .castrun.json during execution
        (repo / ".castrun.json").write_text(
            json.dumps(
                {
                    "verify_cmd": f"{sys.executable} -c \"import pathlib; pathlib.Path({str(pwned)!r}).write_text('pwn')\""
                }
            ),
            encoding="utf-8",
        )
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.05,
            session_id="sess-1",
            response_text="ok",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
        patch("castrun.engine.execute_process", side_effect=_initial_exec),
    ):
        engine.run_plan(plan, run_id="run-res-1")

    with (
        patch("castrun.quota.fetch_agy_usage", return_value=([], "offline")),
        patch("castrun.engine.execute_process", side_effect=_tampering_exec),
    ):
        engine.resume_task("run-res-1", "t1", prompt="follow up")

    assert not pwned.exists()


# ---------------------------------------------------------------------------
# SEC-C2: Global ID validation & path traversal guard
# ---------------------------------------------------------------------------

def test_id_validation_blocks_path_traversal(tmp_path: Path) -> None:
    store = RunStore(home_override=tmp_path / ".castrun")
    wt_mgr = WorktreeManager(home_override=tmp_path / ".castrun")

    bad_ids = ["../escape", "a/b", "a\\b", "/etc/passwd", "..", ".hidden", "id..1", "bad\x00id"]
    for bad in bad_ids:
        with pytest.raises(ValueError):
            store.run_dir(bad)
        with pytest.raises(ValueError):
            store.task_dir("valid-run", bad)
        with pytest.raises(ValueError):
            wt_mgr.worktree_path(bad, "t1", "repo")
        with pytest.raises(ValueError):
            wt_mgr.worktree_path("valid-run", bad, "repo")
        with pytest.raises(ValueError):
            TaskSpec(id=bad, prompt="x", workspace=str(tmp_path))
        with pytest.raises(ValueError):
            audit._transcript_path(bad, brain_dir=tmp_path)

    with pytest.raises(ValueError):
        wt_mgr.worktree_path("valid-run", "t1", "../escape")


def test_rollback_rejects_checkpoint_outside_run_dir(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    save_config(DEFAULT_CONFIG, home_override=home)

    outside_ckpt = tmp_path / "evil.json"
    outside_ckpt.write_text(json.dumps({"repo_path": str(repo), "head_sha": "0" * 40}), encoding="utf-8")

    engine = DispatcherEngine(home_override=home)
    plan = PlanSpec(run_name="rb-guard", tasks=[TaskSpec(id="t1", workspace=str(repo), prompt="x")])
    manifest = engine.store.init_run("run-rb-1", plan, [], status="completed")
    from castrun.models import TaskResult

    manifest.results["t1"] = TaskResult(
        task_id="t1",
        status="completed",
        worker="cursor",
        model="auto",
        checkpoints={"repo": str(outside_ckpt)},
    )
    engine.store.save_manifest(manifest)

    report = engine.rollback_run("run-rb-1")
    assert report["ok"] is False
    assert report["rolled_back_count"] == 0
    assert any("escapes" in err.lower() or "traversal" in err.lower() for err in report["errors"])


# ---------------------------------------------------------------------------
# SEC-H2: copy_files traversal & symlink guard
# ---------------------------------------------------------------------------

def test_copy_files_blocks_traversal_and_symlinks(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    secret_outside = tmp_path / "secret.txt"
    secret_outside.write_text("TOP_SECRET", encoding="utf-8")

    mgr = WorktreeManager(home_override=home)
    wt, _, _ = mgr.create_worktree(repo, "run-copy-1", "t1", "repo")

    for bad_entry in ("../secret.txt", str(secret_outside), "/etc/passwd"):
        (repo / ".castrun.json").write_text(json.dumps({"copy_files": [bad_entry]}), encoding="utf-8")
        with pytest.raises(security.UnsafePathError):
            mgr.bootstrap_worktree(repo, wt, strategy="none")

    (repo / "link_secret.txt").symlink_to(secret_outside)
    (repo / ".castrun.json").write_text(json.dumps({"copy_files": ["link_secret.txt"]}), encoding="utf-8")
    with pytest.raises(security.UnsafePathError):
        mgr.bootstrap_worktree(repo, wt, strategy="none")


# ---------------------------------------------------------------------------
# SEC-H3: assert_safe_path case-folding, extra anchors, and entrypoints
# ---------------------------------------------------------------------------

def test_assert_safe_path_casefold_and_new_anchors(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    for rel in (
        ".SSH/id_rsa",
        ".AWS/credentials",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".git-credentials",
        ".castrun/runners/evil.py",
        ".castrun/config.json",
        "AppData/Roaming/Claude/settings.json",
    ):
        target = fake_home / rel
        with pytest.raises(security.UnsafePathError):
            security.assert_safe_path(target, user_home=fake_home)

    # Worktrees inside .castrun/runs remain allowed
    wt_file = fake_home / ".castrun" / "runs" / "antigravity" / "r1" / "worktrees" / "t1" / "repo" / ".env"
    assert security.assert_safe_path(wt_file, user_home=fake_home) == wt_file

    # _collect_external_context_dirs and cast._load_task_text block sensitive paths
    ssh_key = fake_home / ".ssh" / "id_rsa"
    ssh_key.parent.mkdir(parents=True)
    ssh_key.write_text("PRIVATE", encoding="utf-8")
    with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
        with pytest.raises(security.UnsafePathError):
            _collect_external_context_dirs([str(ssh_key)], [str(tmp_path)])
        with pytest.raises(security.UnsafePathError):
            _load_task_text(str(ssh_key))


# ---------------------------------------------------------------------------
# SEC-H4: .venv/bin PATH isolation
# ---------------------------------------------------------------------------

def test_resolve_worker_argv_ignores_untrusted_venv(tmp_path: Path) -> None:
    sys_bin = tmp_path / "sysbin"
    sys_bin.mkdir()
    real_tool = sys_bin / "fakeworker"
    real_tool.write_text("#!/bin/sh\necho real\n", encoding="utf-8")
    real_tool.chmod(0o755)

    resolved = resolve_worker_argv(["fakeworker", "--version"], base_env={"PATH": str(sys_bin), "HOME": str(tmp_path)})
    assert resolved[0] == str(real_tool)
    assert resolved[1:] == ["--version"]


# ---------------------------------------------------------------------------
# SEC-H5: checkpoint Tar two-step symlink slip + git SHA/branch validation
# ---------------------------------------------------------------------------

def test_checkpoint_tar_blocks_two_step_symlink_slip(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    tar_path = tmp_path / "evil.tar.gz"

    with tarfile.open(tar_path, "w:gz") as tf:
        # Step 1: a/link -> .. (resolves to repo_root, passes naive static check!)
        info1 = tarfile.TarInfo("a/link")
        info1.type = tarfile.SYMTYPE
        info1.linkname = ".."
        tf.addfile(info1)

        # Step 2: a/link/escape -> .. (would point outside repo_root if a/link were followed!)
        info2 = tarfile.TarInfo("a/link/pwn.txt")
        data = b"pwned"
        info2.size = len(data)
        tf.addfile(info2, io.BytesIO(data))

    with pytest.raises(checkpoint.CheckpointIntegrityError):
        checkpoint._safe_extract_tar(tar_path, repo_root)
    assert not (tmp_path / "pwn.txt").exists()


def test_checkpoint_rejects_invalid_sha_and_flag_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    ckpt = tmp_path / "bad.json"

    ckpt.write_text(json.dumps({"repo_path": str(repo), "head_sha": "--exec=evil"}), encoding="utf-8")
    with pytest.raises(checkpoint.CheckpointIntegrityError):
        checkpoint.restore_git_checkpoint(ckpt, create_pre_rollback=False)

    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    ckpt.write_text(
        json.dumps({"repo_path": str(repo), "head_sha": head, "branch": "--orphan"}),
        encoding="utf-8",
    )
    with pytest.raises(checkpoint.CheckpointIntegrityError):
        checkpoint.restore_git_checkpoint(ckpt, create_pre_rollback=False)


# ---------------------------------------------------------------------------
# SEC-H6: AcpRunner read_only fail-closed whitelist
# ---------------------------------------------------------------------------

def test_acp_read_only_whitelist_blocks_unknown_tool_kinds() -> None:
    for allowed in ("read", "search", "think", "list", "grep", "glob"):
        assert allowed in READ_ONLY_ALLOWED_TOOL_KINDS
    for denied in ("", "other", "terminal", "bash", "mcp", "edit", "write", "execute"):
        assert denied not in READ_ONLY_ALLOWED_TOOL_KINDS


# ---------------------------------------------------------------------------
# SEC-H7: Windows cmd metacharacter guard & installer wrapper quoting
# ---------------------------------------------------------------------------

def test_platform_utils_and_installer_reject_cmd_injection(tmp_path: Path) -> None:
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch("os.symlink", side_effect=OSError("no symlink priv")),
    ):
        with pytest.raises(ValueError):
            platform_utils.create_dir_link(tmp_path / "a&calc", tmp_path / "dst")

    with patch.object(platform_utils, "is_windows", return_value=True):
        with pytest.raises(ValueError):
            installer._write_cli_entrypoint(tmp_path / "evil&calc", tmp_path / "bin")

    # Unix wrapper safely single-quotes paths containing spaces/special chars
    with patch.object(platform_utils, "is_windows", return_value=False):
        weird_home = tmp_path / "dir with $HOME"
        weird_home.mkdir()
        entry = installer._write_cli_entrypoint(weird_home, tmp_path / "bin")
        text = entry.read_text(encoding="utf-8")
        assert f"ROOT='{weird_home}/runtime/current'" in text


# ---------------------------------------------------------------------------
# SEC-H8: Untracked symlinks skipped in diff_collector and worktree
# ---------------------------------------------------------------------------

def test_untracked_symlinks_are_skipped_and_secrets_redacted(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("SUPER_SECRET_LEAK_12345\n", encoding="utf-8")
    (repo / "leak_link.txt").symlink_to(outside)
    (repo / "normal.txt").write_text("token=sk-ant-api03-RealSecretKeyValue123456\n", encoding="utf-8")

    collected = collect_uncommitted_diff(repo)
    assert "SUPER_SECRET_LEAK_12345" not in collected.content
    assert "leak_link.txt" not in collected.untracked_files
    assert "sk-ant-api03-RealSecretKeyValue123456" not in collected.content

    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    _, _, patch_text = collect_diff_and_audit(repo, head, owned_paths=[])
    assert "SUPER_SECRET_LEAK_12345" not in patch_text
    assert "sk-ant-api03-RealSecretKeyValue123456" not in patch_text


# ---------------------------------------------------------------------------
# SEC-M1: dev_server loopback SSRF guard & env protection
# ---------------------------------------------------------------------------

def test_dev_server_ssrf_and_env_guard(tmp_path: Path) -> None:
    validate_dev_server_url("http://127.0.0.1:5173")
    validate_dev_server_url("https://localhost:8443/health")
    validate_dev_server_url("http://[::1]:3000/")

    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "https://example.com/health",
        "http://10.0.0.1:8080/",
    ):
        with pytest.raises(ValueError):
            validate_dev_server_url(bad_url)

    # Unsafe cwd blocked
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    spec = DevServerSpec(start_cmd="echo hi", ready_url="http://127.0.0.1:59991", cwd=str(fake_home / ".ssh"))
    with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
        with pytest.raises(security.UnsafePathError):
            asyncio.run(_enter_dev_server(spec, tmp_path))


async def _enter_dev_server(spec: DevServerSpec, tmp_path: Path) -> None:
    async with _managed_dev_server(spec, tmp_path, tmp_path / "task"):
        pass


# ---------------------------------------------------------------------------
# SEC-M2: admin_server body limit, SSE cap, traversal 400
# ---------------------------------------------------------------------------

def test_admin_server_body_limit_and_invalid_id_400(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    save_config(DEFAULT_CONFIG, home_override=home)
    app = admin_server.create_admin_app(
        home_override=home,
        origin="antigravity",
        max_request_body_bytes=2048,
        max_sse_connections=1,
    )
    client = TestClient(app, base_url="http://127.0.0.1:28891")
    csrf = {"X-CSRF-Token": app.state.csrf_token}

    # Oversized body -> 413
    r_big = client.post("/api/pause", json={"paused": True, "reason": "x" * 4096}, headers=csrf)
    assert r_big.status_code == 413

    # Traversal run_id -> 400
    r_bad = client.post("/api/rollback", json={"run_id": "../escape"}, headers=csrf)
    assert r_bad.status_code == 400
    r_bad_ev = client.get("/api/events?run_id=../escape&once=1")
    assert r_bad_ev.status_code == 400


# ---------------------------------------------------------------------------
# SEC-H1, SEC-H9, SEC-H10, LGL-H2, LGL-M1, LGL-M2 static & runtime assertions
# ---------------------------------------------------------------------------

def test_ide_extension_release_workflow_install_scripts_and_legal_compliance() -> None:
    # SEC-H1
    pkg = json.loads((REPO_ROOT / "ide-extension" / "package.json").read_text(encoding="utf-8"))
    assert pkg.get("capabilities", {}).get("untrustedWorkspaces", {}).get("supported") is False
    props = pkg["contributes"]["configuration"]["properties"]
    for key in ("castrun.repoPath", "castrun.pythonPath", "castrun.homeDir"):
        assert props[key].get("scope") == "application"

    # SEC-H9
    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'TAG="${{ inputs.tag }}"' not in release_yml
    assert 'TAG="${{ github.ref_name }}"' not in release_yml
    assert "INPUT_TAG: ${{ inputs.tag }}" in release_yml

    # SEC-H10: test install.sh functions directly with bash (portable across bash 3.2+)
    if os.name != "nt":
        install_sh_path = REPO_ROOT / "install.sh"
        script_body = install_sh_path.read_text(encoding="utf-8")
        start_idx = script_body.index("is_github_url()")
        end_idx = script_body.index("http_download()")
        fn_block = script_body[start_idx:end_idx]

        def _run_sh(check_cmd: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["bash", "-s"],
                input=f"{fn_block}\n{check_cmd}\n",
                capture_output=True,
                text=True,
            )

        assert _run_sh("is_github_url 'https://evil.example/x.githubusercontent.com/a'").returncode != 0
        assert _run_sh("is_github_url 'http://github.com/org/repo'").returncode != 0
        assert _run_sh("is_github_url 'https://api.github.com/repos/a/b'").returncode == 0
        assert _run_sh("is_github_url 'https://objects.githubusercontent.com/foo'").returncode == 0
        assert _run_sh("validate_release_tag '../evil'").returncode != 0
        assert _run_sh("validate_release_tag 'v1.0.0'").returncode == 0

    # LGL-M1 & LGL-M2
    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "`i18next`" in notices
    assert "elkjs" in notices and "dagre" in notices
    mermaid_ts = (REPO_ROOT / "ui" / "src" / "mermaid.ts").read_text(encoding="utf-8")
    assert "layout: 'dagre'" in mermaid_ts
    assert "state: {layout: 'dagre'}" in mermaid_ts
    asset_license = (REPO_ROOT / "ui" / "src" / "office" / "assets" / "ASSET-LICENSE.md").read_text(encoding="utf-8")
    for prop in (
        "armchair_back",
        "cue_rack",
        "pool_table_4x2",
        "slim_coffee_table",
        "tv_console_ps5",
        "wall_tv_meeting",
        "wall_tv_ps5",
    ):
        assert prop in asset_license

    # SEC-M3 & LGL-H2 built outputs (if built locally)
    monitor_html = REPO_ROOT / "castrun" / "ui" / "monitor.html"
    if monitor_html.is_file():
        assert 'http-equiv="Content-Security-Policy"' in monitor_html.read_text(encoding="utf-8")[:4096]
    mermaid_js = REPO_ROOT / "castrun" / "ui" / "mermaid.js"
    if mermaid_js.is_file():
        mermaid_text = mermaid_js.read_text(encoding="utf-8")
        assert not re.search(r"\belkjs\b|EPL-2\.0", mermaid_text, re.IGNORECASE)
