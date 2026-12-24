"""Tests for castrun.agents.json, registry.py, and CLI discover/workers."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import time
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from castrun.cli import main as cli_main
from castrun.config import DEFAULT_CONFIG
from castrun.models import QuotaSnapshot
from castrun.quota import is_worker_binary_available
from castrun.registry import (
    AgentEntry,
    discover_agents,
    is_agent_installed,
    load_agents_registry,
    resolve_binary,
)

EXPECTED_CLI_WORKERS = {"antigravity", "cursor", "claude", "codex"}
EXPECTED_ACP_WORKERS = {
    "codebuddy",
    "gemini-cli",
    "grok",
    "opencode",
    "hermes",
    "pi",
    "dsh",
    "qwen",
    "kimi",
    "minimax",
}


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class TestRegistryAndDiscover(unittest.TestCase):
    def test_builtin_agents_json_contains_14_tools_and_19_codebuddy_strip_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = load_agents_registry(home_override=tmp)

        self.assertEqual(len(registry), 14)
        self.assertEqual(set(registry.keys()), EXPECTED_CLI_WORKERS | EXPECTED_ACP_WORKERS)

        for wid in EXPECTED_CLI_WORKERS:
            self.assertEqual(registry[wid].transport, "cli", msg=wid)
        for wid in EXPECTED_ACP_WORKERS:
            self.assertEqual(registry[wid].transport, "acp", msg=wid)

        self.assertEqual(registry["antigravity"].binary, "agy")
        self.assertEqual(registry["cursor"].binary, "agent")
        self.assertEqual(registry["claude"].binary, "claude")
        self.assertEqual(registry["codex"].binary, "codex")
        self.assertEqual(registry["codebuddy"].command, ["codebuddy", "--acp"])
        self.assertEqual(registry["gemini-cli"].command, ["gemini", "--acp"])
        self.assertEqual(registry["grok"].command, ["grok", "agent", "stdio"])
        self.assertEqual(registry["opencode"].command, ["opencode", "acp"])
        self.assertEqual(registry["hermes"].command, ["hermes", "acp"])
        self.assertEqual(registry["pi"].command, ["pi-acp"])
        self.assertEqual(registry["dsh"].command, ["dsh", "--profile", "acp"])
        self.assertEqual(registry["qwen"].command, ["qwen", "--acp"])
        self.assertEqual(registry["kimi"].command, ["kimi", "acp"])
        self.assertEqual(registry["minimax"].command, ["mcode", "acp"])

        cb = registry["codebuddy"]
        self.assertIsInstance(cb, AgentEntry)
        self.assertEqual(len(cb.strip_env), 19)
        self.assertTrue(
            {
                "CODEBUDDY_SESSION_ID",
                "CODEBUDDY_JOB_ID",
                "CODEBUDDY_ENTRYPOINT",
                "CODEBUDDY_RUNTIME_INSTANCE_ID",
            }.issubset(set(cb.strip_env))
        )

    def test_user_agents_json_shallow_override_and_custom_acp_addition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            user_agents = {
                "kimi": {
                    "login": "kimi auth --custom",
                    "extra_paths": ["/opt/kimi/bin"],
                },
                "my-acp": {
                    "name": "My Custom ACP",
                    "transport": "acp",
                    "command": ["my-acp-bin", "--acp"],
                    "binary": "my-acp-bin",
                    "login": "my-acp-bin login",
                    "default_tracks": ["default"],
                },
            }
            (home / "agents.json").write_text(
                json.dumps(user_agents, ensure_ascii=False),
                encoding="utf-8",
            )
            registry = load_agents_registry(home_override=home)

        self.assertEqual(len(registry), 15)
        self.assertEqual(registry["kimi"].command, ["kimi", "acp"])
        self.assertEqual(registry["kimi"].transport, "acp")
        self.assertEqual(registry["kimi"].login, "kimi auth --custom")
        self.assertEqual(registry["kimi"].extra_paths, ["/opt/kimi/bin"])

        custom = registry["my-acp"]
        self.assertEqual(custom.name, "My Custom ACP")
        self.assertEqual(custom.transport, "acp")
        self.assertEqual(custom.command, ["my-acp-bin", "--acp"])
        self.assertEqual(custom.binary, "my-acp-bin")
        self.assertEqual(custom.default_tracks, ["default"])

    def test_resolve_binary_checks_path_glob_extra_paths_and_executable_bit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "path_bin"
            non_exec = bin_dir / "tool-nonexec"
            non_exec.parent.mkdir(parents=True, exist_ok=True)
            non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
            non_exec.chmod(0o644)

            exec_path = _make_executable(bin_dir / "tool-exec")
            glob_exec = _make_executable(root / "nvm" / "v22" / "bin" / "node-acp")
            extra_exec = _make_executable(root / "extra" / "custom-agent")

            with patch(
                "castrun.registry.COMMON_BINARY_DIRS",
                (str(root / "nvm" / "*" / "bin"),),
            ):
                self.assertIsNone(resolve_binary("tool-nonexec", env_path=str(bin_dir)))
                self.assertEqual(
                    resolve_binary("tool-exec", env_path=str(bin_dir)),
                    str(exec_path),
                )
                self.assertEqual(
                    resolve_binary("node-acp", env_path=""),
                    str(glob_exec),
                )
                self.assertEqual(
                    resolve_binary("custom-agent", extra_paths=[str(root / "extra")], env_path=""),
                    str(extra_exec),
                )
                self.assertIsNone(resolve_binary("definitely-missing-xyz", env_path=""))

    def test_discover_agents_fast_zero_spawn_and_reports_binaries_and_cooldowns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            tmp_bin = root / "bin"
            home.mkdir(parents=True, exist_ok=True)
            cb_bin = _make_executable(tmp_bin / "codebuddy")
            my_bin = _make_executable(tmp_bin / "my-acp-bin")

            (home / "agents.json").write_text(
                json.dumps(
                    {
                        "my-acp": {
                            "name": "My ACP",
                            "transport": "acp",
                            "command": ["my-acp-bin", "--acp"],
                            "binary": "my-acp-bin",
                            "login": "my-acp-bin login",
                            "default_tracks": ["default"],
                        },
                        "missing-acp": {
                            "name": "Missing ACP",
                            "transport": "acp",
                            "command": ["definitely-absent-binary-999", "--acp"],
                            "binary": "definitely-absent-binary-999",
                            "login": "missing login",
                            "default_tracks": ["default"],
                        },
                    }
                ),
                encoding="utf-8",
            )

            now = time.time()
            quota = QuotaSnapshot(
                cooldowns={
                    "codebuddy": {
                        "worker": "codebuddy",
                        "pool": None,
                        "until": now + 125.0,
                        "reason": "429 rate limit",
                    },
                    "my-acp": {
                        "worker": "my-acp",
                        "pool": None,
                        "until": now - 10.0,
                        "reason": "expired",
                    },
                }
            )

            with (
                patch("castrun.registry.COMMON_BINARY_DIRS", ()),
                patch("subprocess.Popen", side_effect=AssertionError("must not spawn subprocess")),
                patch("subprocess.run", side_effect=AssertionError("must not spawn subprocess")),
            ):
                t0 = time.monotonic()
                rows = discover_agents(
                    home_override=home,
                    config=DEFAULT_CONFIG,
                    quota=quota,
                    env_path=str(tmp_bin),
                )
                elapsed = time.monotonic() - t0

                self.assertTrue(is_agent_installed("codebuddy", home_override=home, env_path=str(tmp_bin)))
                self.assertFalse(is_agent_installed("missing-acp", home_override=home, env_path=str(tmp_bin)))

        self.assertLess(elapsed, 1.0)
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(len(by_id), 16)

        cb_row = by_id["codebuddy"]
        self.assertTrue(cb_row["installed"])
        self.assertEqual(cb_row["binary_path"], str(cb_bin))
        self.assertEqual(cb_row["transport"], "acp")
        self.assertEqual(cb_row["tracks"], ["default"])
        self.assertGreater(cb_row["cooldown_remaining_seconds"], 0)
        self.assertLessEqual(cb_row["cooldown_remaining_seconds"], 130)
        self.assertIn("429", cb_row["cooldown_reason"])
        self.assertEqual(cb_row["login"], "codebuddy login")

        my_row = by_id["my-acp"]
        self.assertTrue(my_row["installed"])
        self.assertEqual(my_row["binary_path"], str(my_bin))
        self.assertEqual(my_row["cooldown_remaining_seconds"], 0)
        self.assertIsNone(my_row["cooldown_reason"])

        missing_row = by_id["missing-acp"]
        self.assertFalse(missing_row["installed"])
        self.assertIsNone(missing_row["binary_path"])

    def test_quota_is_worker_binary_available_preserves_gemini_and_queries_registry(self) -> None:
        with patch("castrun.quota.shutil.which", return_value="/usr/local/bin/gemini") as mock_which:
            self.assertTrue(is_worker_binary_available("gemini-cli"))
            mock_which.assert_called_with("gemini")
        with patch("castrun.quota.shutil.which", return_value=None):
            self.assertFalse(is_worker_binary_available("gemini-cli"))

        self.assertTrue(is_worker_binary_available("antigravity"))
        self.assertTrue(is_worker_binary_available("cursor"))
        self.assertTrue(is_worker_binary_available("codebuddy"))

        with patch("castrun.registry.is_agent_installed", return_value=False) as mock_inst:
            self.assertFalse(is_worker_binary_available("kimi"))
            mock_inst.assert_called_with("kimi")

    def test_cli_discover_and_workers_json_and_table_and_subagent_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            tmp_bin = root / "bin"
            home.mkdir(parents=True, exist_ok=True)
            _make_executable(tmp_bin / "codebuddy")
            _make_executable(tmp_bin / "kimi")

            env_updates = {
                "CASTRUN_HOME": str(home),
                "HOME": str(home),
                "PATH": str(tmp_bin),
                "CASTRUN_SUBAGENT": "1",
            }
            with (
                patch.dict(os.environ, env_updates, clear=False),
                patch("castrun.registry.COMMON_BINARY_DIRS", ()),
                patch("subprocess.Popen", side_effect=AssertionError("must not spawn subprocess")),
                patch("subprocess.run", side_effect=AssertionError("must not spawn subprocess")),
            ):
                out_disc = io.StringIO()
                with redirect_stdout(out_disc):
                    rc_disc = cli_main(["discover", "--json"])
                self.assertEqual(rc_disc, 0)
                disc_data = json.loads(out_disc.getvalue())
                self.assertEqual([item["id"] for item in disc_data], ["codebuddy", "kimi"])
                self.assertTrue(all(item["installed"] for item in disc_data))

                out_workers = io.StringIO()
                with redirect_stdout(out_workers):
                    rc_workers = cli_main(["workers", "--json"])
                self.assertEqual(rc_workers, 0)
                self.assertEqual(json.loads(out_workers.getvalue()), disc_data)

                out_all = io.StringIO()
                with redirect_stdout(out_all):
                    rc_all = cli_main(["discover", "--all", "--json"])
                self.assertEqual(rc_all, 0)
                self.assertEqual(len(json.loads(out_all.getvalue())), 14)

                out_table = io.StringIO()
                with redirect_stdout(out_table):
                    rc_table = cli_main(["discover"])
                self.assertEqual(rc_table, 0)
                table_text = out_table.getvalue()
                self.assertIn("codebuddy", table_text)
                self.assertIn("kimi", table_text)
                self.assertIn("acp", table_text)
                self.assertIn("codebuddy login", table_text)

    def test_pyproject_includes_agents_json_and_scenes_package_data(self) -> None:
        pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
        parsed = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        pkg_data = parsed["tool"]["setuptools"]["package-data"]["castrun"]
        self.assertEqual(
            pkg_data,
            [
                "rules/*.md",
                "scenes/*.md",
                "agents.json",
                "ui/monitor.html",
                "ui/mermaid.js",
                "ui/katex.js",
                "locales/*.json",
            ],
        )


if __name__ == "__main__":
    unittest.main()
