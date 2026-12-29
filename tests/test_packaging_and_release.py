"""Tests for Wheel package-data, bump-version.py, build-release.py, and GitHub workflows.

Strictly uses Python standard library + pytest (no PyYAML dependency).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import stat
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BUMP_SCRIPT = REPO_ROOT / "scripts" / "bump-version.py"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-release.py"
EXTRACT_NOTES_SCRIPT = REPO_ROOT / "scripts" / "extract-release-notes.py"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
MACOS_COMPAT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "macos-compat.yml"
RELEASE_NOTES_CONFIG = REPO_ROOT / ".github" / "release.yml"


def _load_script_module(script_path: Path, mod_name: str) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _create_sandbox_repo(
    tmp_path: Path,
    *,
    semver: str = "0.2.0",
    pep440: str | None = None,
    with_monitor_html: bool = True,
    placeholder_monitor: bool = False,
    with_vsix: bool = True,
) -> Path:
    bump = _load_script_module(BUMP_SCRIPT, "_test_bump_mod")
    py_ver = pep440 if pep440 is not None else bump.semver_to_pep440(semver)
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)

    # 1. pyproject.toml
    (root / "pyproject.toml").write_text(
        f"""[build-system]
requires = ["setuptools>=61.0"]
build-backend = "setuptools.build_meta"

[project]
name = "castrun"
version = "{py_ver}"
description = "Test package"
readme = "README.md"
license = "Apache-2.0"
license-files = ["LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"]
requires-python = ">=3.11"
dependencies = []

[project.scripts]
castrun = "castrun.cli:main"

[tool.setuptools.packages.find]
include = ["castrun*"]

[tool.setuptools.package-data]
castrun = ["rules/*.md", "scenes/*.md", "agents.json", "ui/monitor.html", "locales/*.json"]
""",
        encoding="utf-8",
    )

    # 2. castrun package + data + cache noise
    pkg = root / "castrun"
    (pkg / "rules").mkdir(parents=True)
    (pkg / "scenes").mkdir(parents=True)
    (pkg / "ui").mkdir(parents=True)
    (pkg / "locales").mkdir(parents=True)
    (pkg / "__pycache__").mkdir(parents=True)

    (pkg / "__init__.py").write_text(
        f'"""Package init."""\n\n__all__ = ["__version__"]\n__version__ = "{py_ver}"\n',
        encoding="utf-8",
    )
    (pkg / "cli.py").write_text("def main():\n    return 0\n", encoding="utf-8")
    (pkg / "agents.json").write_text('{"agents": []}\n', encoding="utf-8")
    (pkg / "rules" / "executor.md").write_text("# Executor Rules\n", encoding="utf-8")
    (pkg / "scenes" / "review.md").write_text("# Review Scene\n", encoding="utf-8")
    (pkg / "locales" / "en.json").write_text('{"common.error": "Error: {message}"}\n', encoding="utf-8")
    (pkg / "locales" / "zh-CN.json").write_text('{"common.error": "错误：{message}"}\n', encoding="utf-8")
    (pkg / "__pycache__" / "cli.cpython-311.pyc").write_bytes(b"\x00\x01\x02")
    (pkg / ".DS_Store").write_bytes(b"junk")

    if with_monitor_html:
        html_body = (
            "<!doctype html><html><body><h3>CastRun UI not built</h3></body></html>"
            if placeholder_monitor
            else "<!doctype html><html><body><div id='app'>CastRun Monitor</div></body></html>\n"
        )
        (pkg / "ui" / "monitor.html").write_text(html_body, encoding="utf-8")

    # 3. ui/package.json
    (root / "ui").mkdir(parents=True)
    (root / "ui" / "package.json").write_text(
        json.dumps({"name": "castrun-ui", "version": semver, "private": True}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 4. ide-extension/package.json + .vsix
    ide_dir = root / "ide-extension"
    ide_dir.mkdir(parents=True)
    (ide_dir / "package.json").write_text(
        json.dumps({"name": "castrun-ide", "version": semver}, indent=2) + "\n",
        encoding="utf-8",
    )
    if with_vsix:
        vsix_file = ide_dir / f"castrun-ide-{semver}.vsix"
        with zipfile.ZipFile(vsix_file, "w") as zf:
            zf.writestr("extension/package.json", json.dumps({"name": "castrun-ide", "version": semver}))
            zf.writestr("extension/LICENSE.txt", "Apache-2.0\n")
            zf.writestr("extension/NOTICE", "Notice\n")
            zf.writestr("extension/THIRD_PARTY_NOTICES.md", "# Notices\n")

    # 5. codebuddy-plugin
    cb = root / "codebuddy-plugin"
    (cb / ".codebuddy-plugin").mkdir(parents=True)
    (cb / "bin").mkdir(parents=True)
    (cb / "scripts").mkdir(parents=True)
    (cb / "node_modules" / "pkg").mkdir(parents=True)
    (cb / ".codebuddy-plugin" / "plugin.json").write_text(
        json.dumps({"name": "castrun", "version": semver}, indent=2) + "\n",
        encoding="utf-8",
    )
    (cb / "bin" / "mcp-server").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    (cb / "scripts" / "install.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    (cb / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
    (cb / ".DS_Store").write_bytes(b"junk")

    # 6. overlay/package.json
    (root / "overlay").mkdir(parents=True)
    (root / "overlay" / "package.json").write_text(
        json.dumps({"name": "castrun-overlay", "version": semver, "private": True, "type": "module"}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 7. skills
    (root / "skills" / "castrun").mkdir(parents=True)
    (root / "skills" / "castrun" / "SKILL.md").write_text("# castrun\n", encoding="utf-8")

    # 8. root files
    (root / "README.md").write_text("# castrun\n", encoding="utf-8")
    (root / "config.example.json").write_text("{}\n", encoding="utf-8")
    (root / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
    (root / "NOTICE").write_text("Notice\n", encoding="utf-8")
    (root / "THIRD_PARTY_NOTICES.md").write_text("# Notices\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    (root / "install.sh").write_text("#!/usr/bin/env bash\necho install\n", encoding="utf-8")
    (root / "install.ps1").write_text("Write-Host 'install'\n", encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# 1. pyproject.toml package-data
# ---------------------------------------------------------------------------


def test_pyproject_includes_monitor_html_in_package_data() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_data = data["tool"]["setuptools"]["package-data"]["castrun"]
    assert pkg_data == [
        "rules/*.md",
        "scenes/*.md",
        "agents.json",
        "ui/monitor.html",
        "ui/mermaid.js",
        "ui/katex.js",
        "locales/*.json",
    ]


# ---------------------------------------------------------------------------
# 2. scripts/bump-version.py
# ---------------------------------------------------------------------------


def test_semver_to_pep440_mapping() -> None:
    bump = _load_script_module(BUMP_SCRIPT, "_test_bump_mapping")
    assert bump.semver_to_pep440("0.2.0") == "0.2.0"
    assert bump.semver_to_pep440("0.2.0-rc.1") == "0.2.0rc1"
    assert bump.semver_to_pep440("1.2.3-alpha.1") == "1.2.3a1"
    assert bump.semver_to_pep440("1.2.3-a.2") == "1.2.3a2"
    assert bump.semver_to_pep440("1.2.3-beta.4") == "1.2.3b4"
    assert bump.semver_to_pep440("1.2.3-b.5") == "1.2.3b5"
    assert bump.semver_to_pep440("1.2.3-rc2") == "1.2.3rc2"

    with pytest.raises(ValueError):
        bump.semver_to_pep440("not-a-version")
    with pytest.raises(ValueError):
        bump.semver_to_pep440("0.2.0-nightly.1")


def test_bump_version_set_and_check_stable_and_prerelease(tmp_path: Path) -> None:
    repo = _create_sandbox_repo(tmp_path, semver="0.1.0")

    # Stable release
    proc = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo), "--set", "0.2.0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    assert "6 version files" in proc.stdout

    for rel in (
        "ui/package.json",
        "ide-extension/package.json",
        "codebuddy-plugin/.codebuddy-plugin/plugin.json",
        "overlay/package.json",
    ):
        raw = (repo / rel).read_text(encoding="utf-8")
        assert raw.endswith("\n")
        assert json.loads(raw)["version"] == "0.2.0"

    proc_check = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo), "--check", "v0.2.0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_check.returncode == 0, proc_check.stderr
    assert "6 files synchronized" in proc_check.stdout

    # Prerelease (-rc.1 -> rc1 in Python, -rc.1 in JS/JSON)
    proc_rc = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo), "--set", "0.2.0-rc.1"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_rc.returncode == 0, proc_rc.stderr

    pyproject_data = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["project"]["version"] == "0.2.0rc1"
    assert '__version__ = "0.2.0rc1"' in (repo / "castrun" / "__init__.py").read_text(encoding="utf-8")

    for rel in (
        "ui/package.json",
        "ide-extension/package.json",
        "codebuddy-plugin/.codebuddy-plugin/plugin.json",
        "overlay/package.json",
    ):
        raw = (repo / rel).read_text(encoding="utf-8")
        assert raw.endswith("\n")
        assert '  "version": "0.2.0-rc.1"' in raw
        assert json.loads(raw)["version"] == "0.2.0-rc.1"

    proc_rc_check = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo), "--check", "v0.2.0-rc.1"],
        capture_output=True,
        text=True,
    )
    assert proc_rc_check.returncode == 0, proc_rc_check.stderr

    proc_rc_no_tag = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo), "--check"],
        capture_output=True,
        text=True,
    )
    assert proc_rc_no_tag.returncode == 0, proc_rc_no_tag.stderr


def test_bump_version_check_detects_mismatch(tmp_path: Path) -> None:
    repo = _create_sandbox_repo(tmp_path, semver="0.2.0")

    # Introduce drift in ide-extension/package.json
    ide_pkg = repo / "ide-extension" / "package.json"
    data = json.loads(ide_pkg.read_text(encoding="utf-8"))
    data["version"] = "0.1.9"
    ide_pkg.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo), "--check"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "ide-extension/package.json" in proc.stderr
    assert "0.1.9" in proc.stderr

    # Introduce drift in overlay/package.json
    repo_overlay = _create_sandbox_repo(tmp_path / "overlay-drift", semver="0.2.0")
    overlay_pkg = repo_overlay / "overlay" / "package.json"
    overlay_data = json.loads(overlay_pkg.read_text(encoding="utf-8"))
    overlay_data["version"] = "1.0.0"
    overlay_pkg.write_text(json.dumps(overlay_data, indent=2) + "\n", encoding="utf-8")

    proc_overlay = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo_overlay), "--check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_overlay.returncode != 0
    assert "overlay/package.json" in proc_overlay.stderr
    assert "1.0.0" in proc_overlay.stderr

    # Mismatch against explicit tag even when files match each other
    repo_clean = _create_sandbox_repo(tmp_path / "clean", semver="0.2.0")
    proc_tag = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--root", str(repo_clean), "--check", "v0.3.0"],
        capture_output=True,
        text=True,
    )
    assert proc_tag.returncode != 0
    assert "0.3.0" in proc_tag.stderr


def test_real_repo_bump_version_check_passes() -> None:
    proc = subprocess.run(
        [sys.executable, str(BUMP_SCRIPT), "--check"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# 3. scripts/build-release.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("semver", "tag", "expected_pep440"),
    [
        ("0.2.0", "v0.2.0", "0.2.0"),
        ("0.2.0-rc.1", "v0.2.0-rc.1", "0.2.0rc1"),
    ],
)
def test_build_release_produces_all_7_artifacts_and_validates_contents(
    tmp_path: Path,
    semver: str,
    tag: str,
    expected_pep440: str,
) -> None:
    repo = _create_sandbox_repo(tmp_path, semver=semver)
    out_dir = tmp_path / "out"

    proc = subprocess.run(
        [
            sys.executable,
            str(BUILD_SCRIPT),
            "--repo-root",
            str(repo),
            "--out-dir",
            str(out_dir),
            "--tag",
            tag,
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"

    tar_name = f"castrun-{tag}.tar.gz"
    zip_name = f"castrun-{tag}.zip"
    whl_name = f"castrun-{expected_pep440}-py3-none-any.whl"
    vsix_name = f"castrun-ide-{semver}.vsix"

    expected_artifacts = sorted([
        tar_name,
        zip_name,
        whl_name,
        vsix_name,
        "install.sh",
        "install.ps1",
        "SHA256SUMS.txt",
    ])
    actual_artifacts = sorted(p.name for p in out_dir.iterdir() if p.is_file())
    assert actual_artifacts == expected_artifacts

    # Verify SHA256SUMS.txt ordering and digests
    sums_lines = [
        line.strip()
        for line in (out_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(sums_lines) == 6
    listed_names: list[str] = []
    for line in sums_lines:
        digest, fname = line.split("  ", 1)
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        listed_names.append(fname)
        actual_sha = hashlib.sha256((out_dir / fname).read_bytes()).hexdigest()
        assert actual_sha == digest
    assert listed_names == sorted(listed_names)
    assert "SHA256SUMS.txt" not in listed_names

    # Verify tar.gz contents, permissions, and exclusions
    prefix = f"castrun-{tag}"
    with tarfile.open(out_dir / tar_name, "r:gz") as tf:
        members = {m.name: m for m in tf.getmembers()}
        assert f"{prefix}/castrun/ui/monitor.html" in members
        assert f"{prefix}/skills/castrun/SKILL.md" in members
        assert f"{prefix}/codebuddy-plugin/.codebuddy-plugin/plugin.json" in members
        assert f"{prefix}/ide-extension/{vsix_name}" in members
        assert f"{prefix}/RELEASE_METADATA.json" in members
        assert f"{prefix}/install.sh" in members
        assert f"{prefix}/install.ps1" in members

        # Executable mode 0755 preserved
        for exec_rel in (
            f"{prefix}/install.sh",
            f"{prefix}/codebuddy-plugin/bin/mcp-server",
            f"{prefix}/codebuddy-plugin/scripts/install.sh",
        ):
            assert stat.S_IMODE(members[exec_rel].mode) == 0o755, f"{exec_rel} mode mismatch"

        # Excluded artifacts absent
        for name in members:
            assert "__pycache__" not in name
            assert not name.endswith(".pyc")
            assert "node_modules" not in name
            assert ".DS_Store" not in name

        meta_f = tf.extractfile(members[f"{prefix}/RELEASE_METADATA.json"])
        assert meta_f is not None
        meta = json.loads(meta_f.read().decode("utf-8"))
        assert meta["tag"] == tag
        assert meta["version"] == semver
        assert meta["pep440_version"] == expected_pep440

    # Verify zip contents and exclusions
    with zipfile.ZipFile(out_dir / zip_name, "r") as zf:
        znames = set(zf.namelist())
        assert f"{prefix}/castrun/ui/monitor.html" in znames
        assert f"{prefix}/RELEASE_METADATA.json" in znames
        assert f"{prefix}/ide-extension/{vsix_name}" in znames
        for name in znames:
            assert "__pycache__" not in name
            assert not name.endswith(".pyc")
            assert "node_modules" not in name
            assert ".DS_Store" not in name

    # Verify wheel contains required package-data & dist-info and excludes __pycache__
    with zipfile.ZipFile(out_dir / whl_name, "r") as wf:
        wnames = set(wf.namelist())
        assert "castrun/ui/monitor.html" in wnames
        assert "castrun/agents.json" in wnames
        assert "castrun/rules/executor.md" in wnames
        assert "castrun/scenes/review.md" in wnames
        assert "castrun/locales/en.json" in wnames
        assert "castrun/locales/zh-CN.json" in wnames
        entry_points = [n for n in wnames if n.endswith(".dist-info/entry_points.txt")]
        assert entry_points
        assert "castrun" in wf.read(entry_points[0]).decode("utf-8")
        for name in wnames:
            assert "__pycache__" not in name
            assert not name.endswith(".pyc")


def test_build_release_includes_overlay_runtime_and_excludes_test_dir(tmp_path: Path) -> None:
    repo = _create_sandbox_repo(tmp_path, semver="0.2.0")
    overlay = repo / "overlay"
    (overlay / "test").mkdir(parents=True)
    (overlay / "node_modules" / "dep").mkdir(parents=True)
    (overlay / "package.json").write_text('{"name": "castrun-overlay", "version": "0.2.0", "type": "module"}\n', encoding="utf-8")
    (overlay / "daemon.mjs").write_text("export const daemon = true;\n", encoding="utf-8")
    (overlay / "test" / "daemon.test.mjs").write_text("test('skip', () => {});\n", encoding="utf-8")
    (overlay / "node_modules" / "dep" / "index.js").write_text("export default 1;\n", encoding="utf-8")
    (overlay / ".DS_Store").write_bytes(b"junk")

    out_dir = tmp_path / "out"
    tag = "v0.2.0"
    prefix = f"castrun-{tag}"

    proc = subprocess.run(
        [
            sys.executable,
            str(BUILD_SCRIPT),
            "--repo-root",
            str(repo),
            "--out-dir",
            str(out_dir),
            "--tag",
            tag,
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"

    with tarfile.open(out_dir / f"castrun-{tag}.tar.gz", "r:gz") as tf:
        tnames = set(tf.getnames())
        assert f"{prefix}/overlay/daemon.mjs" in tnames
        assert f"{prefix}/overlay/package.json" in tnames
        assert not any(name == f"{prefix}/overlay/test" or name.startswith(f"{prefix}/overlay/test/") for name in tnames)
        assert not any("node_modules" in name or name.endswith(".DS_Store") for name in tnames)

    with zipfile.ZipFile(out_dir / f"castrun-{tag}.zip", "r") as zf:
        znames = set(zf.namelist())
        assert f"{prefix}/overlay/daemon.mjs" in znames
        assert f"{prefix}/overlay/package.json" in znames
        assert not any(name == f"{prefix}/overlay/test" or name.startswith(f"{prefix}/overlay/test/") for name in znames)
        assert not any("node_modules" in name or name.endswith(".DS_Store") for name in znames)


def test_build_release_fails_on_missing_or_placeholder_assets(tmp_path: Path) -> None:
    # Missing monitor.html
    repo_no_ui = _create_sandbox_repo(tmp_path / "no-ui", semver="0.2.0", with_monitor_html=False)
    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--repo-root", str(repo_no_ui), "--out-dir", str(tmp_path / "out1"), "--tag", "v0.2.0"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "monitor.html" in proc.stderr

    # Placeholder monitor.html
    repo_placeholder = _create_sandbox_repo(tmp_path / "placeholder", semver="0.2.0", placeholder_monitor=True)
    proc_ph = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--repo-root", str(repo_placeholder), "--out-dir", str(tmp_path / "out2"), "--tag", "v0.2.0"],
        capture_output=True,
        text=True,
    )
    assert proc_ph.returncode != 0
    assert "placeholder" in proc_ph.stderr.lower()

    # Missing VSIX
    repo_no_vsix = _create_sandbox_repo(tmp_path / "no-vsix", semver="0.2.0", with_vsix=False)
    proc_vsix = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--repo-root", str(repo_no_vsix), "--out-dir", str(tmp_path / "out3"), "--tag", "v0.2.0"],
        capture_output=True,
        text=True,
    )
    assert proc_vsix.returncode != 0
    assert ".vsix" in proc_vsix.stderr


# ---------------------------------------------------------------------------
# 4. GitHub Actions Workflows (no PyYAML)
# ---------------------------------------------------------------------------


def _extract_job_block(yaml_text: str, job_name: str) -> str:
    """Extract a top-level job block under `jobs:` without external YAML parsers."""
    lines = yaml_text.splitlines()
    start_idx = None
    for idx, line in enumerate(lines):
        if re.match(rf"^  {re.escape(job_name)}:\s*$", line):
            start_idx = idx
            break
    assert start_idx is not None, f"Job {job_name!r} not found"
    collected = [lines[start_idx]]
    for line in lines[start_idx + 1 :]:
        if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line) or (line and not line.startswith(" ")):
            break
        collected.append(line)
    return "\n".join(collected)


def test_ci_workflow_structure_and_rules() -> None:
    assert CI_WORKFLOW.is_file()
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "\t" not in text, "ci.yml must not contain tab characters"

    # Triggers
    assert "push:" in text
    assert "- main" in text
    assert "pull_request:" in text
    assert "workflow_dispatch:" in text

    # Required jobs
    version_job = _extract_job_block(text, "version-check")
    assert "bump-version.py --check" in version_job

    py_job = _extract_job_block(text, "python-test")
    for os_name in ("ubuntu-latest", "windows-latest"):
        assert os_name in py_job
    assert "macos-latest" not in py_job, "macOS checks belong in macos-compat.yml to avoid hosted pool queue cancellations"
    assert '"3.11"' in py_job
    assert '"3.12"' in py_job
    for required_win_test in (
        "test_platform_utils",
        "test_win_process_compat",
        "test_installer",
        "test_self_cli_and_install_scripts",
        "test_packaging_and_release",
        "test_origin_and_config",
        "test_workspace",
        "test_subagent_guard",
        "test_scenes_and_diff",
        "test_security_guard",
    ):
        assert required_win_test in py_job, f"Missing Windows test {required_win_test} in ci.yml"

    ui_job = _extract_job_block(text, "ui-and-ide")
    assert 'node-version: "22"' in ui_job
    assert "pnpm" in ui_job
    for step_cmd in ("typecheck", "test", "build"):
        assert f"ui run {step_cmd}" in ui_job
        assert f"ide-extension run {step_cmd}" in ui_job


def test_release_workflow_structure_and_rules() -> None:
    assert RELEASE_WORKFLOW.is_file()
    text = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    assert "\t" not in text, "release.yml must not contain tab characters"

    # Triggers & permissions
    assert "v*.*.*" in text
    assert "workflow_dispatch:" in text
    assert "dry_run:" in text
    assert "default: true" in text
    assert "permissions:" in text
    assert "contents: write" in text

    # build job
    build_job = _extract_job_block(text, "build")
    assert "ubuntu-latest" in build_job
    assert 'bump-version.py --check "$TAG"' in build_job
    assert "pytest" in build_job
    assert "install.sh --package-only" in build_job
    assert "pip install" in build_job and "build" in build_job
    assert 'build-release.py --tag "$TAG" --out-dir dist/release' in build_job
    assert "actions/upload-artifact" not in build_job
    assert "gh release create" in build_job
    assert "--draft" in build_job
    assert "--prerelease" in build_job
    assert "extract-release-notes.py" in build_job
    assert "--notes-file" in build_job
    assert "--generate-notes" in build_job
    assert "release_id=" in build_job

    assert RELEASE_NOTES_CONFIG.is_file()
    notes_cfg_text = RELEASE_NOTES_CONFIG.read_text(encoding="utf-8")
    assert "\t" not in notes_cfg_text
    assert "categories:" in notes_cfg_text

    # smoke-test job: must NOT checkout source or install Node/pnpm
    smoke_job = _extract_job_block(text, "smoke-test")
    assert "needs: build" in smoke_job
    for os_name in ("ubuntu-latest", "windows-latest"):
        assert os_name in smoke_job
    assert "macos-latest" not in smoke_job, "macOS release smoke belongs in macos-compat.yml to avoid blocking publish on queue timeouts"
    assert "actions/checkout" not in smoke_job, "smoke-test must not checkout source"
    assert "setup-node" not in smoke_job, "smoke-test must not install Node"
    assert "pnpm" not in smoke_job, "smoke-test must not install pnpm"
    assert "actions/download-artifact" not in smoke_job
    assert "needs.build.outputs.release_id" in smoke_job
    assert "SHA256SUMS.txt" in smoke_job
    assert "install.sh --non-interactive --core-only" in smoke_job
    assert "install.ps1 -NonInteractive -CoreOnly -NoModifyPath" in smoke_job
    assert "--version" in smoke_job
    assert "discover" in smoke_job
    assert "self list" in smoke_job
    assert "self sync-skills --dry-run" in smoke_job
    assert "load_monitor_html" in smoke_job
    assert "self rollback" in smoke_job
    assert "self uninstall --yes" in smoke_job
    assert "--no-deps" in smoke_job

    # publish job
    publish_job = _extract_job_block(text, "publish")
    assert "build" in publish_job and "smoke-test" in publish_job
    assert "dry_run" in publish_job
    assert "needs.build.outputs.release_id" in publish_job
    assert "draft=false" in publish_job

    # cleanup-dry-run job
    cleanup_job = _extract_job_block(text, "cleanup-dry-run")
    assert "dry_run == true" in cleanup_job
    assert "DELETE" in cleanup_job


def test_macos_compat_workflow_structure_and_rules() -> None:
    assert MACOS_COMPAT_WORKFLOW.is_file()
    text = MACOS_COMPAT_WORKFLOW.read_text(encoding="utf-8")
    assert "\t" not in text, "macos-compat.yml must not contain tab characters"

    # Triggers: async post-release smoke, scheduled off-peak regression, and manual dispatch
    assert "release:" in text
    assert "- published" in text
    assert "schedule:" in text
    assert "workflow_dispatch:" in text

    py_job = _extract_job_block(text, "python-test")
    assert "runs-on: macos-15" in py_job
    assert "python -m pytest -q" in py_job

    smoke_job = _extract_job_block(text, "release-smoke")
    assert "runs-on: macos-15" in smoke_job
    assert "actions/checkout" not in smoke_job, "release-smoke must not checkout source"
    assert "setup-node" not in smoke_job, "release-smoke must not install Node"
    assert "pnpm" not in smoke_job, "release-smoke must not install pnpm"
    assert "SHA256SUMS.txt" in smoke_job
    assert "install.sh --non-interactive --core-only" in smoke_job
    assert "load_monitor_html" in smoke_job
    assert "self rollback" in smoke_job
    assert "self uninstall --yes" in smoke_job
    assert "--no-deps" in smoke_job


# ---------------------------------------------------------------------------
# 5. scripts/extract-release-notes.py
# ---------------------------------------------------------------------------


def test_extract_release_notes_exact_version_and_missing(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        """# Changelog

## [0.1.10] - 2026-12-30

### Later
- Should not match 0.1.1

## [0.1.1-rc.1] - 2026-12-21

### RC
- Should not match 0.1.1

## [0.1.1] - 2026-12-22

### Highlights / 核心亮点
- Bilingual release notes

## 2026-12-10

### Older
- Previous entry
""",
        encoding="utf-8",
    )

    out_file = tmp_path / "notes.md"
    proc = subprocess.run(
        [
            sys.executable,
            str(EXTRACT_NOTES_SCRIPT),
            "--tag",
            "v0.1.1",
            "--changelog",
            str(changelog),
            "--output",
            str(out_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    content = out_file.read_text(encoding="utf-8")
    assert "### Highlights / 核心亮点" in content
    assert "Bilingual release notes" in content
    assert "Should not match" not in content
    assert "Previous entry" not in content

    # Prerelease exact match
    proc_rc = subprocess.run(
        [
            sys.executable,
            str(EXTRACT_NOTES_SCRIPT),
            "--tag",
            "v0.1.1-rc.1",
            "--changelog",
            str(changelog),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_rc.returncode == 0, proc_rc.stderr
    assert "Should not match 0.1.1" in proc_rc.stdout

    # Missing tag exits non-zero and cleans up stale output file
    proc_missing = subprocess.run(
        [
            sys.executable,
            str(EXTRACT_NOTES_SCRIPT),
            "--tag",
            "v9.9.9",
            "--changelog",
            str(changelog),
            "--output",
            str(out_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_missing.returncode != 0
    assert not out_file.exists()


def test_real_repo_changelog_extracts_current_bilingual_notes() -> None:
    current_semver = json.loads((REPO_ROOT / "ui" / "package.json").read_text(encoding="utf-8"))["version"]
    proc = subprocess.run(
        [
            sys.executable,
            str(EXTRACT_NOTES_SCRIPT),
            "--tag",
            f"v{current_semver}",
            "--changelog",
            str(REPO_ROOT / "CHANGELOG.md"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    assert "Highlights" in proc.stdout
    assert "核心亮点" in proc.stdout
    assert "Quick Install" in proc.stdout
    assert "SHA256SUMS.txt" in proc.stdout


def test_release_sop_and_agent_guidelines_present_and_synced() -> None:
    agents_md = REPO_ROOT / "AGENTS.md"
    releasing_md = REPO_ROOT / "docs" / "RELEASING.md"
    release_skill = REPO_ROOT / ".agents" / "skills" / "castrun-release" / "SKILL.md"

    for doc in (agents_md, releasing_md, release_skill):
        assert doc.is_file(), f"Missing release guideline file: {doc}"

    agents_text = agents_md.read_text(encoding="utf-8")
    releasing_text = releasing_md.read_text(encoding="utf-8")
    skill_text = release_skill.read_text(encoding="utf-8")

    assert "docs/RELEASING.md" in agents_text
    assert "castrun-release" in agents_text
    assert "bump-version.py" in releasing_text
    assert "extract-release-notes.py" in releasing_text
    assert "PYTHONIOENCODING=cp1252" in releasing_text
    assert "name: castrun-release" in skill_text
    assert "docs/RELEASING.md" in skill_text


def test_vsix_missing_legal_notices_is_rejected(tmp_path: Path) -> None:
    repo = _create_sandbox_repo(tmp_path / "bad-vsix", semver="0.2.0", with_vsix=False)
    bad_vsix = repo / "ide-extension" / "castrun-ide-0.2.0.vsix"
    with zipfile.ZipFile(bad_vsix, "w") as zf:
        zf.writestr("extension/package.json", '{"name":"castrun-ide","version":"0.2.0"}')
    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--repo-root", str(repo), "--out-dir", str(tmp_path / "out"), "--tag", "v0.2.0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode != 0
    assert "legal notice" in proc.stderr.lower() or "THIRD_PARTY_NOTICES.md" in proc.stderr


def test_real_vsix_and_packaging_script_enforce_legal_notices() -> None:
    install_sh = (REPO_ROOT / "ide-extension" / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "--skip-license" not in install_sh
    assert "THIRD_PARTY_NOTICES.md" in install_sh

    current_semver = json.loads((REPO_ROOT / "ide-extension" / "package.json").read_text(encoding="utf-8"))["version"]
    real_vsix = REPO_ROOT / "ide-extension" / f"castrun-ide-{current_semver}.vsix"
    if real_vsix.is_file():
        with zipfile.ZipFile(real_vsix) as zf:
            names = set(zf.namelist())
        assert "extension/LICENSE" in names or "extension/LICENSE.txt" in names
        assert "extension/NOTICE" in names
        assert "extension/THIRD_PARTY_NOTICES.md" in names



