"""End-to-end sandbox tests for `castrun self`, `install.sh`, and `install.ps1`."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import (
    _RECURSION_BLOCKED_COMMANDS,
    _SELF_BLOCKED_COMMANDS,
    SUBAGENT_BLOCK_EXIT_CODE,
    main as cli_main,
)
from castrun.config import init_default_config
from castrun.installer import install_from_directory

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_sandbox_source(dest_dir: Path, *, version: str, include_real_ui: bool = False) -> Path:
    """Create a self-contained source tree in *dest_dir* for sandbox installs."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if include_real_ui:
        shutil.copytree(
            REPO_ROOT / "castrun",
            dest_dir / "castrun",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
        if (REPO_ROOT / "skills").is_dir():
            shutil.copytree(
                REPO_ROOT / "skills",
                dest_dir / "skills",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
        if (REPO_ROOT / "pyproject.toml").is_file():
            shutil.copy2(REPO_ROOT / "pyproject.toml", dest_dir / "pyproject.toml")
        if (REPO_ROOT / "install.sh").is_file():
            shutil.copy2(REPO_ROOT / "install.sh", dest_dir / "install.sh")
            os.chmod(dest_dir / "install.sh", 0o755)
    else:
        pkg = dest_dir / "castrun"
        (pkg / "ui").mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
        (pkg / "ui" / "monitor.html").write_text(
            f"<!doctype html><html><body><h1>Monitor {version}</h1></body></html>\n",
            encoding="utf-8",
        )
        skill_dir = dest_dir / "skills" / "castrun"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(f"# castrun skill {version}\n", encoding="utf-8")

    (dest_dir / "RELEASE_METADATA.json").write_text(
        json.dumps({"version": version}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return dest_dir


def _pack_tar_gz(src_dir: Path, archive_path: Path, *, top_dir_name: str = "castrun") -> Path:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "w:gz") as tf:
        tf.add(src_dir, arcname=top_dir_name)
    return archive_path


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class TestSelfCliCommands(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ad-self-cli-")
        self.root = Path(self._tmp.name).resolve()
        self.home_dir = self.root / "ad-home"
        self.bin_dir = self.root / "ad-bin"
        self.user_home = self.root / "fake-user-home"
        self.user_home.mkdir(parents=True, exist_ok=True)
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "CASTRUN_WORKER",
                "CASTRUN_SUBAGENT",
                "CASTRUN_DEPTH",
                "CASTRUN_WORKER_TASK_ID",
            }
        }
        clean_env["CASTRUN_HOME"] = str(self.home_dir)
        clean_env["CASTRUN_BIN_DIR"] = str(self.bin_dir)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = cli_main(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_worker_and_subagent_recursion_guard_blocks_self_commands(self) -> None:
        self.assertEqual(SUBAGENT_BLOCK_EXIT_CODE, 5)
        self.assertEqual(
            _RECURSION_BLOCKED_COMMANDS,
            frozenset({"run", "cast", "scout", "plan", "resume", "resume-run", "verify", "reply"}),
        )
        self.assertIn("self", _SELF_BLOCKED_COMMANDS)

        blocked_argvs = [
            ["self", "update", "--core-only"],
            ["self", "list"],
            ["self", "rollback"],
            ["self", "sync-skills", "--dry-run"],
            ["self", "install-ide", "--target", "cursor"],
            ["self", "uninstall", "--dry-run"],
        ]
        for guard_env in (
            {"CASTRUN_WORKER": "1", "CASTRUN_WORKER_TASK_ID": "t-self-1"},
            {"CASTRUN_SUBAGENT": "1", "CASTRUN_WORKER_TASK_ID": "t-self-2"},
        ):
            with patch.dict(os.environ, guard_env, clear=False):
                for argv in blocked_argvs:
                    rc, _, err = self._run_cli(argv)
                    self.assertEqual(rc, 5, msg=f"env={guard_env}, argv={argv}")
                    self.assertIn("Worker", err)
                    self.assertIn("castrun self", err)

    def test_self_list_rollback_and_update_from_archive(self) -> None:
        src1 = _build_sandbox_source(self.root / "src-v1", version="v0.1.0")
        src2 = _build_sandbox_source(self.root / "src-v2", version="v0.2.0")
        r1 = install_from_directory(src1, version="v0.1.0", home=self.home_dir, bin_dir=self.bin_dir, core_only=True)
        r2 = install_from_directory(src2, version="v0.2.0", home=self.home_dir, bin_dir=self.bin_dir, core_only=True)

        # self list --json
        rc, out, err = self._run_cli(["self", "list", "--json"])
        self.assertEqual(rc, 0, msg=err)
        listed = json.loads(out)
        self.assertEqual(listed["current"], r2["release_id"])
        self.assertEqual(len(listed["releases"]), 2)
        self.assertTrue(listed["releases"][0]["is_current"])

        # self list text output
        rc_txt, out_txt, err_txt = self._run_cli(["self", "list"])
        self.assertEqual(rc_txt, 0, msg=err_txt)
        self.assertIn(r2["release_id"], out_txt)

        # self rollback (auto previous -> v0.1.0)
        rc_rb, out_rb, err_rb = self._run_cli(["self", "rollback", "--json"])
        self.assertEqual(rc_rb, 0, msg=err_rb)
        rb_data = json.loads(out_rb)
        self.assertTrue(rb_data["changed"])
        self.assertEqual(rb_data["previous"], r2["release_id"])
        self.assertEqual(rb_data["current"], r1["release_id"])

        # self rollback explicit release_id -> v0.2.0
        rc_rb2, out_rb2, err_rb2 = self._run_cli(["self", "rollback", r2["release_id"], "--json"])
        self.assertEqual(rc_rb2, 0, msg=err_rb2)
        rb2_data = json.loads(out_rb2)
        self.assertEqual(rb2_data["current"], r2["release_id"])

        # self rollback nonexistent -> exit 1 + Chinese error
        rc_bad, _, err_bad = self._run_cli(["self", "rollback", "v9.9.9-missing"])
        self.assertEqual(rc_bad, 1)
        self.assertIn("错误:", err_bad)

        # self update --archive --core-only --json
        src3 = _build_sandbox_source(self.root / "src-v3", version="v0.3.0")
        archive3 = _pack_tar_gz(src3, self.root / "castrun-v0.3.0.tar.gz")
        rc_up, out_up, err_up = self._run_cli(
            [
                "self",
                "update",
                "--archive",
                str(archive3),
                "--version",
                "v0.3.0",
                "--core-only",
                "--no-modify-path",
                "--json",
            ]
        )
        self.assertEqual(rc_up, 0, msg=err_up)
        up_data = json.loads(out_up)
        self.assertEqual(up_data["version"], "v0.3.0")
        self.assertTrue(up_data["core_only"])

        rc_l3, out_l3, _ = self._run_cli(["self", "list", "--json"])
        self.assertEqual(rc_l3, 0)
        self.assertEqual(len(json.loads(out_l3)["releases"]), 3)

    def test_self_sync_skills_dry_run_in_sandbox(self) -> None:
        src = _build_sandbox_source(self.root / "src-skill", version="v0.1.0")
        install_from_directory(src, version="v0.1.0", home=self.home_dir, bin_dir=self.bin_dir, core_only=True)

        rc, out, err = self._run_cli(
            [
                "self",
                "sync-skills",
                "--home",
                str(self.user_home),
                "--clients",
                "cursor,claude",
                "--dry-run",
                "--json",
            ]
        )
        self.assertEqual(rc, 0, msg=err)
        data = json.loads(out)
        self.assertTrue(data["dry_run"])
        self.assertEqual(Path(data["target_home"]).resolve(), self.user_home)
        clients = [row["client"] for row in data["clients"]]
        self.assertEqual(clients, ["cursor", "claude"])
        self.assertFalse((self.user_home / ".agents" / "skills" / "castrun").exists())
        self.assertFalse((self.user_home / ".cursor" / "skills" / "castrun").exists())

    def test_self_install_ide_error_and_mocked_success(self) -> None:
        rc_bad, _, err_bad = self._run_cli(["self", "install-ide", "--target", "unknown-ide"])
        self.assertEqual(rc_bad, 1)
        self.assertIn("错误:", err_bad)

        fake_vsix = self.root / "castrun-0.1.0.vsix"
        fake_vsix.write_bytes(b"PK\x03\x04fake-vsix")
        fake_proc = subprocess.CompletedProcess(
            args=["cursor", "--install-extension", str(fake_vsix), "--force"],
            returncode=0,
            stdout="ok\n",
            stderr="",
        )
        with (
            patch("castrun.installer._resolve_ide_cli", return_value="/mock/bin/cursor"),
            patch("castrun.installer.subprocess.run", return_value=fake_proc) as mock_run,
        ):
            rc_ok, out_ok, err_ok = self._run_cli(
                ["self", "install-ide", "--target", "cursor", "--vsix", str(fake_vsix), "--json"]
            )
        self.assertEqual(rc_ok, 0, msg=err_ok)
        data = json.loads(out_ok)
        self.assertEqual(data["target"], "cursor")
        self.assertEqual(len(data["installed"]), 1)
        self.assertEqual(data["installed"][0]["ide"], "cursor")
        called_cmds = [call.args[0] for call in mock_run.call_args_list]
        self.assertEqual(
            called_cmds,
            [
                ["/mock/bin/cursor", "--list-extensions"],
                ["/mock/bin/cursor", "--install-extension", str(fake_vsix.resolve()), "--force"],
            ],
        )

    def test_self_uninstall_dry_run_noninteractive_guard_and_confirm(self) -> None:
        src = _build_sandbox_source(self.root / "src-uninst", version="v0.1.0")
        install_from_directory(src, version="v0.1.0", home=self.home_dir, bin_dir=self.bin_dir, core_only=True)
        init_default_config(force=True, home_override=self.home_dir)

        # --dry-run succeeds and touches nothing
        rc_dry, out_dry, err_dry = self._run_cli(["self", "uninstall", "--dry-run", "--json"])
        self.assertEqual(rc_dry, 0, msg=err_dry)
        dry_data = json.loads(out_dry)
        self.assertTrue(dry_data["dry_run"])
        self.assertTrue(dry_data["planned_removals"])
        self.assertTrue((self.home_dir / "runtime").is_dir())

        # Non-interactive without --yes / --dry-run must refuse with exit 1
        with patch("castrun.cli._is_interactive_tty", return_value=False):
            rc_refuse, _, err_refuse = self._run_cli(["self", "uninstall"])
        self.assertEqual(rc_refuse, 1)
        self.assertIn("--yes", err_refuse)
        self.assertIn("--dry-run", err_refuse)
        self.assertTrue((self.home_dir / "runtime").is_dir())

        # Interactive decline cancels uninstall
        with (
            patch("castrun.cli._is_interactive_tty", return_value=True),
            patch("builtins.input", return_value="n"),
        ):
            rc_cancel, out_cancel, _ = self._run_cli(["self", "uninstall"])
        self.assertEqual(rc_cancel, 1)
        self.assertIn("取消", out_cancel)
        self.assertTrue((self.home_dir / "runtime").is_dir())

        # --yes removes runtime & entrypoint while preserving config.json
        rc_yes, out_yes, err_yes = self._run_cli(["self", "uninstall", "--yes", "--json"])
        self.assertEqual(rc_yes, 0, msg=err_yes)
        yes_data = json.loads(out_yes)
        self.assertFalse((self.home_dir / "runtime").exists())
        self.assertTrue((self.home_dir / "config.json").is_file())
        self.assertTrue(yes_data["preserved"])

        # --purge --yes removes the entire home_dir
        rc_purge, _, err_purge = self._run_cli(["self", "uninstall", "--purge", "--yes", "--json"])
        self.assertEqual(rc_purge, 0, msg=err_purge)
        self.assertFalse(self.home_dir.exists())


@unittest.skipIf(os.name == "nt", "install.sh targets POSIX bash shells")
class TestInstallShSandbox(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ad-install-sh-")
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_install_sh_mode_and_syntax(self) -> None:
        install_sh = REPO_ROOT / "install.sh"
        self.assertTrue(install_sh.is_file(), "install.sh must exist at repository root")
        mode = stat.S_IMODE(install_sh.stat().st_mode)
        self.assertTrue(bool(mode & stat.S_IXUSR), f"install.sh should be executable, got {oct(mode)}")

        res = subprocess.run(
            ["bash", "-n", str(install_sh)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_install_sh_from_unpacked_release_dir_and_monitor_html(self) -> None:
        unpacked = _build_sandbox_source(
            self.root / "unpacked-release",
            version="v0.9.9-test",
            include_real_ui=True,
        )
        home_dir = self.root / "home"
        bin_dir = self.root / "bin"

        env = os.environ.copy()
        env["CASTRUN_PYTHON"] = sys.executable
        env.pop("CASTRUN_HOME", None)
        env.pop("CASTRUN_BIN_DIR", None)
        env.pop("CASTRUN_APP_HTML", None)

        res = subprocess.run(
            [
                "bash",
                str(unpacked / "install.sh"),
                "--non-interactive",
                "--core-only",
                "--home",
                str(home_dir),
                "--bin-dir",
                str(bin_dir),
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=f"stdout={res.stdout}\nstderr={res.stderr}")

        cli_entry = bin_dir / "castrun"
        self.assertTrue(cli_entry.is_file(), f"CLI entrypoint missing: {cli_entry}")
        self.assertTrue(os.access(cli_entry, os.X_OK))

        ver_res = subprocess.run(
            [str(cli_entry), "--version"],
            env={**env, "CASTRUN_HOME": str(home_dir)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(ver_res.returncode, 0, msg=ver_res.stderr)
        self.assertIn("castrun", ver_res.stdout)

        # Verify load_monitor_html() from the installed runtime loads the real built HTML
        venv_py = home_dir / "runtime" / ".venv" / "bin" / "python"
        current_dir = home_dir / "runtime" / "current"
        self.assertTrue(venv_py.exists())
        self.assertTrue(current_dir.is_dir())

        probe_env = {
            "PATH": env.get("PATH", ""),
            "PYTHONSAFEPATH": "1",
            "PYTHONPATH": str(current_dir),
            "CASTRUN_HOME": str(home_dir),
        }
        probe = subprocess.run(
            [
                str(venv_py),
                "-c",
                (
                    "import json; "
                    "from castrun.mcp_server import load_monitor_html; "
                    "html = load_monitor_html(); "
                    "print(json.dumps({'len': len(html), 'has_html': '<html' in html.lower(), "
                    "'not_built': 'CastRun UI not built' in html}))"
                ),
            ],
            env=probe_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(probe.returncode, 0, msg=probe.stderr)
        info = json.loads(probe.stdout)
        self.assertFalse(info["not_built"], "Installed runtime must contain built monitor.html")
        self.assertTrue(info["has_html"])
        self.assertGreater(info["len"], 1000)

    def test_install_sh_archive_and_sha256_file_mirror(self) -> None:
        src = _build_sandbox_source(self.root / "pkg-src", version="v1.2.3", include_real_ui=True)
        tag = "v1.2.3"
        archive_name = f"castrun-{tag}.tar.gz"
        mirror_dir = self.root / "mirror" / tag
        archive_path = _pack_tar_gz(src, mirror_dir / archive_name, top_dir_name=f"castrun-{tag}")
        digest = _sha256_file(archive_path)
        (mirror_dir / "SHA256SUMS.txt").write_text(f"{digest}  {archive_name}\n", encoding="utf-8")

        # Copy install.sh alone to an isolated directory so it cannot trigger local-source mode
        isolated_script = self.root / "isolated" / "install.sh"
        isolated_script.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / "install.sh", isolated_script)
        os.chmod(isolated_script, 0o755)

        env = os.environ.copy()
        env["CASTRUN_PYTHON"] = sys.executable

        # 1) --archive mode
        home_a = self.root / "home-archive"
        bin_a = self.root / "bin-archive"
        res_a = subprocess.run(
            [
                "bash",
                str(isolated_script),
                "--archive",
                str(archive_path),
                "--non-interactive",
                "--core-only",
                "--home",
                str(home_a),
                "--bin-dir",
                str(bin_a),
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(res_a.returncode, 0, msg=f"stdout={res_a.stdout}\nstderr={res_a.stderr}")
        self.assertTrue((bin_a / "castrun").is_file())

        # 2) file:// mirror with SHA256SUMS.txt (only when curl is installed)
        if shutil.which("curl"):
            mirror_base_url = (self.root / "mirror").as_uri()
            home_m = self.root / "home-mirror"
            bin_m = self.root / "bin-mirror"
            res_m = subprocess.run(
                [
                    "bash",
                    str(isolated_script),
                    "--version",
                    tag,
                    "--release-base-url",
                    mirror_base_url,
                    "--non-interactive",
                    "--core-only",
                    "--home",
                    str(home_m),
                    "--bin-dir",
                    str(bin_m),
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res_m.returncode, 0, msg=f"stdout={res_m.stdout}\nstderr={res_m.stderr}")
            self.assertTrue((bin_m / "castrun").is_file())

            # Tampered SHA256SUMS.txt must fail verification
            (mirror_dir / "SHA256SUMS.txt").write_text(f"{'0' * 64}  {archive_name}\n", encoding="utf-8")
            res_bad = subprocess.run(
                [
                    "bash",
                    str(isolated_script),
                    "--version",
                    tag,
                    "--release-base-url",
                    mirror_base_url,
                    "--non-interactive",
                    "--core-only",
                    "--home",
                    str(self.root / "home-bad"),
                    "--bin-dir",
                    str(self.root / "bin-bad"),
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertNotEqual(res_bad.returncode, 0)
            self.assertIn("SHA256", res_bad.stderr)

    def _run_install_sh(
        self,
        args: list[str],
        *,
        env_overrides: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        for key in ("CASTRUN_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
            env.pop(key, None)
        if env_overrides:
            for key, value in env_overrides.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        return subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh"), *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_install_sh_i18n_bash32_and_key_symmetry(self) -> None:
        text = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("declare -A", text, "install.sh must remain compatible with bash 3.2")
        self.assertNotRegex(text, r"\$\{[A-Za-z_][A-Za-z0-9_]*,,\}")
        self.assertNotRegex(text, r"\$\{[A-Za-z_][A-Za-z0-9_]*\^\^\}")

        t_match = re.search(r"^t\(\)\s*\{\n(.*?)\n\}", text, flags=re.DOTALL | re.MULTILINE)
        self.assertIsNotNone(t_match, "install.sh must define t() message lookup function")
        t_body = t_match.group(1) if t_match else ""
        zh_block = re.search(r'zh-CN\)\s*case "\$key" in\n(.*?)\n\s*\*\)', t_body, flags=re.DOTALL)
        en_block = re.search(r'\*\)\s*case "\$key" in\n(.*?)\n\s*\*\)', t_body, flags=re.DOTALL)
        self.assertIsNotNone(zh_block, "install.sh t() must contain zh-CN branch")
        self.assertIsNotNone(en_block, "install.sh t() must contain en fallback branch")
        zh_keys = set(re.findall(r"^\s*([a-z0-9_.]+)\)\s+printf '%s'", zh_block.group(1), flags=re.MULTILINE))
        en_keys = set(re.findall(r"^\s*([a-z0-9_.]+)\)\s+printf '%s'", en_block.group(1), flags=re.MULTILINE))
        self.assertTrue(zh_keys, "zh-CN message table must not be empty")
        self.assertEqual(zh_keys, en_keys, f"Mismatch between zh-CN and en keys: {zh_keys ^ en_keys}")

    def test_install_sh_lang_flags_and_env_precedence(self) -> None:
        res_en = self._run_install_sh(["--lang", "en", "--help"])
        self.assertEqual(res_en.returncode, 0, msg=res_en.stderr)
        self.assertIn("Usage: install.sh [options]", res_en.stdout)
        self.assertIn("--lang <zh-CN|en>", res_en.stdout)
        self.assertIn("Show this help message", res_en.stdout)
        self.assertNotIn("用法:", res_en.stdout)

        res_en_eq = self._run_install_sh(["--lang=en", "--help"])
        self.assertEqual(res_en_eq.returncode, 0, msg=res_en_eq.stderr)
        self.assertIn("Usage: install.sh [options]", res_en_eq.stdout)

        res_help_first = self._run_install_sh(["--help", "--lang", "en"])
        self.assertEqual(res_help_first.returncode, 0, msg=res_help_first.stderr)
        self.assertIn("Usage: install.sh [options]", res_help_first.stdout)

        res_zh = self._run_install_sh(["--lang", "zh-CN", "--help"])
        self.assertEqual(res_zh.returncode, 0, msg=res_zh.stderr)
        self.assertIn("用法: install.sh [选项]", res_zh.stdout)
        self.assertIn("--lang <zh-CN|en>", res_zh.stdout)
        self.assertIn("显示此帮助信息", res_zh.stdout)
        self.assertNotIn("Usage: install.sh", res_zh.stdout)

        res_zh_tw = self._run_install_sh(["--lang", "zh_TW", "--help"])
        self.assertEqual(res_zh_tw.returncode, 0, msg=res_zh_tw.stderr)
        self.assertIn("用法: install.sh [选项]", res_zh_tw.stdout)

        res_env_en = self._run_install_sh(
            ["--help"],
            env_overrides={"CASTRUN_LANG": "en", "LC_ALL": "zh_CN.UTF-8"},
        )
        self.assertEqual(res_env_en.returncode, 0, msg=res_env_en.stderr)
        self.assertIn("Usage: install.sh [options]", res_env_en.stdout)

        res_env_zh = self._run_install_sh(
            ["--help"],
            env_overrides={"CASTRUN_LANG": "zh_CN", "LANG": "C"},
        )
        self.assertEqual(res_env_zh.returncode, 0, msg=res_env_zh.stderr)
        self.assertIn("用法: install.sh [选项]", res_env_zh.stdout)

        res_cli_overrides_env = self._run_install_sh(
            ["--lang", "zh-CN", "--help"],
            env_overrides={"CASTRUN_LANG": "en"},
        )
        self.assertEqual(res_cli_overrides_env.returncode, 0, msg=res_cli_overrides_env.stderr)
        self.assertIn("用法: install.sh [选项]", res_cli_overrides_env.stdout)

        res_c = self._run_install_sh(
            ["--help"],
            env_overrides={"LC_ALL": "C", "LANG": "C"},
        )
        self.assertEqual(res_c.returncode, 0, msg=res_c.stderr)
        self.assertIn("Usage: install.sh [options]", res_c.stdout)

        res_lc_zh = self._run_install_sh(
            ["--help"],
            env_overrides={"LC_ALL": "zh_CN.UTF-8"},
        )
        self.assertEqual(res_lc_zh.returncode, 0, msg=res_lc_zh.stderr)
        self.assertIn("用法: install.sh [选项]", res_lc_zh.stdout)

        # Invalid --lang value must fail non-zero with clear error
        res_bad_lang = self._run_install_sh(
            ["--lang", "invalid", "--help"],
            env_overrides={"LC_ALL": "C", "LANG": "C"},
        )
        self.assertNotEqual(res_bad_lang.returncode, 0)
        self.assertIn("Error:", res_bad_lang.stderr)
        self.assertIn("invalid", res_bad_lang.stderr)

        res_bad_lang_zh = self._run_install_sh(
            ["--lang", "fr", "--help"],
            env_overrides={"LC_ALL": "zh_CN.UTF-8"},
        )
        self.assertNotEqual(res_bad_lang_zh.returncode, 0)
        self.assertIn("错误:", res_bad_lang_zh.stderr)
        self.assertIn("fr", res_bad_lang_zh.stderr)

        res_missing_lang = self._run_install_sh(
            ["--lang"],
            env_overrides={"LC_ALL": "C", "LANG": "C"},
        )
        self.assertNotEqual(res_missing_lang.returncode, 0)
        self.assertIn("Error:", res_missing_lang.stderr)
        self.assertIn("--lang", res_missing_lang.stderr)

        # Localized runtime error message for missing archive
        res_missing_arch_en = self._run_install_sh(
            ["--lang", "en", "--archive", str(self.root / "missing.tar.gz")],
            env_overrides={"CASTRUN_PYTHON": sys.executable, "LC_ALL": "zh_CN.UTF-8"},
        )
        self.assertNotEqual(res_missing_arch_en.returncode, 0)
        self.assertIn("Error:", res_missing_arch_en.stderr)
        self.assertIn("Archive not found", res_missing_arch_en.stderr)

        res_missing_arch_zh = self._run_install_sh(
            ["--lang", "zh-CN", "--archive", str(self.root / "missing.tar.gz")],
            env_overrides={"CASTRUN_PYTHON": sys.executable, "LC_ALL": "C"},
        )
        self.assertNotEqual(res_missing_arch_zh.returncode, 0)
        self.assertIn("错误:", res_missing_arch_zh.stderr)
        self.assertIn("指定的压缩包不存在", res_missing_arch_zh.stderr)


class TestInstallPs1Contract(unittest.TestCase):
    def test_install_ps1_parameters_and_sha256_contract(self) -> None:
        ps1 = REPO_ROOT / "install.ps1"
        self.assertTrue(ps1.is_file(), "install.ps1 must exist at repository root")
        text = ps1.read_text(encoding="utf-8")

        required_params = [
            "$Version",
            "$Archive",
            "$ReleaseBaseUrl",
            "$Repo",
            "$CoreOnly",
            "$PipIndex",
            "$HomeDir",
            "$BinDir",
            "$NonInteractive",
            "$Yes",
            "$Init",
            "$SyncSkills",
            "$InstallIde",
            "$NoModifyPath",
            "$Lang",
        ]
        param_match = re.search(r"param\s*\((.*?)\)", text, flags=re.DOTALL)
        self.assertIsNotNone(param_match, "install.ps1 must define a param(...) block")
        param_block = param_match.group(1) if param_match else ""
        for p in required_params:
            self.assertIn(p, param_block, msg=f"Missing parameter {p} in install.ps1 param(...)")

        # Python >= 3.11 detection chain
        for token in ("CASTRUN_PYTHON", '"py"', "-3.13", "-3.12", "-3.11", "-3", '"python"', '"python3"'):
            self.assertIn(token, text, msg=f"Missing Python detection token {token}")

        # Dual-mode source & mandatory SHA256 verification + Expand-Archive + try/finally cleanup
        for token in (
            "$PSScriptRoot",
            "castrun\\__init__.py",
            "SHA256SUMS.txt",
            "Get-FileHash",
            "-Algorithm SHA256",
            "Expand-Archive",
            "finally",
            "PYTHONSAFEPATH",
            "PYTHONPATH",
            "castrun.installer",
            "$LASTEXITCODE",
        ):
            self.assertIn(token, text, msg=f"Missing required construct {token} in install.ps1")

        # Avoid PowerShell 7-only operators that break Windows PowerShell 5.1
        self.assertNotIn(" ?? ", text, "install.ps1 must remain compatible with PowerShell 5.1")

        pwsh = shutil.which("pwsh")
        if pwsh:
            ast_cmd = (
                "$tokens = $null; $errors = $null; "
                f"[System.Management.Automation.Language.Parser]::ParseFile('{ps1}', [ref]$tokens, [ref]$errors) | Out-Null; "
                "if ($errors -and $errors.Count -gt 0) { "
                "  $errors | ForEach-Object { Write-Error $_.Message }; exit 1 "
                "}"
            )
            res = subprocess.run(
                [pwsh, "-NoProfile", "-Command", ast_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=f"pwsh AST parse failed: {res.stderr}")

    def test_install_ps1_i18n_contract_and_key_symmetry(self) -> None:
        ps1 = REPO_ROOT / "install.ps1"
        text = ps1.read_text(encoding="utf-8")

        for token in (
            "[string]$Lang = \"\"",
            "$env:CASTRUN_LANG",
            "[System.Globalization.CultureInfo]::CurrentUICulture.Name",
            "$Script:Messages",
            "function Get-Msg",
        ):
            self.assertIn(token, text, msg=f"Missing i18n construct {token} in install.ps1")

        zh_section = re.search(r'"zh-CN"\s*=\s*@\{(.*?)\n    \}', text, flags=re.DOTALL)
        en_section = re.search(r'"en"\s*=\s*@\{(.*?)\n    \}', text, flags=re.DOTALL)
        self.assertIsNotNone(zh_section, 'install.ps1 must define $Script:Messages["zh-CN"]')
        self.assertIsNotNone(en_section, 'install.ps1 must define $Script:Messages["en"]')

        key_pattern = re.compile(r'^\s*"([a-z0-9_.]+)"\s*=', flags=re.MULTILINE)
        zh_keys = set(key_pattern.findall(zh_section.group(1))) if zh_section else set()
        en_keys = set(key_pattern.findall(en_section.group(1))) if en_section else set()
        self.assertTrue(zh_keys, 'install.ps1 $Script:Messages["zh-CN"] must not be empty')
        self.assertEqual(
            zh_keys,
            en_keys,
            f"install.ps1 message keys mismatch: only in zh-CN={zh_keys - en_keys}, only in en={en_keys - zh_keys}",
        )
        for required_key in (
            "usage",
            "err.prefix",
            "err.invalid_lang",
            "err.sha_mismatch",
            "progress.verifying_sha",
            "summary.done",
        ):
            self.assertIn(required_key, zh_keys, msg=f"Missing required message key {required_key}")


if __name__ == "__main__":
    unittest.main()
