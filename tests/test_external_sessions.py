"""Fixture tests for read-only external session scanning."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from castrun.external_sessions import (
    ExternalScanRoots,
    clear_external_sessions_cache,
    list_external_sessions,
)

NOW = 1_700_000_000.0
SESSION_KEYS = {
    "session_id",
    "client",
    "client_label",
    "activity_state",
    "age_seconds",
    "project_label",
    "project_path",
    "title",
    "latest_kind",
    "latest_title",
    "model",
    "source_path",
    "recent_messages",
}
MESSAGE_KEYS = {"role", "kind", "summary", "timestamp"}
LABELS = {
    "antigravity": "AGY",
    "antigravity_ide": "AGY IDE",
    "cursor": "Cursor",
    "cursor_ide": "Cursor IDE",
    "codebuddy_cn": "CodeBuddy CN",
}


def _roots(tmp_path: Path) -> ExternalScanRoots:
    return ExternalScanRoots(
        antigravity_brain=tmp_path / "brain",
        antigravity_ide_workspace=tmp_path / "agy-ws",
        cursor_projects=tmp_path / "cursor-projects",
        cursor_user=tmp_path / "cursor-user",
        codebuddy_projects=tmp_path / "cb-projects",
        codebuddy_ide_workspace=tmp_path / "cb-ws",
    )


def _touch(path: Path, when: float) -> None:
    os.utime(path, (when, when))


def _write(path: Path, data: bytes | str, when: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    _touch(path, when)


def _cursor_line(role: str, text: str, *, tool: str | None = None) -> str:
    if tool:
        content = [{"type": "tool_use", "name": tool, "input": {}}]
    else:
        content = [{"type": "text", "text": text}]
    return json.dumps({"role": role, "message": {"content": content}}, ensure_ascii=False)


def _scan(tmp_path: Path, **kwargs):
    clear_external_sessions_cache()
    home = kwargs.pop("home", tmp_path / "home")
    return list_external_sessions(
        home_override=home,
        scan_roots=_roots(tmp_path),
        now=kwargs.pop("now", NOW),
        **kwargs,
    )


def test_parses_all_five_clients_with_exact_labels(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    agy_project = tmp_path / "agy-project"
    cb_cwd = tmp_path / "cb-project"
    cursor_project = "/proj/cursor-ide"
    agy_id = "conv-agy"
    agy_ide_id = "conv-agy-ide"
    cursor_id = "11111111-1111-1111-1111-111111111111"
    cursor_ide_id = "22222222-2222-2222-2222-222222222222"
    cb_id = "cb-session-1"

    _write(
        roots.antigravity_brain / agy_id / ".system_generated" / "logs" / "transcript.jsonl",
        "\n".join(
            [
                json.dumps(
                    {
                        "step_index": 1,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "done",
                        "content": "agy cli topic",
                    }
                ),
                json.dumps(
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "done",
                        "model": "gemini-test",
                        "content": "agy reply",
                    }
                ),
            ]
        )
        + "\n",
        NOW - 10,
    )
    _write(
        roots.antigravity_brain / agy_ide_id / ".system_generated" / "logs" / "transcript.jsonl",
        "\n".join(
            [
                json.dumps(
                    {
                        "step_index": 1,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "content": "agy ide topic",
                    }
                ),
                json.dumps(
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "content": "looking",
                        "tool_calls": [{"name": "read_file", "args": {}}],
                    }
                ),
            ]
        )
        + "\n",
        NOW - 20,
    )
    agy_db = roots.antigravity_ide_workspace / "ws1" / "state.vscdb"
    agy_db.parent.mkdir(parents=True)
    con = sqlite3.connect(agy_db)
    con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
    con.execute(
        "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
        ("google.google-antigravity", json.dumps({"lastConversationId": agy_ide_id})),
    )
    con.commit()
    con.close()
    _touch(agy_db, NOW - 20)
    _write(
        agy_db.parent / "workspace.json",
        json.dumps({"folder": agy_project.as_uri()}),
        NOW - 20,
    )

    _write(
        roots.cursor_projects / "Users-demo-DemoApp" / "agent-transcripts" / cursor_id / f"{cursor_id}.jsonl",
        _cursor_line("user", "cursor cli topic") + "\n" + _cursor_line("assistant", "cursor reply") + "\n",
        NOW - 30,
    )
    _write(
        roots.cursor_projects / "Users-demo-DemoIde" / "agent-transcripts" / cursor_ide_id / f"{cursor_ide_id}.jsonl",
        _cursor_line("user", "cursor ide topic") + "\n" + _cursor_line("assistant", "done") + "\n",
        NOW - 40,
    )
    cur_db = roots.cursor_user / "globalStorage" / "state.vscdb"
    cur_db.parent.mkdir(parents=True)
    con = sqlite3.connect(cur_db)
    con.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
    con.execute(
        "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
        (
            f"composerData:{cursor_ide_id}",
            json.dumps(
                {
                    "composerId": cursor_ide_id,
                    "name": "Composer Title",
                    "modelConfig": {"modelName": "composer-model"},
                    "workspaceIdentifier": {
                        "id": "ws-cursor",
                        "configPath": {"path": cursor_project, "scheme": "file"},
                    },
                }
            ),
        ),
    )
    con.commit()
    con.close()
    _touch(cur_db, NOW - 40)
    _write(
        roots.cursor_user / "workspaceStorage" / "ws-cursor" / "workspace.json",
        json.dumps({"folder": "file:///proj/cursor-ide"}),
        NOW - 40,
    )

    cb_ts = int((NOW - 50) * 1000)
    _write(
        roots.codebuddy_projects / "Users-demo-DemoCb" / f"{cb_id}.jsonl",
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "message",
                        "role": "user",
                        "timestamp": cb_ts,
                        "cwd": str(cb_cwd),
                        "content": [{"type": "text", "text": "codebuddy topic"}],
                    }
                ),
                json.dumps(
                    {
                        "type": "function_call",
                        "name": "read_file",
                        "timestamp": cb_ts,
                        "cwd": str(cb_cwd),
                    }
                ),
            ]
        )
        + "\n",
        NOW - 50,
    )
    cb_db = roots.codebuddy_ide_workspace / "cbws" / "state.vscdb"
    cb_db.parent.mkdir(parents=True)
    con = sqlite3.connect(cb_db)
    con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
    con.execute(
        "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
        (f"codebuddy.chat.state.{cb_id}", json.dumps({"mode": "chat"})),
    )
    con.commit()
    con.close()
    _touch(cb_db, NOW - 50)

    payload = list_external_sessions(
        home_override=tmp_path / "home",
        scan_roots=roots,
        now=NOW,
        bypass_cache=True,
    )
    sessions = {row["session_id"]: row for row in payload["sessions"]}
    assert set(sessions) == {agy_id, agy_ide_id, cursor_id, cursor_ide_id, cb_id}
    for row in sessions.values():
        assert set(row) == SESSION_KEYS
        assert row["client_label"] == LABELS[row["client"]]
        assert row["activity_state"] == "active"
        for msg in row["recent_messages"]:
            assert set(msg) == MESSAGE_KEYS
            assert len(msg["summary"]) <= 120

    assert sessions[agy_id]["client"] == "antigravity"
    assert sessions[agy_id]["model"] == "gemini-test"
    assert sessions[agy_id]["title"] == "agy cli topic"
    assert sessions[agy_id]["age_seconds"] == 10

    assert sessions[agy_ide_id]["client"] == "antigravity_ide"
    assert sessions[agy_ide_id]["project_path"] == agy_project.as_posix()
    assert sessions[agy_ide_id]["project_label"] == "agy-project"
    assert sessions[agy_ide_id]["latest_kind"] == "tool"
    assert sessions[agy_ide_id]["latest_title"] == "read_file"

    assert sessions[cursor_id]["client"] == "cursor"
    assert sessions[cursor_id]["project_label"] == "DemoApp"
    assert sessions[cursor_id]["latest_kind"] == "message"

    assert sessions[cursor_ide_id]["client"] == "cursor_ide"
    assert sessions[cursor_ide_id]["title"] == "Composer Title"
    assert sessions[cursor_ide_id]["project_path"] == cursor_project
    assert sessions[cursor_ide_id]["model"] == "composer-model"

    assert sessions[cb_id]["client"] == "codebuddy_cn"
    assert sessions[cb_id]["project_path"] == str(cb_cwd)
    assert sessions[cb_id]["project_label"] == "cb-project"
    assert sessions[cb_id]["latest_kind"] == "tool"
    assert sessions[cb_id]["latest_title"] == "read_file"
    assert sessions[cb_id]["recent_messages"][-1]["timestamp"]


def test_three_layer_dispatcher_dedup(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    home = tmp_path / "home"
    blocked_task = "blocked-by-task"
    blocked_result = "blocked-by-result"
    blocked_path = "blocked-by-path"
    blocked_prompt = "blocked-by-prompt"
    blocked_rule = "blocked-by-rule"
    kept = "kept-session"
    partial = "partial-marker"

    run_dir = home / "runs" / "cursor" / "run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "tasks": [{"id": "t1", "session_id": blocked_task}],
                "results": {"t2": {"session_id": blocked_result}},
            }
        ),
        encoding="utf-8",
    )
    legacy = home / "runs" / "legacy-run"
    legacy.mkdir()
    (legacy / "manifest.json").write_text(
        json.dumps({"tasks": [{"session_id": "legacy-only"}]}),
        encoding="utf-8",
    )

    def cb(session_id: str, cwd: str, text: str) -> None:
        _write(
            roots.codebuddy_projects / "proj" / f"{session_id}.jsonl",
            json.dumps(
                {
                    "type": "message",
                    "role": "user",
                    "cwd": cwd,
                    "content": [{"type": "text", "text": text}],
                },
                ensure_ascii=False,
            )
            + "\n",
            NOW - 15,
        )

    cb(blocked_task, str(tmp_path / "normal"), "hello from worker id")
    cb(blocked_result, str(tmp_path / "normal"), "hello from result id")
    cb(blocked_path, str(tmp_path / ".castrun-runs" / "work"), "normal chat")
    cb(
        blocked_prompt,
        str(tmp_path / "normal"),
        "开工\n\n## 边界\n- 可写 `repo`: `/tmp/repo`\n- 白名单 `a.py`\n\n## 任务\n实现功能",
    )
    cb(
        blocked_rule,
        str(tmp_path / "normal"),
        "# Dispatch 执行纪律\ncastrun 任务执行约束：不要扩大范围",
    )
    cb(kept, str(tmp_path / "normal-app"), "普通用户问题")
    cb(partial, str(tmp_path / "normal-app"), "## 边界\n随便写写\n## 任务\n没有调度器子弹项")
    _write(
        roots.cursor_projects
        / "Users-demo-.castrun-worker-rules"
        / "agent-transcripts"
        / "slug-block"
        / "slug-block.jsonl",
        _cursor_line("user", "rules workspace chat") + "\n",
        NOW - 15,
    )

    payload = _scan(tmp_path, home=home)
    ids = {row["session_id"] for row in payload["sessions"]}
    assert ids == {kept, partial}


def test_activity_thresholds_and_truncation(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    long_text = "<system>SECRET</system>\n" + ("A" * 150)

    def cursor_session(session_id: str, age: int, text: str, extra: int = 0) -> None:
        lines = [_cursor_line("user", f"topic {session_id}")]
        for idx in range(extra):
            lines.append(_cursor_line("assistant", f"note {idx}"))
        lines.append(_cursor_line("assistant", text))
        _write(
            roots.cursor_projects / "proj" / "agent-transcripts" / session_id / f"{session_id}.jsonl",
            "\n".join(lines) + "\n",
            NOW - age,
        )

    cursor_session("age-180", 180, long_text, extra=6)
    cursor_session("age-181", 181, "recent one")
    cursor_session("age-1800", 1800, "edge recent")
    cursor_session("age-1801", 1801, "too old")

    payload = _scan(tmp_path)
    sessions = {row["session_id"]: row for row in payload["sessions"]}
    assert set(sessions) == {"age-180", "age-181", "age-1800"}
    assert sessions["age-180"]["activity_state"] == "active"
    assert sessions["age-180"]["age_seconds"] == 180
    assert sessions["age-181"]["activity_state"] == "recent"
    assert sessions["age-181"]["age_seconds"] == 181
    assert sessions["age-1800"]["activity_state"] == "recent"
    assert sessions["age-1800"]["age_seconds"] == 1800
    summary = sessions["age-180"]["recent_messages"][-1]["summary"]
    assert len(summary) == 120
    assert summary.endswith("…")
    assert "<" not in summary
    assert "\n" not in summary
    assert len(sessions["age-180"]["recent_messages"]) == 5
    ages = [row["age_seconds"] for row in payload["sessions"]]
    assert ages == sorted(ages)


def test_resilience_locked_sqlite_and_corrupt_jsonl(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    good_id = "good-cursor"
    body = (
        b'{"role":"user","message":{"content":[{"type":"text","text":"hello"}]}}\n'
        b"\xff\xfe this is not json\n"
        b"{bad json\n"
        b'{"role":"assistant","message":{"content":[{"type":"text","text":"world"}]}}\n'
    )
    _write(
        roots.cursor_projects / "proj" / "agent-transcripts" / good_id / f"{good_id}.jsonl",
        body,
        NOW - 12,
    )
    locked = roots.antigravity_ide_workspace / "locked" / "state.vscdb"
    locked.parent.mkdir(parents=True)
    holder = sqlite3.connect(locked)
    holder.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
    holder.execute("BEGIN EXCLUSIVE")
    _touch(locked, NOW - 5)
    corrupt = roots.antigravity_ide_workspace / "corrupt" / "state.vscdb"
    _write(corrupt, b"this is not sqlite", NOW - 5)
    _write(
        roots.antigravity_brain / "broken" / ".system_generated" / "logs" / "transcript.jsonl",
        b"\xff\xfe\xfa not-json\n",
        NOW - 5,
    )

    try:
        payload = _scan(tmp_path)
    finally:
        holder.rollback()
        holder.close()

    sessions = payload["sessions"]
    assert [row["session_id"] for row in sessions] == [good_id]
    assert sessions[0]["recent_messages"][-1]["summary"] == "world"


def test_ttl_cache_returns_cached_within_3s_and_refreshes_after(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    home = tmp_path / "home"
    clear_external_sessions_cache()

    def one(session_id: str, when: float) -> None:
        _write(
            roots.cursor_projects / "proj" / "agent-transcripts" / session_id / f"{session_id}.jsonl",
            _cursor_line("user", session_id) + "\n",
            when,
        )

    one("first", 970)
    first = list_external_sessions(home_override=home, scan_roots=roots, now=1000.0)
    assert [row["session_id"] for row in first["sessions"]] == ["first"]

    one("second", 980)
    cached = list_external_sessions(home_override=home, scan_roots=roots, now=1002.0)
    assert [row["session_id"] for row in cached["sessions"]] == ["first"]

    refreshed = list_external_sessions(home_override=home, scan_roots=roots, now=1003.5)
    assert {row["session_id"] for row in refreshed["sessions"]} == {"first", "second"}

    one("third", 990)
    bypassed = list_external_sessions(
        home_override=home,
        scan_roots=roots,
        now=1003.6,
        bypass_cache=True,
    )
    assert {row["session_id"] for row in bypassed["sessions"]} == {"first", "second", "third"}


def test_clear_external_sessions_cache_drops_ttl(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    home = tmp_path / "home"
    clear_external_sessions_cache()
    _write(
        roots.cursor_projects / "proj" / "agent-transcripts" / "only" / "only.jsonl",
        _cursor_line("user", "only") + "\n",
        970,
    )
    first = list_external_sessions(home_override=home, scan_roots=roots, now=1000.0)
    assert len(first["sessions"]) == 1
    _write(
        roots.cursor_projects / "proj" / "agent-transcripts" / "more" / "more.jsonl",
        _cursor_line("user", "more") + "\n",
        980,
    )
    clear_external_sessions_cache()
    again = list_external_sessions(home_override=home, scan_roots=roots, now=1001.0)
    assert {row["session_id"] for row in again["sessions"]} == {"only", "more"}


def test_preserves_explicit_ide_title_when_no_user_message(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    session_id = "33333333-3333-3333-3333-333333333333"
    _write(
        roots.cursor_projects / "Users-demo-NoUser" / "agent-transcripts" / session_id / f"{session_id}.jsonl",
        _cursor_line("assistant", "assistant only reply") + "\n",
        NOW - 15,
    )
    cur_db = roots.cursor_user / "globalStorage" / "state.vscdb"
    cur_db.parent.mkdir(parents=True)
    con = sqlite3.connect(cur_db)
    con.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
    con.execute(
        "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
        (
            f"composerData:{session_id}",
            json.dumps({"composerId": session_id, "name": "Explicit Composer Title"}),
        ),
    )
    con.commit()
    con.close()
    _touch(cur_db, NOW - 15)

    res = _scan(tmp_path)
    assert len(res["sessions"]) == 1
    assert res["sessions"][0]["title"] == "Explicit Composer Title"


def test_external_sessions_disabled_by_default_and_enabled_by_config(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    disabled_res = list_external_sessions(home_override=home, now=NOW, bypass_cache=True)
    assert disabled_res == {"sessions": [], "disabled": True}

    (home / "config.json").write_text(
        json.dumps({"monitor": {"scan_external_sessions": True}}),
        encoding="utf-8",
    )
    enabled_res = list_external_sessions(
        home_override=home,
        scan_roots=_roots(tmp_path),
        now=NOW,
        bypass_cache=True,
    )
    assert "disabled" not in enabled_res
    assert enabled_res["sessions"] == []


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_external_sessions_cache()
    yield
    clear_external_sessions_cache()
