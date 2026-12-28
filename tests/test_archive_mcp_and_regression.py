"""Tests for MCP read-only archive compatibility and Skill archive guidance."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from castrun.archive import archive_items
from castrun.config import get_archive_dir
from castrun.mcp_server import _tool_definitions, build_mcp_server
from castrun.models import PlanSpec, RouteDecision, TaskResult, TaskSpec
from castrun.store import RunStore

mcp_types = pytest.importorskip("mcp.types")

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_MD = REPO_ROOT / "skills" / "castrun" / "SKILL.md"
ENGINEERING_MD = REPO_ROOT / "skills" / "castrun" / "references" / "engineering-run.md"


def _seed_run(
    home: Path,
    origin: str,
    run_id: str,
    *,
    run_name: str,
    workspace: Path,
    status: str = "completed",
    task_status: str = "completed",
    age_days: float = 0.0,
    error: str | None = None,
    response_summary: str = "done",
) -> Path:
    store = RunStore(home_override=home, origin=origin)
    plan = PlanSpec(
        run_name=run_name,
        tasks=[
            TaskSpec(id="t1", prompt="implement feature", workspace=str(workspace)),
            TaskSpec(id="t2", prompt="write tests", workspace=str(workspace)),
        ],
    )
    routes = [
        RouteDecision(
            task_id="t1",
            track="default",
            worker="cursor",
            model="model-high",
            agy_pool=None,
            isolation="direct",
            reason="test",
            workspace_path=str(workspace),
            primary_repo=str(workspace),
            write_repos=["sample-app"],
        ),
        RouteDecision(
            task_id="t2",
            track="default",
            worker="cursor",
            model="model-high",
            agy_pool=None,
            isolation="direct",
            reason="test",
            workspace_path=str(workspace),
            primary_repo=str(workspace),
            write_repos=["sample-app"],
        ),
    ]
    manifest = store.init_run(run_id, plan, routes, status=status)
    manifest.results["t1"] = TaskResult(
        task_id="t1",
        status=task_status,
        worker="cursor",
        model="model-high",
        duration_seconds=4.2,
        changed_files={"sample-app": ["src/app.py"]},
        verify_exit_code=0 if task_status == "completed" else 1,
        error=error,
        response_summary=response_summary,
    )
    manifest.results["t2"] = TaskResult(
        task_id="t2",
        status="completed",
        worker="cursor",
        model="model-high",
        duration_seconds=2.1,
        changed_files={"sample-app": ["tests/test_app.py"]},
        verify_exit_code=0,
        response_summary="tests ok",
    )
    store.save_manifest(manifest)
    store.save_task_diff(run_id, "t1", "diff --git a/src/app.py b/src/app.py\n+x = 1\n")
    if task_status in ("failed", "verify_failed"):
        (store.task_dir(run_id, "t1") / "stderr.log").write_text(
            "AssertionError: expected 1 got 2\n", encoding="utf-8"
        )

    run_dir = store.run_dir(run_id)
    if age_days > 0:
        old_ts = time.time() - age_days * 86400.0
        for root, dirs, files in os.walk(run_dir):
            for name in files:
                os.utime(Path(root) / name, (old_ts, old_ts))
            for name in dirs:
                os.utime(Path(root) / name, (old_ts, old_ts))
        os.utime(run_dir, (old_ts, old_ts))
    return run_dir


def _call_tool(server: object, name: str, arguments: dict | None = None):
    call_handler = server._request_handlers["tools/call"].handler  # type: ignore[attr-defined]
    return asyncio.run(
        call_handler(
            SimpleNamespace(),
            mcp_types.CallToolRequestParams(name=name, arguments=arguments or {}),
        )
    )


def test_mcp_tool_definitions_strictly_read_only_for_archive() -> None:
    tools = _tool_definitions()
    names = [t.name for t in tools]
    forbidden_tokens = ("archive", "restore", "purge", "pin")
    for tool_name in names:
        lower = tool_name.lower()
        for token in forbidden_tokens:
            assert token not in lower, (
                f"MCP tool {tool_name!r} violates read-only archive policy (matched {token!r})"
            )

    list_runs_tool = next(t for t in tools if t.name == "list_runs")
    schema = list_runs_tool.model_dump(by_alias=True)["inputSchema"]
    props = schema["properties"]
    assert "include_archived" in props
    assert props["include_archived"]["type"] == "boolean"
    assert props["include_archived"]["default"] is False


def test_mcp_list_runs_archive_hint_and_include_archived(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    origin = "cursor"

    _seed_run(home, origin, "run-active-1", run_name="active-one", workspace=ws, age_days=1.0)
    _seed_run(home, origin, "run-archived-1", run_name="archived-one", workspace=ws, age_days=45.0)
    _seed_run(home, origin, "run-archived-2", run_name="archived-two", workspace=ws, age_days=50.0)

    archive_res = archive_items(
        ids=["run-archived-1", "run-archived-2"],
        home_override=home,
        origin=origin,
    )
    assert len(archive_res["archived"]) == 2

    server = build_mcp_server(home_override=home, origin=origin)

    # Default include_archived=False: only active runs returned, archive_hint populated
    res_default = _call_tool(server, "list_runs", {"limit": 10})
    assert not res_default.is_error
    body = res_default.structured_content
    assert "runs" in body
    assert "archive_hint" in body
    assert [r["run_id"] for r in body["runs"]] == ["run-active-1"]
    hint = body["archive_hint"]
    assert set(hint.keys()) == {
        "candidate_count",
        "reclaimable_bytes",
        "purge_candidate_count",
        "archived_count",
    }
    assert hint["archived_count"] == 2
    assert hint["candidate_count"] >= 0
    assert hint["reclaimable_bytes"] >= 0
    assert hint["purge_candidate_count"] >= 0

    # include_archived=True: appends normalized archived runs with archived: True
    res_with_arch = _call_tool(server, "list_runs", {"limit": 10, "include_archived": True})
    assert not res_with_arch.is_error
    runs_all = res_with_arch.structured_content["runs"]
    assert len(runs_all) == 3
    by_id = {r["run_id"]: r for r in runs_all}
    assert "run-active-1" in by_id
    for archived_id in ("run-archived-1", "run-archived-2"):
        entry = by_id[archived_id]
        assert entry["archived"] is True
        assert isinstance(entry["compressed_bytes"], int) and entry["compressed_bytes"] > 0
        assert isinstance(entry["archived_at"], str) and entry["archived_at"]
        assert entry["pinned"] is False

    # Respects limit cap when merging active + archived
    res_capped = _call_tool(server, "list_runs", {"limit": 2, "include_archived": True})
    assert not res_capped.is_error
    assert len(res_capped.structured_content["runs"]) == 2


def test_mcp_inspect_run_archived_preview_is_isomorphic_and_non_mutating(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"
    ws = tmp_path / "sample-app"
    ws.mkdir(parents=True)
    origin = "antigravity"

    secret_token = "sk-proj-1234567890abcdefghijklmnop"
    _seed_run(
        home,
        origin,
        "run-arch-inspect",
        run_name="archived-inspect-demo",
        workspace=ws,
        status="failed",
        task_status="failed",
        age_days=40.0,
        error=f"token leaked: {secret_token}",
        response_summary=f"summary with {secret_token}",
    )
    arch_res = archive_items(
        ids=["run-arch-inspect"],
        home_override=home,
        origin=origin,
    )
    assert len(arch_res["archived"]) == 1

    archive_root = get_archive_dir(home, origin=origin)
    index_path = archive_root / "index.json"
    tar_path = Path(arch_res["archived"][0]["archive_path"])
    index_before = index_path.read_bytes()
    tar_sha_before = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    tar_mtime_before = tar_path.stat().st_mtime_ns

    server = build_mcp_server(home_override=home, origin=origin)

    # Full run inspect fallback
    res = _call_tool(server, "inspect_run", {"run_id": "run-arch-inspect"})
    assert not res.is_error
    payload = res.structured_content
    assert payload["archived"] is True
    assert payload["run_id"] == "run-arch-inspect"
    assert payload["run_name"] == "archived-inspect-demo"
    assert payload["status"] == "failed"
    assert payload["restore_hint"] == "castrun archive restore run-arch-inspect"
    assert isinstance(payload["archive_info"], dict)
    assert payload["archive_info"]["id"] == "run-arch-inspect"
    assert len(payload["tasks"]) == 2

    t1 = next(t for t in payload["tasks"] if t["task_id"] == "t1")
    assert t1["route"]["worker"] == "cursor"
    assert t1["result"]["verify_exit_code"] == 1
    assert t1["diagnostics"] is not None
    assert "stderr.log" in t1["diagnostics"]["stderr_tail"]
    assert Path(t1["diff_path"]).is_file()
    assert secret_token not in str(payload)

    # Filtered by task_id
    res_single = _call_tool(server, "inspect_run", {"run_id": "run-arch-inspect", "task_id": "t2"})
    assert not res_single.is_error
    assert [t["task_id"] for t in res_single.structured_content["tasks"]] == ["t2"]

    # Archive tar and index.json remain completely untouched
    assert index_path.read_bytes() == index_before
    assert hashlib.sha256(tar_path.read_bytes()).hexdigest() == tar_sha_before
    assert tar_path.stat().st_mtime_ns == tar_mtime_before

    # Unknown run_id still returns error
    res_missing = _call_tool(server, "inspect_run", {"run_id": "run-does-not-exist"})
    assert res_missing.is_error


def test_skill_md_size_gate_and_archive_guidance() -> None:
    raw = SKILL_MD.read_bytes()
    text = raw.decode("utf-8")
    lines = text.splitlines()

    assert len(lines) <= 60, f"SKILL.md exceeded 60 lines: {len(lines)}"
    assert len(raw) <= 2560, f"SKILL.md exceeded 2560 bytes: {len(raw)}"
    assert "castrun archive scan" in text
    assert "归档抽屉" in text

    eng_text = ENGINEERING_MD.read_text(encoding="utf-8")
    assert "castrun archive scan" in eng_text
    assert "归档抽屉" in eng_text
