"""Unit and CLI tests for castrun.toolchain_probe, planner fact injection, and `castrun probe`."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from castrun import cli, platform_utils
from castrun.config import DEFAULT_CONFIG, save_config
from castrun.models import RepoInfo, WorkspaceInfo
from castrun.planner import build_planner_prompt
from castrun.toolchain_probe import format_toolchain_facts_markdown, probe_repo_toolchains


def _make_fake_bin(bin_dir: Path, names: tuple[str, ...]) -> str:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        exe = bin_dir / name
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
    return str(bin_dir)


def test_probe_monorepo_toolchains(tmp_path: Path) -> None:
    repo = tmp_path / "sample-monorepo"
    repo.mkdir()
    (repo / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")

    # 1. Python subpackage WITH local .venv, pytest binary, and tests/__init__.py
    py_venv_pkg = repo / "packages" / "api-venv"
    (py_venv_pkg / ".venv" / "bin").mkdir(parents=True)
    (py_venv_pkg / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (py_venv_pkg / ".venv" / "bin" / "pytest").write_text("", encoding="utf-8")
    (py_venv_pkg / "pyproject.toml").write_text("[project]\nname = 'api-venv'\n", encoding="utf-8")
    (py_venv_pkg / "tests").mkdir()
    (py_venv_pkg / "tests" / "__init__.py").write_text("", encoding="utf-8")

    # 2. Python subpackage WITHOUT local .venv and tests/ missing __init__.py
    py_plain_pkg = repo / "packages" / "api-plain"
    py_plain_pkg.mkdir(parents=True)
    (py_plain_pkg / "requirements.txt").write_text("requests\n", encoding="utf-8")
    (py_plain_pkg / "tests").mkdir()
    (py_plain_pkg / "tests" / "test_demo.py").write_text("def test_ok(): pass\n", encoding="utf-8")

    # 3. Node subpackage inheriting root pnpm-lock.yaml + scripts
    web_app = repo / "apps" / "web"
    web_app.mkdir(parents=True)
    (web_app / "package.json").write_text(
        json.dumps(
            {
                "name": "web",
                "scripts": {
                    "dev": "vite",
                    "build": "vite build",
                    "test": "vitest run",
                    "lint": "eslint src",
                },
            }
        ),
        encoding="utf-8",
    )

    # 4. Go service + Rust lib
    go_svc = repo / "services" / "gateway"
    go_svc.mkdir(parents=True)
    (go_svc / "go.mod").write_text("module example.com/gateway\n\ngo 1.22\n", encoding="utf-8")

    rust_lib = repo / "libs" / "core-rs"
    rust_lib.mkdir(parents=True)
    (rust_lib / "Cargo.toml").write_text("[package]\nname = 'core-rs'\nversion = '0.1.0'\n", encoding="utf-8")

    # 5. Ignored directories and marker-less directories must be skipped
    (repo / "packages" / "node_modules").mkdir(parents=True)
    (repo / "packages" / "node_modules" / "package.json").write_text("{}", encoding="utf-8")
    (repo / "packages" / "docs-only").mkdir(parents=True)
    (repo / "packages" / "docs-only" / "README.md").write_text("# docs\n", encoding="utf-8")

    fake_bin = _make_fake_bin(tmp_path / "fake-bin", ("python3", "go"))
    result = probe_repo_toolchains(repo, search_path=fake_bin)

    assert result["repo_root"] == str(repo)
    assert result["repo_name"] == "sample-monorepo"

    by_path = {pkg["path"]: pkg for pkg in result["packages"]}
    assert set(by_path.keys()) == {
        "packages/api-venv",
        "packages/api-plain",
        "apps/web",
        "services/gateway",
        "libs/core-rs",
    }

    venv_py = by_path["packages/api-venv"]["python"]
    assert venv_py is not None
    assert venv_py["has_venv"] is True
    assert venv_py["venv_python"] == ".venv/bin/python"
    assert venv_py["recommended_python"] == ".venv/bin/python"
    assert venv_py["pytest_available"] is True
    assert venv_py["tests_has_init"] is True

    plain_py = by_path["packages/api-plain"]["python"]
    assert plain_py is not None
    assert plain_py["has_venv"] is False
    assert plain_py["venv_python"] is None
    assert plain_py["recommended_python"] == "python3"
    assert plain_py["pytest_available"] is False
    assert plain_py["tests_has_init"] is False

    web_node = by_path["apps/web"]["node"]
    assert web_node is not None
    assert web_node["package_manager"] == "pnpm"
    assert web_node["scripts"] == ["dev", "build", "test", "lint"]

    assert by_path["services/gateway"]["go"] == {"available": True}
    assert by_path["libs/core-rs"]["rust"] == {"available": False}


def test_probe_root_venv_fallback_and_max_subpackages(tmp_path: Path) -> None:
    repo = tmp_path / "root-venv-repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (repo / ".venv" / "bin" / "pytest").write_text("", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\nname = 'root'\n", encoding="utf-8")

    for idx in range(5):
        sub = repo / "packages" / f"svc-{idx}"
        sub.mkdir(parents=True)
        (sub / "pyproject.toml").write_text(f"[project]\nname = 'svc-{idx}'\n", encoding="utf-8")

    result = probe_repo_toolchains(repo, max_subpackages=2, search_path="")
    paths = [pkg["path"] for pkg in result["packages"]]
    assert paths == [".", "packages/svc-0", "packages/svc-1"]

    root_py = result["packages"][0]["python"]
    assert root_py["has_venv"] is True
    assert root_py["recommended_python"] == ".venv/bin/python"
    assert root_py["tests_has_init"] is None

    sub_py = result["packages"][1]["python"]
    assert sub_py["has_venv"] is False
    assert sub_py["venv_python"] is None
    assert sub_py["recommended_python"] == "../../.venv/bin/python"
    assert sub_py["pytest_available"] is True


def test_format_toolchain_facts_markdown_compact_and_max_chars(tmp_path: Path) -> None:
    repo = tmp_path / "fmt-repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps(
            {
                "name": "fmt-repo",
                "scripts": {f"script_{i}": "echo ok" for i in range(12)},
            }
        ),
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text("[project]\nname = 'fmt-repo'\n", encoding="utf-8")
    (repo / "go.mod").write_text("module example.com/fmt\n", encoding="utf-8")
    (repo / "Cargo.toml").write_text("[package]\nname = 'fmt'\n", encoding="utf-8")

    fake_bin = _make_fake_bin(tmp_path / "bin", ("python3", "pytest", "go"))
    probed = probe_repo_toolchains(repo, search_path=fake_bin)

    full_md = format_toolchain_facts_markdown([probed], max_chars=2000)
    assert "### `fmt-repo`" in full_md
    assert "script_0" in full_md
    assert "script_7" in full_md
    assert "script_8" not in full_md
    assert "(+4)" in full_md
    assert "Go(available)" in full_md
    assert "Rust(missing)" in full_md

    # Strict max_chars cap with truncation hint
    capped = format_toolchain_facts_markdown([probed], max_chars=90)
    assert len(capped) <= 90
    assert "truncated" in capped

    # Empty probes return empty string
    assert format_toolchain_facts_markdown([]) == ""
    assert format_toolchain_facts_markdown([{"repo_root": str(repo), "repo_name": "empty", "packages": []}]) == ""


def test_build_planner_prompt_injects_probed_toolchain_facts(tmp_path: Path) -> None:
    repo = tmp_path / "planner-repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (repo / ".venv" / "bin" / "pytest").write_text("", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\nname = 'planner-repo'\n", encoding="utf-8")
    (repo / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps({"name": "planner-ui", "scripts": {"typecheck": "tsc --noEmit", "build": "vite build"}}),
        encoding="utf-8",
    )

    ws_info = WorkspaceInfo(
        alias="planner-repo",
        workspace_file=None,
        track=None,
        repos=[RepoInfo(name="planner-repo", path=str(repo), is_git=True)],
    )
    prompt = build_planner_prompt(
        requirement="Implement health endpoint",
        workspace=str(repo),
        ws_info=ws_info,
        out_dir=tmp_path / "out",
    )

    assert "## 已探测到的真实工具链事实（编写 verify_cmd 必须以此为准）" in prompt
    assert ".venv/bin/python" in prompt
    assert "pnpm" in prompt
    assert "typecheck" in prompt
    assert "build" in prompt


def test_probe_windows_venv_layout_and_unreadable_repo_graceful(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "win-repo"
    (repo / ".venv" / "Scripts").mkdir(parents=True)
    (repo / ".venv" / "Scripts" / "python.exe").write_text("", encoding="utf-8")
    (repo / ".venv" / "Scripts" / "pytest.exe").write_text("", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\nname = 'win-repo'\n", encoding="utf-8")

    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)
    result = probe_repo_toolchains(repo, search_path="")
    py = result["packages"][0]["python"]
    assert py["has_venv"] is True
    assert py["venv_python"] == ".venv/Scripts/python.exe"
    assert py["recommended_python"] == ".venv/Scripts/python.exe"
    assert py["pytest_available"] is True

    # Non-existent repo in WorkspaceInfo is silently skipped by build_planner_prompt
    missing_ws = WorkspaceInfo(
        alias="missing",
        workspace_file=None,
        track=None,
        repos=[RepoInfo(name="missing", path=str(tmp_path / "does-not-exist"), is_git=False)],
    )
    prompt = build_planner_prompt(
        requirement="Check missing repo resilience",
        workspace="missing",
        ws_info=missing_ws,
        out_dir=tmp_path / "out-missing",
    )
    assert "## 已探测到的真实工具链事实（编写 verify_cmd 必须以此为准）" not in prompt


def test_cli_probe_directory_and_json_and_registered_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / ".castrun"
    repo = tmp_path / "demo-service"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\nname = 'demo-service'\n", encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps({"name": "demo-service", "scripts": {"test": "vitest", "lint": "eslint"}}),
        encoding="utf-8",
    )
    (repo / "yarn.lock").write_text("# yarn\n", encoding="utf-8")

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["workspaces"] = {"demo-ws": {"path": str(repo)}}
    save_config(cfg, home_override=home)

    monkeypatch.setenv("CASTRUN_HOME", str(home))
    # Also confirm `probe` is NOT blocked under subagent/worker read-only guard
    monkeypatch.setenv("CASTRUN_SUBAGENT", "1")

    # 1. Plain text output by directory path
    rc = cli.main(["probe", str(repo), "--lang", "en"])
    assert rc == 0
    out_text = capsys.readouterr().out
    assert "Toolchain Probe" in out_text
    assert ".venv/bin/python" in out_text
    assert "yarn" in out_text
    assert "vitest" not in out_text  # shows script names, not raw commands
    assert "test, lint" in out_text

    # 2. JSON output by registered workspace alias
    rc_json = cli.main(["probe", "demo-ws", "--json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["workspace"] == "demo-ws"
    assert payload["alias"] == "demo-ws"
    assert len(payload["repos"]) == 1
    repo_probe = payload["repos"][0]
    assert repo_probe["repo_name"] == "demo-service"
    assert repo_probe["packages"][0]["python"]["has_venv"] is True
    assert repo_probe["packages"][0]["node"]["package_manager"] == "yarn"
    assert repo_probe["packages"][0]["node"]["scripts"] == ["test", "lint"]

    # 3. Empty directory without manifests still exits 0 with friendly message
    empty_dir = tmp_path / "empty-dir"
    empty_dir.mkdir()
    rc_empty = cli.main(["probe", str(empty_dir), "--lang", "zh-CN"])
    assert rc_empty == 0
    empty_out = capsys.readouterr().out
    assert "工具链环境探测" in empty_out
    assert "未在" in empty_out
