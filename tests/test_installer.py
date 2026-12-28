"""Sandbox unit tests for the pure-stdlib installer and self-management engine."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import stat
import subprocess
import tarfile
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from castrun import installer, platform_utils
from castrun.i18n import use_lang


def _make_fake_source(
    root: Path,
    *,
    version: str = "1.2.3",
    include_vsix: bool = True,
    include_skills: bool = True,
) -> Path:
    pkg = root / "castrun"
    (pkg / "ui").mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(
        f'"""Fake package."""\n__version__ = "{version}"\n',
        encoding="utf-8",
    )
    (pkg / "cli.py").write_text(
        "import sys\n"
        "def main(argv=None):\n"
        "    args = sys.argv[1:] if argv is None else list(argv)\n"
        "    if '--version' in args:\n"
        f"        print('castrun {version}')\n"
        "        return 0\n"
        "    print('ok')\n"
        "    return 0\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main())\n",
        encoding="utf-8",
    )
    (pkg / "ui" / "monitor.html").write_text("<html><body>monitor</body></html>\n", encoding="utf-8")
    pycache = pkg / "__pycache__"
    pycache.mkdir(exist_ok=True)
    (pycache / "cli.cpython-311.pyc").write_bytes(b"pyc-junk")
    (pkg / "junk.pyc").write_bytes(b"pyc-junk")

    if include_skills:
        skill_dir = root / "skills" / "castrun"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text("# castrun skill\n", encoding="utf-8")

    cb_plugin = root / "codebuddy-plugin"
    cb_plugin.mkdir(parents=True, exist_ok=True)
    (cb_plugin / "plugin.json").write_text('{"name": "castrun"}\n', encoding="utf-8")

    if include_vsix:
        ide_dir = root / "ide-extension"
        ide_dir.mkdir(parents=True, exist_ok=True)
        (ide_dir / f"castrun-ide-{version}.vsix").write_bytes(b"PK\x03\x04fake-vsix")
        (ide_dir / "ignored.ts").write_text("// should not be copied\n", encoding="utf-8")

    for name in (
        "pyproject.toml",
        "config.example.json",
        "LICENSE",
        "NOTICE",
        "THIRD_PARTY_NOTICES.md",
        "CHANGELOG.md",
    ):
        (root / name).write_text(f"content:{name}\n", encoding="utf-8")
    (root / "RELEASE_METADATA.json").write_text(
        json.dumps({"version": version, "tag": f"v{version}"}) + "\n",
        encoding="utf-8",
    )
    return root


def _build_tar_gz(source_dir: Path, archive_path: Path, *, wrap_top_dir: str | None = None) -> Path:
    with tarfile.open(archive_path, "w:gz") as tf:
        for path in sorted(source_dir.rglob("*")):
            rel = path.relative_to(source_dir)
            arcname = f"{wrap_top_dir}/{rel.as_posix()}" if wrap_top_dir else rel.as_posix()
            tf.add(path, arcname=arcname, recursive=False)
    return archive_path


def _build_zip(source_dir: Path, archive_path: Path, *, wrap_top_dir: str | None = None) -> Path:
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(source_dir.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(source_dir)
            arcname = f"{wrap_top_dir}/{rel.as_posix()}" if wrap_top_dir else rel.as_posix()
            zf.write(path, arcname=arcname)
    return archive_path


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_path_helpers_respect_overrides_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom_home = tmp_path / "custom-home"
    custom_bin = tmp_path / "custom-bin"
    monkeypatch.setenv("CASTRUN_HOME", str(custom_home))
    monkeypatch.setenv("CASTRUN_BIN_DIR", str(custom_bin))

    assert installer.get_install_home() == custom_home.resolve()
    assert installer.get_bin_dir() == custom_bin.resolve()
    assert installer.get_install_home(tmp_path / "arg-home") == (tmp_path / "arg-home").resolve()
    assert installer.get_bin_dir(tmp_path / "arg-bin") == (tmp_path / "arg-bin").resolve()

    monkeypatch.delenv("CASTRUN_BIN_DIR", raising=False)
    win_local = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(win_local))
    with patch.object(platform_utils, "is_windows", return_value=True):
        assert installer.get_bin_dir() == (win_local / "castrun" / "bin").resolve()


def test_parse_and_verify_sha256_pass_and_tamper(tmp_path: Path) -> None:
    sample = tmp_path / "castrun-v1.0.0.tar.gz"
    sample.write_bytes(b"hello release payload")
    digest = _sha256_file(sample)

    sums_text = (
        "# checksums\n"
        f"{digest.upper()}  ./castrun-v1.0.0.tar.gz\n"
        f"{'a' * 64} *dist/other.zip\n"
    )
    parsed = installer.parse_sha256sums(sums_text)
    assert parsed["castrun-v1.0.0.tar.gz"] == digest
    assert parsed["dist/other.zip"] == "a" * 64
    assert parsed["other.zip"] == "a" * 64

    assert installer.verify_sha256(sample, digest.upper()) == digest

    sample.write_bytes(b"tampered payload!")
    with pytest.raises(installer.InstallerError, match="SHA256 校验失败"):
        installer.verify_sha256(sample, digest)

    with pytest.raises(installer.InstallerError, match="非法 SHA256"):
        installer.verify_sha256(sample, "not-a-valid-hex")


def test_download_release_archive_local_http_verify_and_tamper(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="2.0.0")
    serve_dir = tmp_path / "server"
    tag_dir = serve_dir / "v2.0.0"
    tag_dir.mkdir(parents=True)

    archive_name = "castrun-v2.0.0.tar.gz"
    archive_file = _build_tar_gz(src, tag_dir / archive_name, wrap_top_dir="castrun-v2.0.0")
    good_hash = _sha256_file(archive_file)
    sums_path = tag_dir / "SHA256SUMS.txt"
    sums_path.write_text(f"{good_hash}  {archive_name}\n", encoding="utf-8")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(serve_dir), **kwargs)

        def do_GET(self):
            if self.path == "/releases/latest":
                self.send_response(302)
                self.send_header("Location", "/releases/tag/v2.0.0")
                self.end_headers()
                return
            if self.path == "/releases/tag/v2.0.0":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
                return
            super().do_GET()

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        assert installer.resolve_latest_tag(release_base_url=base_url) == "v2.0.0"

        dl_dir = tmp_path / "dl"
        downloaded = installer.download_release_archive(
            "latest",
            dl_dir,
            archive_ext=".tar.gz",
            release_base_url=base_url,
            verify=True,
        )
        assert downloaded.is_file()
        assert downloaded.name == archive_name

        # Tamper checksum on server -> must fail and delete untrusted download.
        sums_path.write_text(f"{'0' * 64}  {archive_name}\n", encoding="utf-8")
        dl_bad = tmp_path / "dl-bad"
        with pytest.raises(installer.InstallerError, match="SHA256 校验失败"):
            installer.download_release_archive(
                "v2.0.0",
                dl_bad,
                archive_ext=".tar.gz",
                release_base_url=base_url,
                verify=True,
            )
        assert not (dl_bad / archive_name).exists()
    finally:
        server.shutdown()
        server.server_close()


def test_extract_release_archive_tar_and_zip_happy_path(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="1.5.0")
    tar_path = _build_tar_gz(src, tmp_path / "pkg.tar.gz", wrap_top_dir="castrun-v1.5.0")
    zip_path = _build_zip(src, tmp_path / "pkg.zip", wrap_top_dir="castrun-v1.5.0")

    tar_root = installer.extract_release_archive(tar_path, tmp_path / "out-tar")
    assert (tar_root / "castrun" / "__init__.py").is_file()
    assert tar_root.name == "castrun-v1.5.0"

    zip_root = installer.extract_release_archive(zip_path, tmp_path / "out-zip")
    assert (zip_root / "castrun" / "__init__.py").is_file()
    assert zip_root.name == "castrun-v1.5.0"


def test_extract_rejects_zip_slip_and_symlink_escape(tmp_path: Path) -> None:
    escape_zip = tmp_path / "zip-slip.zip"
    with zipfile.ZipFile(escape_zip, "w") as zf:
        zf.writestr("../pwned.txt", "evil")
    dest = tmp_path / "dest-zip"
    with pytest.raises(installer.InstallerError, match="路径穿越"):
        installer.extract_release_archive(escape_zip, dest)
    assert not (tmp_path / "pwned.txt").exists()

    abs_zip = tmp_path / "abs.zip"
    with zipfile.ZipFile(abs_zip, "w") as zf:
        zf.writestr("/etc/passwd", "evil")
    with pytest.raises(installer.InstallerError, match="绝对路径"):
        installer.extract_release_archive(abs_zip, tmp_path / "dest-abs-zip")

    sym_zip = tmp_path / "sym-escape.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        info = zipfile.ZipInfo("castrun/evil_link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "../../outside")
    with pytest.raises(installer.InstallerError, match="越界链接"):
        installer.extract_release_archive(sym_zip, tmp_path / "dest-sym-zip")


def test_extract_rejects_tar_slip_abs_symlink_and_hardlink(tmp_path: Path) -> None:
    # 1) .. traversal
    slip_tar = tmp_path / "tar-slip.tar.gz"
    with tarfile.open(slip_tar, "w:gz") as tf:
        data = b"evil"
        info = tarfile.TarInfo("../escaped.txt")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(installer.InstallerError, match="路径穿越"):
        installer.extract_release_archive(slip_tar, tmp_path / "out1")
    assert not (tmp_path / "escaped.txt").exists()

    # 2) absolute path
    abs_tar = tmp_path / "tar-abs.tar.gz"
    with tarfile.open(abs_tar, "w:gz") as tf:
        data = b"evil"
        info = tarfile.TarInfo("/tmp/evil.txt")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(installer.InstallerError, match="绝对路径"):
        installer.extract_release_archive(abs_tar, tmp_path / "out2")

    # 3) symlink escape
    sym_tar = tmp_path / "tar-sym.tar.gz"
    with tarfile.open(sym_tar, "w:gz") as tf:
        info = tarfile.TarInfo("sub/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "../../outside"
        tf.addfile(info)
    with pytest.raises(installer.InstallerError, match="越界链接"):
        installer.extract_release_archive(sym_tar, tmp_path / "out3")

    # 4) hardlink escape
    lnk_tar = tmp_path / "tar-lnk.tar.gz"
    with tarfile.open(lnk_tar, "w:gz") as tf:
        info = tarfile.TarInfo("sub/hard")
        info.type = tarfile.LNKTYPE
        info.linkname = "../outside.txt"
        tf.addfile(info)
    with pytest.raises(installer.InstallerError, match="越界链接"):
        installer.extract_release_archive(lnk_tar, tmp_path / "out4")


def test_core_only_offline_install_and_entrypoints(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="0.9.0")
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    plugin_dir = tmp_path / "agy-plugin"
    plugin_dir.mkdir()

    # Seed an active live run manifest to verify non-blocking warning.
    manifest = home / "runs" / "run-live" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps({"run_id": "run-live", "origin": "cursor", "status": "running", "pid": os.getpid()}),
        encoding="utf-8",
    )

    result = installer.install_from_directory(
        src,
        home=home,
        bin_dir=bin_dir,
        core_only=True,
        agy_plugin_dir=plugin_dir,
    )

    assert result["version"] == "0.9.0"
    assert result["core_only"] is True
    assert result["deps_installed"] is False
    assert result["deps_installer"] == "core-only"
    assert len(result["live_runs"]) == 1
    assert any("正在运行" in w for w in result["warnings"])

    rel_dir = Path(result["release_dir"])
    assert (rel_dir / "castrun" / "__init__.py").is_file()
    assert not (rel_dir / "castrun" / "__pycache__").exists()
    assert not (rel_dir / "castrun" / "junk.pyc").exists()
    assert (rel_dir / "skills" / "castrun" / "SKILL.md").is_file()
    assert (rel_dir / "codebuddy-plugin" / "plugin.json").is_file()
    assert (rel_dir / "ide-extension" / "castrun-ide-0.9.0.vsix").is_file()
    assert not (rel_dir / "ide-extension" / "ignored.ts").exists()
    assert (rel_dir / "LICENSE").is_file()
    assert (rel_dir / "RELEASE_METADATA.json").is_file()

    meta = json.loads((rel_dir / "release.json").read_text(encoding="utf-8"))
    assert meta["release_id"] == result["release_id"]
    assert meta["version"] == "0.9.0"
    assert meta["monitor_html_bytes"] > 0

    assert platform_utils.venv_python_path(home / "runtime" / ".venv").exists()
    assert (home / "runtime" / "current").is_symlink()
    assert (home / "runtime" / "current").resolve() == rel_dir.resolve()

    entry = Path(result["entrypoint"])
    assert entry.is_file()
    assert "PYTHONSAFEPATH=1" in entry.read_text(encoding="utf-8")
    assert os.access(entry, os.X_OK)

    # Execute generated wrapper to confirm it runs the installed fake CLI.
    proc = subprocess.run([str(entry), "--version"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "castrun 0.9.0" in proc.stdout

    expected_mcp_name = "mcp-server.cmd" if platform_utils.is_windows() else "mcp-server"
    mcp_entry = Path(result["agy_mcp_entrypoint"])
    assert mcp_entry == plugin_dir / "bin" / expected_mcp_name
    assert mcp_entry.is_file()
    assert "castrun.mcp_server" in mcp_entry.read_text(encoding="utf-8")


def test_non_core_dep_install_pip_uv_fallback_and_error(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="1.0.0")
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"

    # Pre-create core venv so venv.create is fast and offline.
    installer.install_from_directory(src, home=home, bin_dir=bin_dir, core_only=True)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if "-m" in cmd and "pip" in cmd:
            return subprocess.CompletedProcess(cmd, 1, "", "pip failed")
        return subprocess.CompletedProcess(cmd, 0, "uv ok", "")

    with (
        patch("castrun.installer.subprocess.run", side_effect=fake_run),
        patch("castrun.installer.shutil.which", return_value="/usr/local/bin/uv"),
    ):
        res = installer.install_from_directory(
            src,
            version="v1.0.1",
            home=home,
            bin_dir=bin_dir,
            core_only=False,
            pip_index="https://mirrors.example.com/simple",
        )
    assert res["deps_installed"] is True
    assert res["deps_installer"] == "uv"
    assert any("--index-url" in c and "https://mirrors.example.com/simple" in c for c in calls)
    assert any(c[0] == "/usr/local/bin/uv" and "--python" in c for c in calls)

    # Both pip and uv fail -> InstallerError with actionable hints and no orphan release dir.
    before_dirs = {p.name for p in (home / "runtime" / "releases").iterdir()}

    def fail_all(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "network unreachable")

    with (
        patch("castrun.installer.subprocess.run", side_effect=fail_all),
        patch("castrun.installer.shutil.which", return_value="/usr/local/bin/uv"),
    ):
        with pytest.raises(installer.InstallerError) as exc_info:
            installer.install_from_directory(src, version="v1.0.2", home=home, bin_dir=bin_dir, core_only=False)
    msg = str(exc_info.value)
    assert "--core-only" in msg
    assert "--pip-index" in msg
    after_dirs = {p.name for p in (home / "runtime" / "releases").iterdir()}
    assert after_dirs == before_dirs


def test_upgrade_backup_prune_and_rollback(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    home.mkdir(parents=True)
    (home / "config.json").write_text('{"default_track": "personal"}\n', encoding="utf-8")

    # Seed a legacy release-runtime.sh style directory to verify compatibility.
    legacy_dir = home / "runtime" / "releases" / "20261201-010000-abc1234"
    (legacy_dir / "castrun").mkdir(parents=True)
    (legacy_dir / "release.json").write_text(
        json.dumps(
            {
                "release_id": "20261201-010000-abc1234",
                "created_at": "2026-12-01T01:00:00.000000Z",
                "git_sha": "abc1234",
            }
        ),
        encoding="utf-8",
    )

    base_time = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    installed_ids: list[str] = []
    for idx, ver in enumerate(("v1.0.0", "v1.1.0", "v1.2.0")):
        src = _make_fake_source(tmp_path / f"src-{idx}", version=ver.lstrip("v"))
        fake_now = base_time + timedelta(minutes=idx)
        with patch("castrun.installer.datetime") as mock_dt:
            mock_dt.now.return_value = fake_now
            mock_dt.fromtimestamp.side_effect = datetime.fromtimestamp
            res = installer.install_from_directory(
                src,
                version=ver,
                home=home,
                bin_dir=bin_dir,
                core_only=True,
                keep_releases=2,
            )
        assert res["backup_dir"] is not None
        assert Path(res["backup_dir"]).is_dir()
        installed_ids.append(res["release_id"])

    # Only the 2 newest releases should survive pruning (legacy + v1.0.0 pruned).
    listed = installer.list_releases(home)
    surviving = [r["release_id"] for r in listed["releases"]]
    assert surviving == [installed_ids[2], installed_ids[1]]
    assert listed["current"] == installed_ids[2]
    assert not legacy_dir.exists()

    # Rollback to previous release (v1.1.0).
    rb = installer.rollback_release(home=home)
    assert rb["previous"] == installed_ids[2]
    assert rb["current"] == installed_ids[1]
    assert rb["changed"] is True
    assert (home / "runtime" / "current").resolve().name == installed_ids[1]

    # Prune with keep_releases=1 must NEVER delete active current even if older!
    src_new = _make_fake_source(tmp_path / "src-new", version="1.3.0")
    with patch("castrun.installer.datetime") as mock_dt:
        mock_dt.now.return_value = base_time + timedelta(minutes=10)
        mock_dt.fromtimestamp.side_effect = datetime.fromtimestamp
        res_new = installer.install_from_directory(
            src_new,
            version="v1.3.0",
            home=home,
            bin_dir=bin_dir,
            core_only=True,
            keep_releases=2,
        )
    # Rollback explicitly by version tag "v1.2.0" (v1.1.0 was pruned when v1.3.0 kept latest 2).
    rb_tag = installer.rollback_release("v1.2.0", home=home)
    assert rb_tag["current"] == installed_ids[2]
    # Re-prune directly with keep=1 while current points to older release -> current survives.
    pruned = installer._prune_old_releases(home, 1)
    assert installed_ids[2] not in pruned
    assert (home / "runtime" / "releases" / installed_ids[2]).is_dir()
    assert (home / "runtime" / "releases" / res_new["release_id"]).is_dir()

    # Compatibility with release-runtime.sh release id format.
    legacy2 = home / "runtime" / "releases" / "20261202-020000-def5678"
    (legacy2 / "castrun").mkdir(parents=True)
    (legacy2 / "release.json").write_text(
        json.dumps({"release_id": "20261202-020000-def5678", "created_at": "2026-12-02T02:00:00.000000Z"}),
        encoding="utf-8",
    )
    rb_legacy = installer.rollback_release("20261202-020000-def5678", home=home)
    assert rb_legacy["current"] == "20261202-020000-def5678"


def test_windows_cmd_entrypoint_generation_without_registry_touch(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="2.1.0")
    home = tmp_path / "win-home"
    bin_dir = tmp_path / "win-bin"

    # Pre-create venv dir layout so venv.create works on Unix while simulating Windows mode.
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch("castrun.installer.venv.create") as mock_venv,
        patch("castrun.installer._ensure_windows_user_path") as mock_reg,
    ):
        mock_reg.return_value = False
        res = installer.install_from_directory(
            src,
            home=home,
            bin_dir=bin_dir,
            core_only=True,
            modify_path=True,
        )
        mock_venv.assert_called_once()
        mock_reg.assert_called_once_with(bin_dir.resolve())

    entry = Path(res["entrypoint"])
    assert entry.name == "castrun.cmd"
    raw = entry.read_bytes()
    assert b"\r\n" in raw
    text = raw.decode("utf-8")
    assert "@echo off" in text
    assert r"Scripts\python.exe" in text
    assert 'set "BASE_PYTHON=' in text
    assert 'if /i "%~1"=="self" if /i "%~2"=="uninstall"' in text
    assert 'set "CASTRUN_DEFER_UNLINK=%~f0"' in text
    assert "PYTHONSAFEPATH=1" in text
    assert "PYTHONUTF8=1" in text
    assert "PYTHONIOENCODING=utf-8:replace" in text
    assert '"%PYTHON%" -m castrun.cli %*' in text
    assert '(goto) 2>nul & del /f /q "%~f0" >nul 2>&1 & cmd /c exit 0' in text


def test_sync_skills_dry_run_backup_idempotent_and_windows_copy_fallback(tmp_path: Path) -> None:
    src = tmp_path / "src-skill"
    src.mkdir()
    (src / "SKILL.md").write_text("# skill v1\n", encoding="utf-8")
    target_home = tmp_path / "user-home"
    target_home.mkdir()

    # Pre-existing real directory for cursor -> should be backed up.
    cursor_skill = target_home / ".cursor" / "skills" / "castrun"
    cursor_skill.mkdir(parents=True)
    (cursor_skill / "old.txt").write_text("legacy", encoding="utf-8")

    # 1) dry-run must not mutate filesystem.
    dry = installer.sync_skills(src, target_home=target_home, dry_run=True)
    assert dry["dry_run"] is True
    by_client_dry = {row["client"]: row for row in dry["clients"]}
    assert by_client_dry["antigravity"]["action"] == "skip"
    assert by_client_dry["cursor"]["action"] == "backup_and_link"
    assert by_client_dry["claude"]["action"] == "link"
    assert not (target_home / ".agents").exists()
    assert (cursor_skill / "old.txt").is_file()

    # 2) real sync backs up cursor and links others.
    real = installer.sync_skills(src, target_home=target_home, dry_run=False)
    by_client = {row["client"]: row for row in real["clients"]}
    assert by_client["antigravity"]["action"] == "skip"
    assert by_client["cursor"]["action"] == "backup_and_link"
    backup_path = Path(by_client["cursor"]["backup_path"])
    assert (backup_path / "old.txt").read_text(encoding="utf-8") == "legacy"
    assert cursor_skill.is_symlink()
    assert (target_home / ".claude" / "skills" / "castrun").is_symlink()

    # 3) idempotent second run.
    again = installer.sync_skills(src, target_home=target_home, dry_run=False)
    by_client_again = {row["client"]: row for row in again["clients"]}
    assert by_client_again["cursor"]["action"] == "ok"
    assert by_client_again["claude"]["action"] == "ok"

    # 4) Windows fallback to copy when create_dir_link fails.
    win_home = tmp_path / "win-user-home"
    win_home.mkdir()
    with (
        patch.object(platform_utils, "is_windows", return_value=True),
        patch.object(platform_utils, "create_dir_link", side_effect=OSError("privilege denied")),
    ):
        win_res = installer.sync_skills(
            src,
            target_home=win_home,
            clients="cursor",
            explicit_clients=True,
        )
    assert win_res["clients"][0]["mode"] == "copy_fallback"
    assert (win_home / ".cursor" / "skills" / "castrun" / "SKILL.md").is_file()


def test_install_ide_extension_all_single_and_missing_error(tmp_path: Path) -> None:
    rel_dir = tmp_path / "release"
    (rel_dir / "ide-extension").mkdir(parents=True)
    vsix = rel_dir / "ide-extension" / "castrun-ide-1.0.0.vsix"
    vsix.write_bytes(b"vsix")

    ran: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        ran.append(list(cmd))
        if "--list-extensions" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "netizen7777.castrun-ide\n", "")
        return subprocess.CompletedProcess(cmd, 0, "installed", "")

    def fake_resolve(ide: str) -> str | None:
        return "/fake/bin/cursor" if ide == "cursor" else None

    with (
        patch("castrun.installer._resolve_ide_cli", side_effect=fake_resolve),
        patch("castrun.installer.subprocess.run", side_effect=fake_run),
    ):
        res_all = installer.install_ide_extension("all", release_dir=rel_dir)
    assert len(res_all["installed"]) == 1
    assert res_all["installed"][0]["ide"] == "cursor"
    assert len(res_all["skipped"]) == 3
    assert ran == [
        ["/fake/bin/cursor", "--list-extensions"],
        ["/fake/bin/cursor", "--install-extension", str(vsix.resolve()), "--force"],
    ]

    with patch("castrun.installer._resolve_ide_cli", return_value=None):
        with pytest.raises(installer.InstallerError) as exc_info:
            installer.install_ide_extension("antigravity", release_dir=rel_dir)
    assert str(vsix.resolve()) in str(exc_info.value)


def test_install_ide_extension_uninstalls_legacy_duplicate_publisher(tmp_path: Path) -> None:
    rel_dir = tmp_path / "release"
    (rel_dir / "ide-extension").mkdir(parents=True)
    vsix = rel_dir / "ide-extension" / "castrun-ide-1.1.0.vsix"
    with zipfile.ZipFile(vsix, "w") as zf:
        zf.writestr(
            "extension/package.json",
            json.dumps({"name": "castrun-ide", "publisher": "netizen7777", "version": "1.1.0"}),
        )

    ran: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        ran.append(list(cmd))
        if "--list-extensions" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "other.unrelated-ext\nlegacy-pub.castrun-ide\nnetizen7777.castrun-ide\n",
                "",
            )
        return subprocess.CompletedProcess(cmd, 0, "ok", "")

    with (
        patch("castrun.installer._resolve_ide_cli", return_value="/fake/bin/antigravity-ide"),
        patch("castrun.installer.subprocess.run", side_effect=fake_run),
    ):
        res = installer.install_ide_extension("antigravity", release_dir=rel_dir)

    assert ran == [
        ["/fake/bin/antigravity-ide", "--list-extensions"],
        ["/fake/bin/antigravity-ide", "--uninstall-extension", "legacy-pub.castrun-ide"],
        ["/fake/bin/antigravity-ide", "--install-extension", str(vsix.resolve()), "--force"],
    ]
    assert res["installed"][0]["uninstalled_legacy"] == ["legacy-pub.castrun-ide"]


def test_uninstall_runtime_preserves_data_and_purge_removes_all(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="1.0.0")
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    installer.install_from_directory(src, home=home, bin_dir=bin_dir, core_only=True)

    (home / "config.json").write_text('{"keep": true}\n', encoding="utf-8")
    (home / "runs" / "r1").mkdir(parents=True)
    (home / "runs" / "r1" / "manifest.json").write_text('{"run_id": "r1"}\n', encoding="utf-8")

    cli_entry = bin_dir / ("castrun.cmd" if platform_utils.is_windows() else "castrun")

    # dry-run preserves everything.
    dry = installer.uninstall_runtime(home=home, bin_dir=bin_dir, purge=False, dry_run=True)
    assert dry["removed"] == []
    assert len(dry["planned_removals"]) == 2
    assert (home / "runtime").exists()
    assert cli_entry.exists()

    # default uninstall deletes runtime/ & CLI entry, keeps config & runs.
    res = installer.uninstall_runtime(home=home, bin_dir=bin_dir, purge=False, dry_run=False)
    assert not (home / "runtime").exists()
    assert not cli_entry.exists()
    assert (home / "config.json").is_file()
    assert (home / "runs" / "r1" / "manifest.json").is_file()
    assert any(p.endswith("config.json") for p in res["preserved"])

    # re-install then purge -> removes entire home dir too.
    installer.install_from_directory(src, home=home, bin_dir=bin_dir, core_only=True)
    res_purge = installer.uninstall_runtime(home=home, bin_dir=bin_dir, purge=True, dry_run=False)
    assert res_purge["purge"] is True
    assert not home.exists()
    assert not cli_entry.exists()


def test_uninstall_defers_active_wrapper_unlink_when_env_set(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="1.0.0")
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    res_install = installer.install_from_directory(src, home=home, bin_dir=bin_dir, core_only=True)
    entry = Path(res_install["entrypoint"])
    marker = tmp_path / "defer.flag"

    with patch.dict(
        os.environ,
        {
            "CASTRUN_DEFER_UNLINK": str(entry),
            "CASTRUN_DEFER_MARKER": str(marker),
        },
        clear=False,
    ):
        dry = installer.uninstall_runtime(home=home, bin_dir=bin_dir, dry_run=True)
        assert dry["removed"] == []
        assert not marker.exists()

        res = installer.uninstall_runtime(home=home, bin_dir=bin_dir, dry_run=False)
        assert not (home / "runtime").exists()
        assert entry.exists()
        assert marker.is_file()
        assert str(entry) in res["removed"]


def test_interactive_detection_and_install_release_branches(tmp_path: Path) -> None:
    assert not installer.is_interactive_session(non_interactive=True)
    assert not installer.is_interactive_session(yes=True)
    assert not installer.is_interactive_session(env={"CI": "true"})
    assert not installer.is_interactive_session(env={"GITHUB_ACTIONS": "1"})

    fake_tty = MagicMock()
    fake_tty.isatty.return_value = True
    with (
        patch("castrun.installer.sys.stdin", fake_tty),
        patch("castrun.installer.sys.stdout", fake_tty),
    ):
        assert installer.is_interactive_session(env={}) is True

    # Non-interactive: only runs explicit flags.
    src = _make_fake_source(tmp_path / "src", version="3.0.0")
    home1 = tmp_path / "home-nonint"
    bin1 = tmp_path / "bin-nonint"
    target_home1 = tmp_path / "user-nonint"
    target_home1.mkdir()

    res_nonint = installer.install_release(
        source_dir=src,
        home=home1,
        bin_dir=bin1,
        core_only=True,
        non_interactive=True,
        run_init=True,
        target_home=target_home1,
    )
    assert res_nonint["interactive"] is False
    assert res_nonint["post_actions"]["init"]["created"] is True
    assert res_nonint["post_actions"]["sync_skills"] is None
    assert res_nonint["post_actions"]["install_ide"] is None
    assert (home1 / "config.json").is_file()
    assert not (target_home1 / ".agents").exists()

    # Interactive: prompts init -> sync-skills -> install-ide.
    home2 = tmp_path / "home-int"
    bin2 = tmp_path / "bin-int"
    target_home2 = tmp_path / "user-int"
    target_home2.mkdir()
    asked: list[str] = []

    def fake_prompt(question: str, default: bool) -> bool:
        asked.append(question)
        return "IDE" not in question  # say yes to init & sync-skills, no to install-ide

    with patch("castrun.installer.is_interactive_session", return_value=True):
        res_int = installer.install_release(
            source_dir=src,
            home=home2,
            bin_dir=bin2,
            core_only=True,
            target_home=target_home2,
            prompt_fn=fake_prompt,
        )
    assert res_int["interactive"] is True
    assert len(asked) == 3
    assert res_int["post_actions"]["init"]["created"] is True
    assert res_int["post_actions"]["sync_skills"] is not None
    assert res_int["post_actions"]["install_ide"] is None
    assert (target_home2 / ".cursor" / "skills" / "castrun").is_symlink()


def test_cli_main_install_list_rollback_uninstall(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = _make_fake_source(tmp_path / "src", version="4.0.0")
    home = tmp_path / "cli-home"
    bin_dir = tmp_path / "cli-bin"

    rc = installer.main(
        [
            "install",
            "--source",
            str(src),
            "--home",
            str(home),
            "--bin-dir",
            str(bin_dir),
            "--core-only",
            "--non-interactive",
            "--init",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == "4.0.0"
    assert payload["post_actions"]["init"]["created"] is True

    rc_list = installer.main(["list", "--home", str(home), "--json"])
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed["releases"]) == 1

    # Rollback with only 1 release fails gracefully with exit 1.
    rc_rb = installer.main(["rollback", "--home", str(home)])
    assert rc_rb == 1
    assert "没有可回滚" in capsys.readouterr().err

    rc_un = installer.main(["uninstall", "--home", str(home), "--bin-dir", str(bin_dir), "--dry-run", "--json"])
    assert rc_un == 0
    un_payload = json.loads(capsys.readouterr().out)
    assert un_payload["dry_run"] is True


def test_same_second_installs_monotonic_after_prune(tmp_path: Path) -> None:
    src = _make_fake_source(tmp_path / "src", version="1.0.0")
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    fixed_time = datetime(2026, 12, 21, 15, 19, 54, tzinfo=timezone.utc)

    ids: list[str] = []
    for _ in range(4):
        with patch("castrun.installer.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_time
            mock_dt.fromtimestamp.side_effect = datetime.fromtimestamp
            res = installer.install_from_directory(
                src,
                version="1.0.0",
                home=home,
                bin_dir=bin_dir,
                core_only=True,
                keep_releases=2,
            )
        ids.append(res["release_id"])

    assert len(set(ids)) == 4
    assert ids[1].endswith("-2")
    assert ids[2].endswith("-3")
    assert ids[3].endswith("-4")
    listed = installer.list_releases(home)
    assert [r["release_id"] for r in listed["releases"]] == [ids[3], ids[2]]
    assert listed["current"] == ids[3]


def test_installer_english_locale_has_no_chinese(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import re

    cjk_re = re.compile(r"[\u4e00-\u9fff]")

    def assert_no_cjk(text: str) -> None:
        assert cjk_re.search(text) is None, f"Unexpected CJK in English output: {text!r}"

    src = _make_fake_source(tmp_path / "src", version="5.0.0")
    home = tmp_path / "en-home"
    bin_dir = tmp_path / "en-bin"
    target_home = tmp_path / "en-user"
    target_home.mkdir()

    # Seed an active live run manifest to exercise warning path.
    manifest = home / "runs" / "run-live" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps({"run_id": "run-live", "origin": "cursor", "status": "running", "pid": os.getpid()}),
        encoding="utf-8",
    )

    with use_lang("en"):
        # SHA256 errors
        sample = tmp_path / "sample.tar.gz"
        sample.write_bytes(b"abc")
        with pytest.raises(installer.InstallerError) as exc_sha:
            installer.verify_sha256(sample, "0" * 64)
        assert "SHA256 verification failed" in str(exc_sha.value)
        assert_no_cjk(str(exc_sha.value))

        with pytest.raises(installer.InstallerError) as exc_fmt:
            installer.verify_sha256(sample, "bad")
        assert_no_cjk(str(exc_fmt.value))

        # Archive traversal error
        escape_zip = tmp_path / "slip.zip"
        with zipfile.ZipFile(escape_zip, "w") as zf:
            zf.writestr("../evil.txt", "x")
        with pytest.raises(installer.InstallerError) as exc_zip:
            installer.extract_release_archive(escape_zip, tmp_path / "out")
        assert "path traversal" in str(exc_zip.value)
        assert_no_cjk(str(exc_zip.value))

        # Interactive install prompts
        asked: list[str] = []

        def fake_prompt(question: str, default: bool) -> bool:
            asked.append(question)
            return False

        with patch("castrun.installer.is_interactive_session", return_value=True):
            res = installer.install_release(
                source_dir=src,
                home=home,
                bin_dir=bin_dir,
                core_only=True,
                target_home=target_home,
                prompt_fn=fake_prompt,
            )
        assert len(asked) == 3
        for q in asked:
            assert_no_cjk(q)
        for w in res["warnings"]:
            assert_no_cjk(w)

        # sync_skills messages
        sync_res = installer.sync_skills(
            src / "skills" / "castrun",
            target_home=target_home,
            dry_run=True,
        )
        for row in sync_res["clients"]:
            assert_no_cjk(row["message"])

        # CLI rollback error & uninstall dry-run text output
        rc_rb = installer.main(["rollback", "--home", str(home)])
        assert rc_rb == 1
        err_rb = capsys.readouterr().err
        assert "Error:" in err_rb
        assert_no_cjk(err_rb)

        rc_un = installer.main(["uninstall", "--home", str(home), "--bin-dir", str(bin_dir), "--dry-run"])
        assert rc_un == 0
        out_un = capsys.readouterr().out
        assert "Remove:" in out_un
        assert_no_cjk(out_un)

        # Help text
        help_text = installer._build_parser().format_help()
        assert_no_cjk(help_text)

        # IDE error message
        with patch("castrun.installer._resolve_ide_cli", return_value=None):
            with pytest.raises(installer.InstallerError) as exc_ide:
                installer.install_ide_extension("antigravity", release_dir=Path(res["release_dir"]))
        assert_no_cjk(str(exc_ide.value))
