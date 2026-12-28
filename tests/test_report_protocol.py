"""Tests for the pure-stdlib castrun-report protocol and executor rules."""

from __future__ import annotations

import pytest

from castrun.executor_rules import load_executor_rule
from castrun.report_protocol import (
    VALID_REPORT_STATUSES,
    cross_check_report_diff,
    parse_castrun_report,
)


def test_valid_report_statuses() -> None:
    assert VALID_REPORT_STATUSES == frozenset({"done", "blocked", "partial"})


@pytest.mark.parametrize("status", ["done", "blocked", "partial"])
def test_parse_castrun_report_valid_trailing_blocks(status: str) -> None:
    reply = (
        "已完成修改并验证。\n\n"
        "```castrun-report\n"
        f'{{"status": "{status}", "files_changed": [" src/a.py ", "", "   "], '
        '"commands_run": [" pytest -q ", ""], "notes": "  summary note  "}\n'
        "```  。！\n"
    )
    parsed = parse_castrun_report(reply)
    assert parsed == {
        "status": status,
        "files_changed": ["src/a.py"],
        "commands_run": ["pytest -q"],
        "notes": "summary note",
    }


def test_parse_castrun_report_defaults_optional_fields() -> None:
    reply = '收尾说明\n```castrun-report\n{"status": "blocked"}\n```'
    assert parse_castrun_report(reply) == {
        "status": "blocked",
        "files_changed": [],
        "commands_run": [],
        "notes": "",
    }


def test_parse_castrun_report_ignores_earlier_fenced_blocks() -> None:
    reply = (
        "示例：\n"
        "```json\n"
        '{"status": "blocked"}\n'
        "```\n"
        "真实汇报如下：\n"
        "```castrun-report\n"
        '{"status": "done", "files_changed": ["castrun/demo.py"]}\n'
        "```\n"
    )
    assert parse_castrun_report(reply) == {
        "status": "done",
        "files_changed": ["castrun/demo.py"],
        "commands_run": [],
        "notes": "",
    }


def test_parse_castrun_report_crlf_and_case_normalization() -> None:
    reply = (
        "Summary\r\n"
        "```castrun-report\r\n"
        '{"status": " DONE ", "files_changed": ["a.py"], "notes": "ok"}\r\n'
        "```\r\n"
    )
    assert parse_castrun_report(reply) == {
        "status": "done",
        "files_changed": ["a.py"],
        "commands_run": [],
        "notes": "ok",
    }


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "   \n\t  ",
        "plain text without any report block",
        '```castrun-report\n{"status": "done"}\n```\n后续还有正文说明',
        '```castrun-report\n{"status": "done"}\n```\n```python\nprint(1)\n```',
        '```castrun-report\n{"status": "done"\n```',
        '```castrun-report\n["done"]\n```',
        '```castrun-report\n{"status": "completed"}\n```',
        '```castrun-report\n{"status": ""}\n```',
        '```castrun-report\n{"status": 123}\n```',
        '```castrun-report\n{"files_changed": ["a.py"]}\n```',
        '~~~castrun-report\n{"status": "done"}\n~~~',
        '```castrun-report\n{"status": "done"}',
        '```castrun-ask\n{"question": "Need confirmation?"}\n```',
    ],
)
def test_parse_castrun_report_invalid_or_non_trailing_returns_none(reply: str) -> None:
    assert parse_castrun_report(reply) is None


def test_parse_castrun_report_handles_non_string_and_malformed_optional_fields() -> None:
    assert parse_castrun_report(None) is None  # type: ignore[arg-type]
    reply = (
        "```castrun-report\n"
        '{"status": "partial", "files_changed": "src/a.py", "commands_run": [1, "  git diff  "], "notes": 42}\n'
        "```"
    )
    assert parse_castrun_report(reply) == {
        "status": "partial",
        "files_changed": [],
        "commands_run": ["git diff"],
        "notes": "",
    }


def test_cross_check_report_diff_none_report() -> None:
    assert cross_check_report_diff(None, {"repo-a": ["src/a.py"]}) == {
        "claimed_not_changed": [],
        "changed_not_claimed": [],
    }


def test_cross_check_report_diff_exact_and_normalized_matches() -> None:
    report = {
        "status": "done",
        "files_changed": [
            "./src/a.py",
            "repo-a/src/b.py",
            "repo-a:src\\c.py",
            "repo-b:./src/d.py",
            "/src\\e.py",
        ],
    }
    changed = {
        "repo-a": ["src/a.py", "src/b.py", "src/c.py", "src/e.py"],
        "repo-b": ["src/d.py"],
    }
    assert cross_check_report_diff(report, changed) == {
        "claimed_not_changed": [],
        "changed_not_claimed": [],
    }


def test_cross_check_report_diff_discrepancies_sorted_and_deduplicated() -> None:
    report = {
        "status": "done",
        "files_changed": [
            "src/a.py",
            "./src/ghost.py",
            "src\\ghost.py",
            "repo-a:src/extra.py",
        ],
    }
    changed = {
        "repo-a": ["src/a.py", "src/unreported_b.py"],
        "repo-b": ["src/unreported_a.py"],
    }
    assert cross_check_report_diff(report, changed) == {
        "claimed_not_changed": ["repo-a:src/extra.py", "src/ghost.py"],
        "changed_not_claimed": ["repo-a:src/unreported_b.py", "repo-b:src/unreported_a.py"],
    }


def test_cross_check_report_diff_same_relpath_across_repos() -> None:
    report = {
        "status": "done",
        "files_changed": ["repo-a:src/shared.py"],
    }
    changed = {
        "repo-a": ["src/shared.py"],
        "repo-b": ["src/shared.py"],
    }
    assert cross_check_report_diff(report, changed) == {
        "claimed_not_changed": [],
        "changed_not_claimed": ["repo-b:src/shared.py"],
    }


def test_executor_rule_includes_circuit_breaker_and_report_contract() -> None:
    rule = load_executor_rule()
    assert "连续失败 2 次" in rule
    assert '"blocked"' in rule or "status: \"blocked\"" in rule
    assert "castrun-report" in rule
    assert "files_changed" in rule
    assert "commands_run" in rule
    assert "notes" in rule
    assert "castrun-ask" in rule
