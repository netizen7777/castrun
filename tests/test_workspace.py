"""Tests for JSONC parsing, .code-workspace resolution, and 5-level track priority."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from castrun.config import DEFAULT_CONFIG, strip_jsonc
from castrun.models import TaskSpec
from castrun.workspace import (
    parse_code_workspace,
    resolve_target,
    resolve_track,
    select_task_repos,
)


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


class TestWorkspaceAndTrack(unittest.TestCase):
    def test_strip_jsonc_preserves_urls_inside_strings(self) -> None:
        raw = """
        {
          // line comment
          "url": "https://api2.cursor.sh/v1", /* block comment */
          "items": [1, 2,],
        }
        """
        parsed = json.loads(strip_jsonc(raw))
        self.assertEqual(parsed["url"], "https://api2.cursor.sh/v1")
        self.assertEqual(parsed["items"], [1, 2])

    def test_parse_code_workspace_with_relative_sibling_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app_dir = root / "org" / "portal"
            shared_repo = root / "org" / "shared" / "shared-agent-ui"
            main_repo = app_dir / "portal-screen"
            _init_git_repo(main_repo)
            _init_git_repo(shared_repo)

            ws_file = app_dir / "sample.code-workspace"
            ws_file.write_text(
                """
                {
                  // workspace comment
                  "folders": [
                    { "path": "portal-screen" },
                    { "path": "../shared/shared-agent-ui", },
                  ],
                }
                """,
                encoding="utf-8",
            )

            ws = parse_code_workspace(ws_file, alias="sample", track="restricted")
            self.assertEqual(ws.alias, "sample")
            self.assertEqual([r.name for r in ws.repos], ["portal-screen", "shared-agent-ui"])
            self.assertEqual(ws.repos[1].path, str(shared_repo))
            self.assertTrue(ws.repos[0].is_git)
            self.assertTrue(ws.repos[1].is_git)

            write_repos, read_repos = select_task_repos(ws, ["portal-screen"], [])
            self.assertEqual([r.name for r in write_repos], ["portal-screen"])
            self.assertEqual([r.name for r in read_repos], ["shared-agent-ui"])

    def test_five_level_track_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            team_repo = root / "Work" / "team" / "demo-repo"
            proj_repo = root / "Projects" / "my-tool"
            other_repo = root / "Other" / "misc"
            _init_git_repo(team_repo)
            _init_git_repo(proj_repo)
            _init_git_repo(other_repo)

            ws_file = root / "ws.code-workspace"
            ws_file.write_text(
                json.dumps({"folders": [{"path": str(team_repo)}]}),
                encoding="utf-8",
            )

            cfg = {
                **DEFAULT_CONFIG,
                "default_track": "default",
                "workspaces": {
                    "ws-registered": {"path": str(ws_file), "track": "restricted"},
                },
                "path_rules": [
                    {"match": f"{root}/Work/team/**", "track": "restricted"},
                    {"match": f"{root}/Projects/**", "track": "default"},
                ],
            }

            ws_reg = resolve_target("ws-registered", cfg)
            # 1. Explicit task.track wins over everything
            t1 = TaskSpec(id="t1", prompt="x", workspace="ws-registered", track="hard")
            track, _ = resolve_track(t1, ws_reg, ws_reg.repos, cfg)
            self.assertEqual(track, "hard")

            # 2. Per-repo .castrun.json beats workspace & path_rules
            (team_repo / ".castrun.json").write_text(
                json.dumps({"track": "hard"}), encoding="utf-8"
            )
            t2 = TaskSpec(id="t2", prompt="x", workspace="ws-registered")
            track, _ = resolve_track(t2, ws_reg, ws_reg.repos, cfg)
            self.assertEqual(track, "hard")
            (team_repo / ".castrun.json").unlink()

            # 3. Registered workspace track
            track, _ = resolve_track(t2, ws_reg, ws_reg.repos, cfg)
            self.assertEqual(track, "restricted")

            # 4. Path rules for unregistered directory
            ws_team = resolve_target(str(team_repo), cfg)
            track, _ = resolve_track(
                TaskSpec(id="t3", prompt="x", workspace=str(team_repo)),
                ws_team,
                ws_team.repos,
                cfg,
            )
            self.assertEqual(track, "restricted")

            # 5. Default track fallback
            ws_other = resolve_target(str(other_repo), cfg)
            track, _ = resolve_track(
                TaskSpec(id="t4", prompt="x", workspace=str(other_repo)),
                ws_other,
                ws_other.repos,
                cfg,
            )
            self.assertEqual(track, "default")


if __name__ == "__main__":
    unittest.main()
