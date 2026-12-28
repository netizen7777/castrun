"""Tests for `/api/archive/*` admin routes, archived preview parity and retention config writes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from castrun import admin_server
from castrun.archive import archive_items, list_archived
from castrun.config import clear_config_cache, get_runs_dir
from castrun.monitor_config import clear_monitor_config_cache, save_monitor_config
from castrun.timeline import get_run_detail_from_dir, get_task_artifacts_from_dir, list_runs

from .test_archive_core import NOW, _create_run

CSRF = "test-csrf-token"
HEADERS = {"X-CSRF-Token": CSRF}
ORIGIN = "antigravity"


@pytest.fixture(autouse=True)
def _reset_caches():
    clear_config_cache()
    clear_monitor_config_cache()
    yield
    clear_config_cache()
    clear_monitor_config_cache()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    import castrun.archive as archive_mod

    real_now = archive_mod._now_ts
    monkeypatch.setattr(archive_mod, "_now_ts", lambda now=None: real_now(NOW if now is None else now))
    home = tmp_path / ".castrun"
    save_monitor_config({"retention": {"keep_recent_per_workspace": 0}}, home_override=home)
    app = admin_server.create_admin_app(home_override=home, origin=ORIGIN, csrf_token=CSRF)
    client = TestClient(app, base_url="http://127.0.0.1:28891")
    return home, client


def _make_run(home: Path, run_id: str, *, with_diff: bool = True) -> Path:
    rdir = _create_run(home, run_id, age_days=15)
    if with_diff:
        tdir = rdir / "tasks" / "t1"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "diff.patch").write_text("diff --git a/x b/x\n+hello\n", encoding="utf-8")
    return rdir


def _archive(home: Path, run_id: str) -> dict:
    res = archive_items([f"run:{run_id}"], home_override=home, origin=ORIGIN, now=NOW)
    assert len(res["archived"]) == 1
    return res


def test_csrf_required_for_writes(env) -> None:
    _home, client = env
    for path in ("/api/archive/run", "/api/archive/restore", "/api/archive/purge", "/api/archive/pin"):
        assert client.post(path, json={}).status_code == 403
    assert client.get("/api/archive/summary").status_code == 200


def test_summary_scan_list_and_cache_invalidation(env) -> None:
    home, client = env
    _make_run(home, "run-a")

    summary = client.get("/api/archive/summary").json()
    assert summary["origin"] == ORIGIN
    assert summary["candidate_count"] == 1
    assert summary["archived_count"] == 0
    for key in ("reclaimable_bytes", "purge_candidate_count", "purge_bytes", "blocked_count", "repo_warning_count"):
        assert key in summary

    scan = client.get("/api/archive/scan").json()
    assert len(scan["archive_candidates"]) == 1
    for key in ("blocked", "purge_candidates", "repo_tracked_warnings", "summary"):
        assert key in scan

    _archive(home, "run-a")  # mutation outside the API does not invalidate the cache
    assert client.get("/api/archive/summary").json()["candidate_count"] == 1

    resp = client.post("/api/archive/pin", json={"id": "run:run-a", "pinned": True}, headers=HEADERS)
    assert resp.status_code == 200
    fresh = client.get("/api/archive/summary").json()
    assert fresh["candidate_count"] == 0
    assert fresh["archived_count"] == 1

    listing = client.get("/api/archive/list").json()
    assert listing["total"] == 1
    assert listing["entries"][0]["pinned"] is True
    assert client.get("/api/archive/list", params={"pinned": "0"}).json()["total"] == 0
    assert client.get("/api/archive/list", params={"q": "run-a"}).json()["total"] == 1
    assert client.get("/api/archive/list", params={"type": "plan"}).json()["total"] == 0
    assert client.get("/api/archive/list", params={"all_origins": "1"}).json()["total"] == 1

    # unpin -> still listed, pinned False
    client.post("/api/archive/pin", json={"id": "run:run-a", "pinned": False}, headers=HEADERS)
    assert client.get("/api/archive/list").json()["entries"][0]["pinned"] is False


def test_config_save_invalidates_summary_cache(env) -> None:
    home, client = env
    _make_run(home, "run-a")
    assert client.get("/api/archive/summary").json()["candidate_count"] == 1
    _archive(home, "run-a")
    assert client.get("/api/archive/summary").json()["candidate_count"] == 1
    assert client.patch(
        "/api/monitor/config", json={"retention": {"purge_after_archive_days": 45}}, headers=HEADERS
    ).status_code == 200
    assert client.get("/api/archive/summary").json()["candidate_count"] == 0


def test_archive_run_dry_run_apply_and_restore_conflict(env) -> None:
    home, client = env
    rdir = _make_run(home, "run-b")

    dry = client.post("/api/archive/run", json={"dry_run": True}, headers=HEADERS)
    assert dry.status_code == 200
    assert dry.json()["dry_run"] is True
    assert rdir.exists()

    applied = client.post("/api/archive/run", json={"ids": ["run:run-b"], "type": "run"}, headers=HEADERS)
    assert applied.status_code == 200
    assert not rdir.exists()
    assert len(list_archived(home_override=home, origin=ORIGIN)) == 1

    assert client.post("/api/archive/run", json={"type": "bogus"}, headers=HEADERS).status_code == 400

    # collision -> 409
    rdir.mkdir(parents=True)
    conflict = client.post("/api/archive/restore", json={"id": "run:run-b"}, headers=HEADERS)
    assert conflict.status_code == 409
    rdir.rmdir()

    assert client.post("/api/archive/restore", json={"id": "run:missing"}, headers=HEADERS).status_code == 404
    assert client.post("/api/archive/restore", json={}, headers=HEADERS).status_code == 400

    ok = client.post("/api/archive/restore", json={"id": "run:run-b"}, headers=HEADERS)
    assert ok.status_code == 200
    assert rdir.is_dir()
    assert list_archived(home_override=home, origin=ORIGIN) == []


def test_purge_requires_confirm_true(env) -> None:
    home, client = env
    _make_run(home, "run-c")
    _archive(home, "run-c")
    for body in ({"ids": ["run:run-c"]}, {"ids": ["run:run-c"], "confirm": "true"}, {"ids": ["run:run-c"], "confirm": False}):
        assert client.post("/api/archive/purge", json=body, headers=HEADERS).status_code == 400
    assert len(list_archived(home_override=home, origin=ORIGIN)) == 1

    ok = client.post("/api/archive/purge", json={"ids": ["run:run-c"], "confirm": True}, headers=HEADERS)
    assert ok.status_code == 200
    assert len(ok.json()["purged"]) == 1
    assert list_archived(home_override=home, origin=ORIGIN) == []


def test_preview_and_diff_parity_with_active_run(env) -> None:
    home, client = env
    rdir = _make_run(home, "run-d")
    active = get_run_detail_from_dir(rdir, home_override=home, origin=ORIGIN)
    active_art = get_task_artifacts_from_dir(rdir, "t1")
    assert "archived" not in active
    _archive(home, "run-d")

    resp = client.get("/api/archive/runs/run-d/preview")
    assert resp.status_code == 200
    detail = resp.json()
    assert detail["archived"] is True
    assert detail["runner_alive"] is False
    assert detail["archive_meta"]["kind"] == "run"
    assert detail["run_id"] == active["run_id"]
    assert [t["task_id"] for t in detail["tasks"]] == [t["task_id"] for t in active["tasks"]]
    assert detail["tasks"][0]["has_diff"] is True

    diff = client.get("/api/archive/runs/run-d/tasks/t1/diff")
    assert diff.status_code == 200
    assert diff.json()["diff_patch"] == active_art["diff_patch"]

    assert client.get("/api/archive/runs/nope/preview").status_code == 404
    assert client.get("/api/archive/runs/run-d/tasks/zzz/diff").status_code == 404
    assert client.get("/api/archive/runs/bad..id/preview").status_code in (400, 404)


@pytest.mark.parametrize("method", ["patch", "put"])
def test_monitor_config_retention_persists_without_touching_config_json(env, method: str) -> None:
    home, client = env
    cfg_json = home / "config.json"
    before = cfg_json.read_bytes() if cfg_json.exists() else None
    resp = getattr(client, method)(
        "/api/monitor/config",
        json={"retention": {"purge_after_archive_days": 77}},
        headers=HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json()["retention"]["purge_after_archive_days"] == 77
    on_disk = json.loads((home / "monitor.json").read_text(encoding="utf-8"))
    assert on_disk["retention"]["purge_after_archive_days"] == 77
    assert (cfg_json.read_bytes() if cfg_json.exists() else None) == before
    assert client.get("/api/monitor/config").json()["retention"]["purge_after_archive_days"] == 77


def test_list_runs_marks_pinned(env) -> None:
    home, client = env
    _create_run(home, "run-p", age_days=1)
    rows = list_runs(home_override=home, origin=ORIGIN)
    assert rows and rows[0]["pinned"] is False
    assert client.post("/api/archive/pin", json={"id": "run:run-p", "pinned": True}, headers=HEADERS).status_code == 200
    assert list_runs(home_override=home, origin=ORIGIN)[0]["pinned"] is True
    assert get_runs_dir(home, origin=ORIGIN).is_dir()


def test_auto_archive_thread_is_best_effort(monkeypatch, tmp_path: Path) -> None:
    calls: list[dict] = []

    def fake(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("boom")

    monkeypatch.setattr("castrun.archive.maybe_run_auto_archive", fake)
    thread = admin_server._start_auto_archive_thread(home_override=tmp_path, origin=ORIGIN)
    thread.join(timeout=5)
    assert calls and calls[0]["operator_surface"] == "admin_startup"
