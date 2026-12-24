"""Tests for loading user-local custom BaseRunner plugins from <home>/runners/."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from castrun.registry import load_agents_registry
from castrun.runners import get_runner
from castrun.runners.base import BaseRunner


_PLUGIN_CODE = '''from castrun.runners.base import BaseRunner, ParsedEvent, RunContext


class EchoPluginRunner(BaseRunner):
    worker_name = "echo-plugin"

    def build_command(self, ctx: RunContext, resume_session_id: str | None = None) -> list[str]:
        return ["echo", ctx.prompt]

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        return ParsedEvent(text_delta=raw_line)
'''


class CustomRunnerPluginTests(unittest.TestCase):
    def test_auto_discovers_runner_from_home_runners_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            runners_dir = home / "runners"
            runners_dir.mkdir(parents=True)
            (runners_dir / "echo-plugin.py").write_text(_PLUGIN_CODE, encoding="utf-8")

            runner = get_runner("echo-plugin", home_override=home)
            self.assertIsInstance(runner, BaseRunner)
            self.assertEqual(runner.worker_name, "echo-plugin")

    def test_loads_explicit_runner_spec_from_agents_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            custom_dir = home / "custom"
            custom_dir.mkdir(parents=True)
            plugin_file = custom_dir / "my_adapter.py"
            plugin_file.write_text(_PLUGIN_CODE, encoding="utf-8")

            (home / "agents.json").write_text(
                json.dumps(
                    {
                        "my-custom": {
                            "name": "My Custom",
                            "transport": "plugin",
                            "binary": "echo",
                            "runner": f"{plugin_file}:EchoPluginRunner",
                        }
                    }
                ),
                encoding="utf-8",
            )

            reg = load_agents_registry(home_override=home)
            self.assertIn("my-custom", reg)
            self.assertEqual(reg["my-custom"].runner, f"{plugin_file}:EchoPluginRunner")

            runner = get_runner("my-custom", home_override=home)
            self.assertIsInstance(runner, BaseRunner)
            self.assertEqual(runner.worker_name, "echo-plugin")

    def test_rejects_path_traversal_worker_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "escape.py").write_text(_PLUGIN_CODE, encoding="utf-8")
            (home / "runners").mkdir()
            with self.assertRaises(ValueError):
                get_runner("../escape", home_override=home)

    def test_missing_explicit_runner_file_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "agents.json").write_text(
                json.dumps(
                    {
                        "broken": {
                            "name": "Broken",
                            "transport": "plugin",
                            "binary": "echo",
                            "runner": "does_not_exist.py",
                        }
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                get_runner("broken", home_override=home)


if __name__ == "__main__":
    unittest.main()
