"""Comprehensive tests for `castrun cast interrogate` disposable sandbox red-team mode."""

from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from castrun import platform_utils
from castrun.cast import (
    CastError,
    _mirror_working_tree_to_sandbox,
    format_cast_sandbox_summary,
    format_cast_show,
    run_cast,
    run_cast_panel,
)
from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.i18n import use_lang
from castrun.runners.base import ProcessResult, RunContext
from castrun.security import trust_repo_hooks
from castrun.store import RunStore
from castrun.worktree import WorktreeManager


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "old_name.py").write_text("OLD = 1\n", encoding="utf-8")
    (repo / "to_delete.py").write_text("DELETE_ME = True\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")


def _list_git_branches(repo: Path) -> list[str]:
    res = _git(repo, "branch", "--format=%(refname:short)")
    return sorted(line.strip() for line in res.stdout.splitlines() if line.strip())


def _list_git_worktrees(repo: Path) -> list[str]:
    res = _git(repo, "worktree", "list", "--porcelain")
    return [
        line.split(" ", 1)[1].strip()
        for line in res.stdout.splitlines()
        if line.startswith("worktree ")
    ]


def _fake_discover_rows(installed_ids: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for wid in ("antigravity", "cursor", "claude", "codex"):
        rows.append(
            {
                "id": wid,
                "name": wid.title(),
                "transport": "cli",
                "installed": wid in installed_ids,
                "binary_path": f"/usr/local/bin/{wid}" if wid in installed_ids else None,
                "tracks": ["default", "hard"],
                "cooldown_remaining_seconds": 0,
                "cooldown_reason": None,
                "login": f"{wid} login",
            }
        )
    return rows


def _setup_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    save_config(cfg, home_override=home)
    return home


def _clean_cli_env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        "CASTRUN_HOME": str(home),
        "CASTRUN_SUBAGENT": "0",
        "CASTRUN_WORKER": "0",
        "CASTRUN_ORIGIN": "antigravity",
    }
    env.update(extra)
    return env


def test_dirty_worktree_mirror_patch_isolation_redaction_and_cleanup(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "sample-app"
    _init_git_repo(repo)

    # 1. Modified file
    (repo / "app.py").write_text(
        "def add(a, b):\n    # USER_DIRTY_MARKER\n    return a + b + 1\n",
        encoding="utf-8",
    )
    # 2. Deleted file
    (repo / "to_delete.py").unlink()
    # 3. Renamed file (staged git mv)
    _git(repo, "mv", "old_name.py", "renamed_module.py")
    (repo / "renamed_module.py").write_text("RENAMED = 2\n", encoding="utf-8")
    # 4. Untracked file + space & CJK path
    space_cjk = repo / "dir with space" / "中文 报告.txt"
    space_cjk.parent.mkdir(parents=True, exist_ok=True)
    space_cjk.write_text("中文内容测试\n", encoding="utf-8")
    # 5. Secret .env (must be skipped) and .env.example (allowed)
    (repo / ".env").write_text("SECRET_TOKEN=super-secret-value-999999\n", encoding="utf-8")
    (repo / ".env.example").write_text("SECRET_TOKEN=replace-me\n", encoding="utf-8")
    # 6. Symlink (must be skipped when OS allows creating symlinks)
    symlink_created = False
    outside_target = tmp_path / "outside_secret.txt"
    outside_target.write_text("OUTSIDE_SECRET", encoding="utf-8")
    symlink_path = repo / "linked_secret.txt"
    try:
        os.symlink(outside_target, symlink_path)
        symlink_created = True
    except OSError:
        symlink_created = False

    status_before = _git(repo, "status", "--porcelain=v1", "-z", "-uall").stdout
    branches_before = _list_git_branches(repo)
    worktrees_before = _list_git_worktrees(repo)

    observed: dict[str, Any] = {}
    fake_secret = "ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"

    async def _fake_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        observed["wt_path"] = wt
        observed["read_only"] = ctx.read_only
        observed["app_text"] = (wt / "app.py").read_text(encoding="utf-8")
        observed["deleted_absent"] = not (wt / "to_delete.py").exists()
        observed["old_name_absent"] = not (wt / "old_name.py").exists()
        observed["renamed_text"] = (wt / "renamed_module.py").read_text(encoding="utf-8")
        observed["cjk_text"] = (wt / "dir with space" / "中文 报告.txt").read_text(encoding="utf-8")
        observed["env_absent"] = not (wt / ".env").exists()
        observed["env_example_present"] = (wt / ".env.example").exists()
        if symlink_created:
            observed["symlink_absent"] = not (wt / "linked_secret.txt").exists()

        # Red-team writes a temporary repro test inside the sandbox containing a secret token.
        repro = wt / "tests_repro_redteam.py"
        repro.write_text(
            f'TOKEN = "{fake_secret}"\n'
            "def test_add_regression():\n"
            "    assert 1 + 1 == 2\n",
            encoding="utf-8",
        )
        return ProcessResult(
            exit_code=0,
            duration_seconds=1.25,
            session_id="sess-interrogate-1",
            response_text="## L4 实跑击穿\n`tests_repro_redteam.py` 复现成功。",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_fake_exec),
    ):
        payload = run_cast(
            "interrogate",
            str(repo),
            "重点拷问 add 返回值偏移",
            me="antigravity",
            home_override=home,
        )

    # Verify mirrored contents inside sandbox
    assert observed["read_only"] is False
    assert observed["wt_path"] != repo.resolve()
    assert "USER_DIRTY_MARKER" in observed["app_text"]
    assert observed["deleted_absent"] is True
    assert observed["old_name_absent"] is True
    assert observed["renamed_text"] == "RENAMED = 2\n"
    assert observed["cjk_text"] == "中文内容测试\n"
    assert observed["env_absent"] is True
    assert observed["env_example_present"] is True
    if symlink_created:
        assert observed["symlink_absent"] is True

    # Verify sandbox payload, patch isolation, redaction, and reply persistence
    sandbox = payload["sandbox"]
    assert sandbox["enabled"] is True
    assert sandbox["cleaned_up"] is True
    assert sandbox["cleanup_errors"] == []
    assert "app.py" in sandbox["mirrored_files"]
    assert "renamed_module.py" in sandbox["mirrored_files"]
    assert "dir with space/中文 报告.txt" in sandbox["mirrored_files"]
    assert ".env" in sandbox["mirrored_skipped"]
    if symlink_created:
        assert "linked_secret.txt" in sandbox["mirrored_skipped"]

    assert sandbox["sandbox_changed_files"] == ["tests_repro_redteam.py"]
    patch_path = Path(sandbox["sandbox_patch_path"])
    reply_path = Path(sandbox["reply_path"])
    assert patch_path.is_file()
    assert reply_path.is_file()

    patch_text = patch_path.read_text(encoding="utf-8")
    assert "tests_repro_redteam.py" in patch_text
    assert "USER_DIRTY_MARKER" not in patch_text
    assert fake_secret not in patch_text
    assert "REDACTED" in patch_text

    reply_text = reply_path.read_text(encoding="utf-8")
    assert "L4 实跑击穿" in reply_text

    # Verify sandbox worktree & branch completely destroyed and primary repo untouched
    assert not observed["wt_path"].exists()
    assert payload["touched_files"] == []
    assert payload["read_only_violation"] is False
    assert _git(repo, "status", "--porcelain=v1", "-z", "-uall").stdout == status_before
    assert _list_git_branches(repo) == branches_before
    assert _list_git_worktrees(repo) == worktrees_before


def test_sandbox_cleanup_on_execution_exception(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "sample-fail-repo"
    _init_git_repo(repo)
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    status_before = _git(repo, "status", "--porcelain=v1", "-z", "-uall").stdout
    branches_before = _list_git_branches(repo)
    worktrees_before = _list_git_worktrees(repo)
    seen_wt: list[Path] = []

    async def _boom_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        seen_wt.append(wt)
        (wt / "temp_crash_probe.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        raise RuntimeError("simulated worker crash")

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_boom_exec),
        pytest.raises(CastError) as exc_info,
    ):
        run_cast("interrogate", str(repo), me="antigravity", home_override=home)

    assert exc_info.value.exit_code == 1
    assert seen_wt and not seen_wt[0].exists()
    assert _git(repo, "status", "--porcelain=v1", "-z", "-uall").stdout == status_before
    assert _list_git_branches(repo) == branches_before
    assert _list_git_worktrees(repo) == worktrees_before


def test_clean_repo_with_task_succeeds_and_without_task_returns_exit_2(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "sample-clean-repo"
    _init_git_repo(repo)

    # Clean repo without task or --diff -> exit_code=2
    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        pytest.raises(CastError) as exc_info,
    ):
        run_cast("interrogate", str(repo), me="antigravity", home_override=home)
    assert exc_info.value.exit_code == 2

    # Clean repo WITH explicit task -> succeeds
    async def _ok_exec(_runner: Any, _ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.4,
            session_id="sess-clean-1",
            response_text="干净工作区拷问完成",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_ok_exec),
    ):
        payload = run_cast(
            "interrogate",
            str(repo),
            "审计 app.py 的边界输入",
            me="antigravity",
            home_override=home,
        )
    assert payload["status"] == "completed"
    assert payload["sandbox"]["enabled"] is True
    assert payload["sandbox"]["cleaned_up"] is True
    assert payload["sandbox"]["mirrored_files"] == []


def test_sandbox_explicit_diff_base_ref(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "sample-diff-repo"
    _init_git_repo(repo)
    (repo / "app.py").write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "second commit")

    captured_prompt: list[str] = []

    async def _capture_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        captured_prompt.append(ctx.prompt)
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.5,
            session_id="sess-diff-1",
            response_text="已完成 HEAD~1 diff 拷问",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_capture_exec),
    ):
        payload = run_cast(
            "interrogate",
            str(repo),
            diff_ref="HEAD~1",
            me="antigravity",
            home_override=home,
        )

    assert payload["status"] == "completed"
    assert captured_prompt
    assert "return a * b" in captured_prompt[0]


def test_sandbox_guard_rejections_return_exit_code_2(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)

    # 1. Non-git directory
    plain_dir = tmp_path / "not-a-git-repo"
    plain_dir.mkdir()
    (plain_dir / "file.txt").write_text("hello", encoding="utf-8")
    with pytest.raises(CastError) as exc_non_git:
        run_cast("interrogate", str(plain_dir), "task", me="antigravity", home_override=home)
    assert exc_non_git.value.exit_code == 2

    # 2. Empty git repo (no HEAD commit)
    empty_git = tmp_path / "empty-git-repo"
    empty_git.mkdir()
    _git(empty_git, "init")
    with pytest.raises(CastError) as exc_empty_git:
        run_cast("interrogate", str(empty_git), "task", me="antigravity", home_override=home)
    assert exc_empty_git.value.exit_code == 2

    # Valid git repo for remaining guard checks
    repo = tmp_path / "valid-repo"
    _init_git_repo(repo)

    # 3. --resume rejected for sandbox scene
    with pytest.raises(CastError) as exc_resume:
        run_cast(
            "interrogate",
            str(repo),
            "task",
            resume_ref="cast-interrogate-20261230-000000-abcd",
            me="antigravity",
            home_override=home,
        )
    assert exc_resume.value.exit_code == 2

    # 4. --panel rejected for sandbox scene
    with pytest.raises(CastError) as exc_panel:
        run_cast_panel(
            "interrogate",
            str(repo),
            "task",
            panel_spec="auto",
            me="antigravity",
            home_override=home,
        )
    assert exc_panel.value.exit_code == 2

    # 5. Custom scene with access: write rejected
    scenes_dir = home / "scenes"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    (scenes_dir / "dangerous.md").write_text(
        "---\n"
        "no: 99\n"
        "name: Dangerous\n"
        "access: write\n"
        "effort: low\n"
        "max_rounds: 1\n"
        "prefer: cursor\n"
        "---\n"
        "Do not allow write.\n",
        encoding="utf-8",
    )
    with pytest.raises(CastError) as exc_write:
        run_cast("dangerous", str(repo), "task", me="antigravity", home_override=home)
    assert exc_write.value.exit_code == 2


def test_cli_text_json_output_and_bilingual_cast_show(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "sample-cli-repo"
    _init_git_repo(repo)
    (repo / "app.py").write_text("def add(a, b):\n    return a + b + 2\n", encoding="utf-8")

    async def _cli_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        (wt / "repro_cli.py").write_text("assert False, 'boom'\n", encoding="utf-8")
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.8,
            session_id="sess-cli-1",
            response_text="CLI 沙箱红军报告正文",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    env = _clean_cli_env(home)

    # 1. CLI text output (zh-CN)
    buf_text = io.StringIO()
    with (
        patch.dict(os.environ, env, clear=False),
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_cli_exec),
        use_lang("zh-CN"),
        redirect_stdout(buf_text),
    ):
        rc = cli_main(["cast", "interrogate", str(repo), "拷问 add"])
    assert rc == 0
    text_out = buf_text.getvalue()
    assert "沙箱红军摘要" in text_out
    assert "镜像未提交文件：1 个" in text_out
    assert "repro_cli.py" in text_out
    assert "sandbox.patch" in text_out
    assert "reply.md" in text_out
    assert "临时 worktree 与分支已彻底销毁" in text_out

    # 2. CLI --json output preserves full sandbox object
    buf_json = io.StringIO()
    with (
        patch.dict(os.environ, env, clear=False),
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_cli_exec),
        use_lang("en"),
        redirect_stdout(buf_json),
    ):
        rc_json = cli_main(["cast", "interrogate", str(repo), "stress-test add", "--json"])
    assert rc_json == 0
    parsed = json.loads(buf_json.getvalue())
    assert "sandbox" in parsed
    sb = parsed["sandbox"]
    assert sb["enabled"] is True
    assert sb["cleaned_up"] is True
    assert sb["cleanup_errors"] == []
    assert sb["sandbox_changed_files"] == ["repro_cli.py"]
    assert sb["sandbox_patch_path"].endswith("sandbox.patch")
    assert sb["reply_path"].endswith("reply.md")

    # 3. CLI text cleanup warning path when cleanup_errors is non-empty
    fake_warn_payload = {
        "run_id": "cast-interrogate-20261230-010203-beef",
        "scene": "interrogate",
        "round": 1,
        "max_rounds": 1,
        "status": "completed",
        "worker": "cursor",
        "model": "auto",
        "duration_seconds": 1.0,
        "response": "report body",
        "sandbox": {
            "enabled": True,
            "cleaned_up": False,
            "cleanup_errors": ["failed to prune branch"],
            "mirrored_files": ["app.py"],
            "mirrored_skipped": [".env"],
            "sandbox_changed_files": [],
            "sandbox_patch_path": "/tmp/fake/sandbox.patch",
            "reply_path": "/tmp/fake/reply.md",
        },
    }
    buf_warn = io.StringIO()
    with (
        patch.dict(os.environ, env, clear=False),
        patch("castrun.cli.run_cast", return_value=fake_warn_payload),
        use_lang("en"),
        redirect_stdout(buf_warn),
    ):
        rc_warn = cli_main(["cast", "interrogate", str(repo), "check"])
    assert rc_warn == 0
    warn_out = buf_warn.getvalue()
    assert "Sandbox Red-Team Summary" in warn_out
    assert "safely skipped 1: .env" in warn_out
    assert "Sandbox cleanup warning: failed to prune branch" in warn_out

    # 4. `cast show` bilingual sandbox badges
    with patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])):
        with use_lang("zh-CN"):
            show_zh = format_cast_show("antigravity", home_override=home, cwd=repo)
        with use_lang("en"):
            show_en = format_cast_show("antigravity", home_override=home, cwd=repo)

    assert "`interrogate`" in show_zh
    assert "沙箱" in show_zh
    assert "自动diff" in show_zh
    assert "`interrogate`" in show_en
    assert "sandbox" in show_en
    assert "auto diff" in show_en


def test_sandbox_rejects_multi_repo_code_workspace(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo_main = tmp_path / "repo-main"
    repo_side = tmp_path / "repo-side"
    _init_git_repo(repo_main)
    _init_git_repo(repo_side)

    ws = tmp_path / "multi.code-workspace"
    ws.write_text(
        json.dumps({"folders": [{"path": str(repo_main)}, {"path": str(repo_side)}]}),
        encoding="utf-8",
    )

    # Case 1: only secondary repo has dirty changes
    (repo_side / "app.py").write_text("SIDE_DIRTY = 1\n", encoding="utf-8")
    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process") as mock_exec,
        pytest.raises(CastError) as exc_side_only,
    ):
        run_cast("interrogate", str(ws), "audit workspace", me="antigravity", home_override=home)
    assert exc_side_only.value.exit_code == 2
    mock_exec.assert_not_called()

    # Case 2: both repos have dirty changes
    (repo_main / "app.py").write_text("MAIN_DIRTY = 1\n", encoding="utf-8")
    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process") as mock_exec2,
        pytest.raises(CastError) as exc_both,
    ):
        run_cast("interrogate", str(ws), "audit workspace", me="antigravity", home_override=home)
    assert exc_both.value.exit_code == 2
    mock_exec2.assert_not_called()


def test_sandbox_bootstrap_strict_isolation_blocks_env_symlink_and_setup_cmd(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "strict-repo"
    _init_git_repo(repo)

    marker = tmp_path / "setup_cmd_ran.marker"
    (repo / "package.json").write_text('{"name":"sample-app"}\n', encoding="utf-8")
    _git(repo, "add", "package.json")
    _git(repo, "commit", "-m", "add package.json")

    (repo / "node_modules" / "pkg").mkdir(parents=True)
    host_pkg_file = repo / "node_modules" / "pkg" / "index.js"
    host_pkg_file.write_text("HOST_ORIGINAL = true;\n", encoding="utf-8")
    (repo / ".env").write_text("API_KEY=secret-value-123\n", encoding="utf-8")
    (repo / "allowed.txt").write_text("SAFE_COPY_CONTENT\n", encoding="utf-8")
    setup_cmd = f'"{sys.executable}" -c "from pathlib import Path; Path({str(marker)!r}).write_text(\'ran\')"'
    (repo / ".castrun.json").write_text(
        json.dumps(
            {
                "bootstrap_strategy": "symlink",
                "copy_files": [".env", "allowed.txt"],
                "setup_cmd": setup_cmd,
            }
        ),
        encoding="utf-8",
    )
    trust_repo_hooks(repo, home_override=home)

    observed: dict[str, Any] = {}

    async def _fake_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        observed["env_exists"] = (wt / ".env").exists()
        observed["allowed_text"] = (wt / "allowed.txt").read_text(encoding="utf-8") if (wt / "allowed.txt").is_file() else None
        nm = wt / "node_modules"
        observed["nm_is_link"] = nm.is_symlink() or platform_utils.is_dir_link(nm)
        # Writing inside sandbox node_modules must never write through to host repo node_modules
        (nm / "pkg").mkdir(parents=True, exist_ok=True)
        (nm / "pkg" / "index.js").write_text("SANDBOX_MUTATED = true;\n", encoding="utf-8")
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.2,
            session_id="sess-strict-1",
            response_text="strict isolation checked",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_fake_exec),
    ):
        payload = run_cast("interrogate", str(repo), "audit strict isolation", me="antigravity", home_override=home)

    assert payload["status"] == "completed"
    assert observed["env_exists"] is False
    assert observed["allowed_text"] == "SAFE_COPY_CONTENT\n"
    assert observed["nm_is_link"] is False
    assert host_pkg_file.read_text(encoding="utf-8") == "HOST_ORIGINAL = true;\n"
    assert not marker.exists()


def test_sandbox_collects_non_ascii_and_spaced_redteam_files_under_quotepath_true(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "cjk-quotepath-repo"
    _init_git_repo(repo)
    _git(repo, "config", "core.quotePath", "true")

    async def _fake_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        (wt / "复现脚本.py").write_text("def test_cjk_repro():\n    assert 2 + 2 == 5\n", encoding="utf-8")
        (wt / "复现 报告.txt").write_text("含空格与中文的复现记录\n", encoding="utf-8")
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.2,
            session_id="sess-cjk-1",
            response_text="cjk files created",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_fake_exec),
    ):
        payload = run_cast("interrogate", str(repo), "测试中文路径采集", me="antigravity", home_override=home)

    sb = payload["sandbox"]
    assert "复现脚本.py" in sb["sandbox_changed_files"]
    assert "复现 报告.txt" in sb["sandbox_changed_files"]
    patch_text = Path(sb["sandbox_patch_path"]).read_text(encoding="utf-8")
    assert "def test_cjk_repro():" in patch_text
    assert "含空格与中文的复现记录" in patch_text


def test_sandbox_mirrors_deleted_and_replaced_tracked_symlinks(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "tracked-symlink-repo"
    _init_git_repo(repo)

    target_file = repo / "target.txt"
    target_file.write_text("TARGET_BODY\n", encoding="utf-8")
    link_del = repo / "link_del"
    link_rep = repo / "link_rep"
    try:
        os.symlink("target.txt", link_del)
        os.symlink("target.txt", link_rep)
    except OSError:
        pytest.skip("OS does not permit creating symlinks")

    _git(repo, "add", "target.txt", "link_del", "link_rep")
    _git(repo, "commit", "-m", "add tracked symlinks")

    # Delete link_del and replace link_rep with a regular file
    link_del.unlink()
    link_rep.unlink()
    link_rep.write_text("REPLACED_REGULAR_CONTENT\n", encoding="utf-8")

    observed: dict[str, Any] = {}

    async def _fake_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        observed["link_del_exists"] = os.path.lexists(wt / "link_del")
        observed["link_rep_is_symlink"] = (wt / "link_rep").is_symlink()
        observed["link_rep_is_file"] = (wt / "link_rep").is_file()
        observed["link_rep_text"] = (wt / "link_rep").read_text(encoding="utf-8")
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.2,
            session_id="sess-sym-1",
            response_text="symlink sync checked",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_fake_exec),
    ):
        payload = run_cast("interrogate", str(repo), me="antigravity", home_override=home)

    assert observed["link_del_exists"] is False
    assert observed["link_rep_is_symlink"] is False
    assert observed["link_rep_is_file"] is True
    assert observed["link_rep_text"] == "REPLACED_REGULAR_CONTENT\n"
    assert "link_del" in payload["sandbox"]["mirrored_files"]
    assert "link_rep" in payload["sandbox"]["mirrored_files"]
    assert "link_del" not in payload["sandbox"]["mirrored_skipped"]
    assert "link_rep" not in payload["sandbox"]["mirrored_skipped"]


def test_mirror_non_utf8_rename_token_does_not_desync_and_delete_victim(tmp_path: Path) -> None:
    src = tmp_path / "src"
    wt = tmp_path / "wt"
    src.mkdir()
    wt.mkdir()
    victim = wt / "victim.py"
    victim.write_text("KEEP_ME = True\n", encoding="utf-8")

    fake_res = subprocess.CompletedProcess(
        args=["git", "status"],
        returncode=0,
        stdout=b"R  \xffnew\x00D  victim.py\x00",
        stderr=b"",
    )
    with patch("castrun.cast._run_sandbox_git", return_value=fake_res):
        mirrored, skipped = _mirror_working_tree_to_sandbox(src, wt)

    assert mirrored == []
    assert victim.is_file()
    assert victim.read_text(encoding="utf-8") == "KEEP_ME = True\n"
    assert any("new" in item for item in skipped)
    assert any("victim.py" in item for item in skipped)


def test_mirror_overwrites_readonly_target_file(tmp_path: Path) -> None:
    src = tmp_path / "src-ro"
    _init_git_repo(src)
    (src / "readonly.txt").write_text("ORIGINAL\n", encoding="utf-8")
    _git(src, "add", "readonly.txt")
    _git(src, "commit", "-m", "add readonly file")

    wt = tmp_path / "wt-ro"
    wt.mkdir()
    wt_file = wt / "readonly.txt"
    wt_file.write_text("ORIGINAL\n", encoding="utf-8")
    os.chmod(wt_file, 0o444)

    (src / "readonly.txt").write_text("UPDATED_CONTENT\n", encoding="utf-8")

    try:
        mirrored, skipped = _mirror_working_tree_to_sandbox(src, wt)
        assert "readonly.txt" in mirrored
        assert "readonly.txt" not in skipped
        assert wt_file.read_text(encoding="utf-8") == "UPDATED_CONTENT\n"
    finally:
        if wt_file.exists():
            os.chmod(wt_file, 0o644)


def test_sandbox_double_dot_repo_name_and_init_exception_marks_failed(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "foo..bar"
    _init_git_repo(repo)
    (repo / "app.py").write_text("def add(a, b):\n    return a + b + 10\n", encoding="utf-8")

    seen_wt: list[Path] = []

    async def _ok_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        seen_wt.append(Path(ctx.primary_dir))
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.1,
            session_id="sess-dot-1",
            response_text="foo..bar ok",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_ok_exec),
    ):
        payload = run_cast("interrogate", str(repo), "audit foo..bar", me="antigravity", home_override=home)

    assert payload["status"] == "completed"
    assert payload["sandbox"]["cleaned_up"] is True
    assert seen_wt and not seen_wt[0].exists()

    # Init exception must persist manifest.json and status.json as "failed" (never stuck in "running")
    store = RunStore(home_override=home, origin="antigravity")
    runs_before = {d.name for d in store.iter_run_dirs()}

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch.object(WorktreeManager, "create_worktree", side_effect=RuntimeError("worktree boom")),
        pytest.raises(CastError) as exc_init,
    ):
        run_cast(
            "interrogate",
            str(repo),
            "trigger init fail",
            me="antigravity",
            origin="antigravity",
            home_override=home,
        )

    assert exc_init.value.exit_code == 1
    runs_after = [d.name for d in store.iter_run_dirs() if d.name not in runs_before]
    assert len(runs_after) == 1
    failed_run_id = runs_after[0]
    manifest = store.load_manifest(failed_run_id)
    assert manifest.status == "failed"
    assert manifest.results["interrogate"].status == "failed"
    status_data = json.loads((store.task_dir(failed_run_id, "interrogate") / "status.json").read_text(encoding="utf-8"))
    assert status_data["status"] == "failed"


def test_sandbox_bootstrap_changes_isolated_from_redteam_diff_baseline(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "bootstrap-baseline-repo"
    _init_git_repo(repo)
    (repo / "base.txt").write_text("BASE_V1\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "add base.txt")

    def _mutating_bootstrap(_self: Any, _src: Any, dst: Any, **_kwargs: Any) -> dict[str, str]:
        wt = Path(dst)
        (wt / "base.txt").write_text("BASE_V1\nBOOTSTRAP_TRACKED_LINE\n", encoding="utf-8")
        (wt / "bootstrap_untracked.tmp").write_text("BOOTSTRAP_UNTRACKED_BODY\n", encoding="utf-8")
        return {}

    # Case A: red-team does not touch base.txt -> neither tracked nor untracked bootstrap changes leak
    async def _exec_case_a(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        (wt / "redteam_probe.py").write_text("PROBE = 1\n", encoding="utf-8")
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.1,
            session_id="sess-bs-a",
            response_text="case A done",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch.object(WorktreeManager, "bootstrap_worktree", _mutating_bootstrap),
        patch("castrun.cast.execute_process", side_effect=_exec_case_a),
    ):
        payload_a = run_cast("interrogate", str(repo), "case A", me="antigravity", home_override=home)

    sb_a = payload_a["sandbox"]
    assert sb_a["sandbox_changed_files"] == ["redteam_probe.py"]
    patch_a = Path(sb_a["sandbox_patch_path"]).read_text(encoding="utf-8")
    assert "BOOTSTRAP_TRACKED_LINE" not in patch_a
    assert "BOOTSTRAP_UNTRACKED_BODY" not in patch_a
    assert "PROBE = 1" in patch_a

    # Case B: red-team edits the same tracked base.txt -> patch includes only red-team's delta
    async def _exec_case_b(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        wt = Path(ctx.primary_dir)
        existing = (wt / "base.txt").read_text(encoding="utf-8")
        (wt / "base.txt").write_text(existing + "REDTEAM_DELTA_LINE\n", encoding="utf-8")
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.1,
            session_id="sess-bs-b",
            response_text="case B done",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch.object(WorktreeManager, "bootstrap_worktree", _mutating_bootstrap),
        patch("castrun.cast.execute_process", side_effect=_exec_case_b),
    ):
        payload_b = run_cast("interrogate", str(repo), "case B", me="antigravity", home_override=home)

    sb_b = payload_b["sandbox"]
    assert sb_b["sandbox_changed_files"] == ["base.txt"]
    patch_b = Path(sb_b["sandbox_patch_path"]).read_text(encoding="utf-8")
    assert "+REDTEAM_DELTA_LINE" in patch_b
    assert "+BOOTSTRAP_TRACKED_LINE" not in patch_b
    assert "BOOTSTRAP_UNTRACKED_BODY" not in patch_b


def test_sandbox_subdir_target_relativizes_absolute_context_files(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "subdir-target-repo"
    _init_git_repo(repo)
    sub = repo / "sub"
    sub.mkdir()
    (sub / "foo.py").write_text("FOO = 1\n", encoding="utf-8")
    (repo / "root_note.md").write_text("# Root Note\n", encoding="utf-8")
    _git(repo, "add", "sub/foo.py", "root_note.md")
    _git(repo, "commit", "-m", "add sub and root note")

    observed: dict[str, Any] = {}

    async def _capture_exec(_runner: Any, ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        primary = Path(ctx.primary_dir)
        observed["primary_dir"] = primary
        observed["prompt"] = ctx.prompt
        observed["foo_exists"] = (primary / "foo.py").is_file()
        observed["root_note_exists"] = (primary / "../root_note.md").resolve().is_file()
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.1,
            session_id="sess-sub-1",
            response_text="subdir context ok",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_capture_exec),
    ):
        payload = run_cast(
            "interrogate",
            str(sub),
            "audit sub",
            context_files=[str(sub / "foo.py"), str(repo / "root_note.md")],
            me="antigravity",
            home_override=home,
        )

    assert payload["status"] == "completed"
    assert observed["primary_dir"].name == "sub"
    assert observed["primary_dir"].resolve() != sub.resolve()
    assert observed["foo_exists"] is True
    assert observed["root_note_exists"] is True
    assert "foo.py" in observed["prompt"]
    assert "../root_note.md" in observed["prompt"]
    assert str(repo.resolve()) not in observed["prompt"]


def test_sandbox_diff_error_warning_and_init_exc_persists_cleanup_and_fs_guard(tmp_path: Path) -> None:
    home = _setup_home(tmp_path)
    repo = tmp_path / "diff-and-init-err-repo"
    _init_git_repo(repo)

    # Part 1: diff collection exception surfaces in payload["sandbox"]["diff_error"] and summary warning
    async def _ok_exec(_runner: Any, _ctx: RunContext, *_args: Any, **_kwargs: Any) -> ProcessResult:
        return ProcessResult(
            exit_code=0,
            duration_seconds=0.1,
            session_id="sess-diff-err",
            response_text="done despite diff error",
            filtered_stderr="",
            rate_limited=False,
            is_error=False,
        )

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch("castrun.cast.execute_process", side_effect=_ok_exec),
        patch("castrun.cast.collect_diff_and_audit", side_effect=RuntimeError("boom")),
    ):
        payload = run_cast("interrogate", str(repo), "audit diff err", me="antigravity", home_override=home)

    assert payload["sandbox"]["diff_error"] == "boom"
    with use_lang("zh-CN"):
        summary_zh = format_cast_sandbox_summary(payload["sandbox"])
    with use_lang("en"):
        summary_en = format_cast_sandbox_summary(payload["sandbox"])
    assert "boom" in summary_zh
    assert "boom" in summary_en

    # Part 2: bootstrap_worktree failure + remove_worktree failure persists sandbox cleanup & fs_guard state
    store = RunStore(home_override=home, origin="antigravity")
    runs_before = {d.name for d in store.iter_run_dirs()}

    with (
        patch("castrun.cast.discover_agents", return_value=_fake_discover_rows(["cursor", "antigravity"])),
        patch.object(WorktreeManager, "bootstrap_worktree", side_effect=RuntimeError("bootstrap crash")),
        patch.object(WorktreeManager, "remove_worktree", return_value=["cleanup failed"]),
        pytest.raises(CastError) as exc_bs,
    ):
        run_cast(
            "interrogate",
            str(repo),
            "audit init cleanup",
            me="antigravity",
            origin="antigravity",
            home_override=home,
        )

    assert exc_bs.value.exit_code == 1
    new_runs = [d.name for d in store.iter_run_dirs() if d.name not in runs_before]
    assert len(new_runs) == 1
    failed_run_id = new_runs[0]
    status_data = json.loads((store.task_dir(failed_run_id, "interrogate") / "status.json").read_text(encoding="utf-8"))
    assert status_data["status"] == "failed"
    assert status_data["sandbox"]["cleaned_up"] is False
    assert status_data["sandbox"]["cleanup_errors"] == ["cleanup failed"]
    assert "touched_files" in status_data
    assert "read_only_violation" in status_data
    assert status_data["read_only_violation"] is False
