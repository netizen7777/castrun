"""Tests for `castrun archive *` CLI, archived list/inspect compat, hints and engine auto-archive hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from castrun import cli
from castrun.config import clear_config_cache, get_archive_dir, get_runs_dir
from castrun.monitor_config import clear_monitor_config_cache, save_monitor_config

DAY = 86400.0
ORIGIN = "antigravity"
REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".castrun"
    home.mkdir()
    monkeypatch.setenv("CASTRUN_HOME", str(home))
    monkeypatch.delenv("CASTRUN_SUBAGENT", raising=False)
    monkeypatch.delenv("CASTRUN_WORKER", raising=False)
    clear_config_cache()
    clear_monitor_config_cache()
    save_monitor_config(
        {"retention": {"keep_recent_per_workspace": 0, "purge_after_archive_days": 1}},
        home_override=home,
    )
    clear_config_cache()
    clear_monitor_config_cache()
    yield home
    clear_config_cache()
    clear_monitor_config_cache()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_run(home: Path, run_id: str, *, age_days: float = 30.0, status: str = "completed") -> Path:
    rdir = get_runs_dir(home, origin=ORIGIN) / run_id
    (rdir / "tasks" / "t1").mkdir(parents=True, exist_ok=True)
    ts = time.time() - age_days * DAY
    ws = "/Users/demo/sample-app"
    manifest = {
        "run_id": run_id,
        "run_name": f"name-{run_id}",
        "status": status,
        "created_at": _iso(ts),
        "updated_at": _iso(ts),
        "origin": ORIGIN,
        "plan": {"run_name": f"name-{run_id}", "tasks": [{"id": "t1", "prompt": "x", "workspace": ws}]},
        "routes": [
            {
                "task_id": "t1",
                "track": "default",
                "worker": "antigravity",
                "model": "m",
                "agy_pool": None,
                "isolation": "direct",
                "reason": "t",
                "workspace_path": ws,
                "primary_repo": ws,
            }
        ],
        "results": {
            "t1": {
                "task_id": "t1",
                "status": "completed",
                "worker": "antigravity",
                "model": "m",
                "session_id": "s1",
                "worktrees": {},
                "response_summary": "done",
            }
        },
    }
    (rdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (rdir / "tasks" / "t1" / "diff.patch").write_text("diff\n", encoding="utf-8")
    for p in (rdir / "tasks" / "t1" / "diff.patch", rdir / "manifest.json", rdir / "tasks" / "t1", rdir / "tasks", rdir):
        os.utime(p, (ts, ts))
    return rdir


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    rc = cli.main(["--lang", "en", *argv])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _archive(capsys: pytest.CaptureFixture[str], run_id: str) -> None:
    rc, _, _ = _run(capsys, "archive", "run", run_id, "--apply", "--origin", ORIGIN)
    assert rc == 0


# ---------------------------------------------------------------------------
# archive scan / run
# ---------------------------------------------------------------------------


def test_scan_text_and_json(_home: Path, capsys) -> None:
    _make_run(_home, "run-old")
    _make_run(_home, "run-active", status="running")

    rc, out, _ = _run(capsys, "archive", "scan", "--origin", ORIGIN)
    assert rc == 0
    assert "Archive candidates (1)" in out
    assert "run-old" in out
    assert "Blocked items (1)" in out
    assert "run is still active" in out
    assert "Estimated reclaimable space" in out
    assert (get_runs_dir(_home, origin=ORIGIN) / "run-old").is_dir()  # read-only

    rc, out, _ = _run(capsys, "archive", "scan", "--origin", ORIGIN, "--json")
    assert rc == 0
    data = json.loads(out)
    bucket = data["origins"][ORIGIN]
    assert [i["id"] for i in bucket["candidates"]] == ["run-old"]
    assert bucket["blocked"][0]["blocked_reasons"] == ["active_status"]
    assert data["total_reclaimable_bytes"] > 0


def test_scan_all_origins_and_workspace_filter(_home: Path, capsys) -> None:
    _make_run(_home, "run-old")
    rc, out, _ = _run(capsys, "archive", "scan", "--all-origins", "--json")
    assert rc == 0
    assert ORIGIN in json.loads(out)["origins"]

    rc, out, _ = _run(capsys, "archive", "scan", "--origin", ORIGIN, "--workspace", "no-such-ws", "--json")
    assert json.loads(out)["origins"][ORIGIN]["candidates"] == []


def test_scan_include_repo_requires_workspace(_home: Path, capsys) -> None:
    rc, _, err = _run(capsys, "archive", "scan", "--origin", ORIGIN, "--include-repo")
    assert rc == 2
    assert "--workspace" in err


def test_run_dry_run_then_apply_and_json(_home: Path, capsys) -> None:
    rdir = _make_run(_home, "run-old")

    rc, out, _ = _run(capsys, "archive", "run", "--origin", ORIGIN)
    assert rc == 0
    assert "dry-run" in out and "Would archive (1)" in out
    assert rdir.is_dir()

    rc, out, _ = _run(capsys, "archive", "run", "--origin", ORIGIN, "--apply", "--json")
    assert rc == 0
    data = json.loads(out)["origins"][ORIGIN]
    assert data["dry_run"] is False
    assert [i["item_id"] for i in data["archived"]] == ["run-old"] or data["archived"][0]["id"] == "run-old"
    assert not rdir.exists()


def test_run_explicit_id_still_blocked_when_active(_home: Path, capsys) -> None:
    rdir = _make_run(_home, "run-live", status="running")
    rc, out, _ = _run(capsys, "archive", "run", "run-live", "--apply", "--origin", ORIGIN)
    assert rc == 0
    assert "run is still active" in out
    assert rdir.is_dir()


# ---------------------------------------------------------------------------
# archive list / restore / pin / purge
# ---------------------------------------------------------------------------


def test_list_restore_roundtrip(_home: Path, capsys) -> None:
    rdir = _make_run(_home, "run-old")
    _archive(capsys, "run-old")

    rc, out, _ = _run(capsys, "archive", "list", "--origin", ORIGIN)
    assert rc == 0
    assert "run-old" in out and "->" in out
    assert (get_archive_dir(_home, origin=ORIGIN) / "index.json").is_file()

    rc, out, _ = _run(capsys, "archive", "list", "--origin", ORIGIN, "--type", "plan", "--json")
    assert json.loads(out)["origins"][ORIGIN] == []

    rc, out, _ = _run(capsys, "archive", "restore", "run-old", "--origin", ORIGIN, "--json")
    assert rc == 0
    assert json.loads(out)["item_id"] == "run:run-old"
    assert (rdir / "manifest.json").is_file()
    rc, out, _ = _run(capsys, "archive", "list", "--origin", ORIGIN)
    assert "No archived items" in out


def test_restore_missing_returns_error(_home: Path, capsys) -> None:
    rc, _, err = _run(capsys, "archive", "restore", "nope", "--origin", ORIGIN)
    assert rc == 1
    assert "Error" in err


def test_pin_unpin_and_pinned_filter(_home: Path, capsys) -> None:
    _make_run(_home, "run-old")
    _archive(capsys, "run-old")

    rc, out, _ = _run(capsys, "archive", "list", "--pinned", "--origin", ORIGIN, "--json")
    assert json.loads(out)["origins"][ORIGIN] == []

    rc, out, _ = _run(capsys, "archive", "pin", "run-old", "--origin", ORIGIN)
    assert rc == 0 and "Pinned" in out
    rc, out, _ = _run(capsys, "archive", "list", "--pinned", "--origin", ORIGIN)
    assert "[PINNED]" in out and "protected by pin" in out

    rc, out, _ = _run(capsys, "archive", "unpin", "run-old", "--origin", ORIGIN, "--json")
    assert rc == 0 and json.loads(out)["pinned"] is False


def _age_archive(home: Path, item_id: str, days: float) -> None:
    idx_path = get_archive_dir(home, origin=ORIGIN) / "index.json"
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    idx["items"][f"run:{item_id}"]["archived_at"] = _iso(time.time() - days * DAY)
    idx_path.write_text(json.dumps(idx), encoding="utf-8")


def test_purge_dry_run_confirm_and_yes(_home: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    for rid in ("run-a", "run-b"):
        _make_run(_home, rid)
        _archive(capsys, rid)
        _age_archive(_home, rid, 10)

    rc, out, _ = _run(capsys, "archive", "purge", "--origin", ORIGIN)
    assert rc == 0 and "Would purge (2)" in out
    assert len(json.loads((get_archive_dir(_home, origin=ORIGIN) / "index.json").read_text())["items"]) == 2

    # non-interactive without --yes -> safe abort
    monkeypatch.setattr(cli, "_is_interactive_tty", lambda: False)
    rc, _, err = _run(capsys, "archive", "purge", "--apply", "--origin", ORIGIN)
    assert rc == 1 and "--yes" in err
    assert len(json.loads((get_archive_dir(_home, origin=ORIGIN) / "index.json").read_text())["items"]) == 2

    # interactive: decline
    monkeypatch.setattr(cli, "_is_interactive_tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    rc, out, _ = _run(capsys, "archive", "purge", "run:run-a", "--apply", "--origin", ORIGIN)
    assert rc == 1 and "Aborted" in out

    # interactive: accept
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    rc, out, _ = _run(capsys, "archive", "purge", "run:run-a", "--apply", "--origin", ORIGIN)
    assert rc == 0 and "Purged 1" in out
    items = json.loads((get_archive_dir(_home, origin=ORIGIN) / "index.json").read_text())["items"]
    assert list(items) == ["run:run-b"]

    # --yes, json
    monkeypatch.setattr(cli, "_is_interactive_tty", lambda: False)
    rc, out, _ = _run(capsys, "archive", "purge", "--apply", "--yes", "--origin", ORIGIN, "--json")
    assert rc == 0
    assert json.loads(out)["origins"][ORIGIN]["dry_run"] is False
    items = json.loads((get_archive_dir(_home, origin=ORIGIN) / "index.json").read_text())["items"]
    assert items == {}


# ---------------------------------------------------------------------------
# archive repo
# ---------------------------------------------------------------------------


def _git_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Demo"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


def test_repo_read_only_then_archive_temp(_home: Path, tmp_path: Path, capsys) -> None:
    repo = tmp_path / "sample-repo"
    _git_repo(repo)
    qa = repo / ".qa-artifacts" / "r1"
    qa.mkdir(parents=True)
    f = qa / "report.md"
    f.write_text("report\n", encoding="utf-8")
    old = time.time() - 30 * DAY
    for p in (f, qa, qa.parent):
        os.utime(p, (old, old))

    rc, out, _ = _run(capsys, "archive", "repo", str(repo), "--origin", ORIGIN)
    assert rc == 0 and "Repo audit" in out and "--archive-temp" in out
    assert f.is_file()

    rc, out, _ = _run(capsys, "archive", "repo", str(repo), "--origin", ORIGIN, "--archive-temp")
    assert rc == 0 and "dry-run" in out
    assert f.is_file()

    rc, out, _ = _run(capsys, "archive", "repo", str(repo), "--origin", ORIGIN, "--archive-temp", "--apply", "--json")
    assert rc == 0
    assert json.loads(out)["dry_run"] is False
    assert not f.exists()
    assert (repo / "README.md").is_file()


# ---------------------------------------------------------------------------
# list --archived / inspect fallback / hints / cleanup regression
# ---------------------------------------------------------------------------


def test_list_archived_and_inspect_fallback_read_only(_home: Path, capsys) -> None:
    _make_run(_home, "run-old")
    _archive(capsys, "run-old")
    index_path = get_archive_dir(_home, origin=ORIGIN) / "index.json"
    before = index_path.read_bytes()

    rc, out, _ = _run(capsys, "list", "--origin", ORIGIN)
    assert "run-old" not in out
    rc, out, _ = _run(capsys, "list", "--archived", "--origin", ORIGIN)
    assert rc == 0 and "[archived]" in out and "compressed" in out and "run-old" in out
    rc, out, _ = _run(capsys, "list", "--archived", "--json", "--origin", ORIGIN)
    assert any(r.get("archived") and r["run_id"] == "run-old" for r in json.loads(out))

    rc, out, _ = _run(capsys, "inspect", "run-old", "--origin", ORIGIN)
    assert rc == 0
    assert out.startswith("[ARCHIVED - read-only preview; run 'castrun archive restore run-old' to restore]")
    assert "Task `t1`" in out and "diff.patch" in out
    assert index_path.read_bytes() == before
    assert not (get_runs_dir(_home, origin=ORIGIN) / "run-old").exists()

    rc, out, _ = _run(capsys, "inspect", "run-old", "--origin", ORIGIN, "--json")
    assert json.loads(out)["archived"] is True


def test_inspect_unknown_run_still_errors(_home: Path, capsys) -> None:
    rc, _, err = _run(capsys, "inspect", "does-not-exist", "--origin", ORIGIN)
    assert rc == 1
    assert "Error" in err


def test_hint_on_list_status_doctor_and_suppressed_in_json(
    _home: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_run(_home, "run-old")
    _make_run(_home, "run-new", age_days=0)
    hint = "castrun archive scan"

    rc, out, _ = _run(capsys, "list", "--origin", ORIGIN)
    assert out.count(hint) == 1
    assert out.rstrip().splitlines()[-1].startswith("Hint:")

    rc, out, _ = _run(capsys, "list", "--origin", ORIGIN, "--json")
    assert hint not in out
    json.loads(out)

    rc, out, _ = _run(capsys, "status", "run-new", "--origin", ORIGIN)
    assert out.count(hint) == 1
    rc, out, _ = _run(capsys, "status", "run-new", "--origin", ORIGIN, "--json")
    assert hint not in out

    monkeypatch.setattr(cli, "run_doctor", lambda **kw: {"ok": True})
    monkeypatch.setattr(cli, "format_doctor_report", lambda report: "doctor ok")
    rc, out, _ = _run(capsys, "doctor", "--origin", ORIGIN)
    assert rc == 0 and out.count(hint) == 1
    rc, out, _ = _run(capsys, "doctor", "--origin", ORIGIN, "--json")
    assert hint not in out


def test_hint_errors_are_swallowed(capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    import castrun.archive as archive_mod

    def boom(**kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(archive_mod, "get_archive_summary", boom)
    rc, out, _ = _run(capsys, "list", "--origin", ORIGIN)
    assert rc == 0
    assert "Hint:" not in out


def test_cleanup_unchanged(_home: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, bool]] = []

    class _FakeEngine:
        def __init__(self, origin=None, **kw):
            pass

        def cleanup_run(self, run_id, keep_branches=False):
            calls.append((run_id, keep_branches))
            return []

    monkeypatch.setattr(cli, "DispatcherEngine", _FakeEngine)
    rc, out, _ = _run(capsys, "cleanup", "run-x", "--keep-branches", "--origin", ORIGIN)
    assert rc == 0
    assert calls == [("run-x", True)]
    assert "Cleaned up temporary worktrees for Run `run-x`." in out
    assert "archive" not in out.lower()


# ---------------------------------------------------------------------------
# Windows cp1252 safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_cp1252_subprocess_no_encoding_crash(_home: Path, lang: str) -> None:
    _make_run(_home, "run-old")
    env = dict(os.environ)
    env.update(
        {
            "CASTRUN_HOME": str(_home),
            "PYTHONIOENCODING": "cp1252",
            "PYTHONPATH": str(REPO_ROOT),
        }
    )
    env.pop("PYTHONUTF8", None)
    for argv in (
        ["archive", "scan", "--origin", ORIGIN],
        ["archive", "run", "--origin", ORIGIN],
        ["archive", "list", "--origin", ORIGIN],
        ["archive", "--help"],
        ["list", "--origin", ORIGIN],
    ):
        proc = subprocess.run(
            [sys.executable, "-m", "castrun.cli", "--lang", lang, *argv],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(REPO_ROOT),
            timeout=60,
        )
        assert proc.returncode == 0, (argv, proc.stderr)
        assert "UnicodeEncodeError" not in proc.stderr


# ---------------------------------------------------------------------------
# Engine terminal auto-archive hook
# ---------------------------------------------------------------------------


def test_engine_hook_only_archives_when_enabled(_home: Path) -> None:
    from castrun.engine import DispatcherEngine

    rdir = _make_run(_home, "run-old")
    engine = DispatcherEngine(home_override=_home, origin=ORIGIN)

    engine._maybe_auto_archive_best_effort()  # auto_archive defaults to false
    assert rdir.is_dir()

    save_monitor_config(
        {
            "retention": {
                "auto_archive": True,
                "keep_recent_per_workspace": 0,
                "purge_after_archive_days": 1,
            }
        },
        home_override=_home,
    )
    clear_config_cache()
    clear_monitor_config_cache()
    engine._maybe_auto_archive_best_effort()
    assert not rdir.exists()
    assert (get_archive_dir(_home, origin=ORIGIN) / "index.json").is_file()


def test_engine_hook_is_best_effort_and_wired(monkeypatch: pytest.MonkeyPatch, _home: Path) -> None:
    import inspect

    import castrun.archive as archive_mod
    from castrun.engine import DispatcherEngine

    seen: dict[str, object] = {}

    def fake(**kwargs):
        seen.update(kwargs)
        raise RuntimeError("never propagate")

    monkeypatch.setattr(archive_mod, "maybe_run_auto_archive", fake)
    engine = DispatcherEngine(home_override=_home, origin=ORIGIN)
    engine._maybe_auto_archive_best_effort()
    assert seen["operator_surface"] == "engine"
    assert seen["origin"] == ORIGIN

    src = inspect.getsource(DispatcherEngine.run_plan_async)
    assert "_maybe_auto_archive_best_effort()" in src
    assert src.index('manifest.status != "needs_input"') < src.index("_maybe_auto_archive_best_effort()")
