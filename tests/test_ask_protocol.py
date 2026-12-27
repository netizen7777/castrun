"""Unit tests for Phase 3 data models, castrun-ask protocol, rules, and locales."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from castrun.ask_protocol import (
    build_ask_prompt_section,
    build_reply_followup_prompt,
    parse_castrun_ask,
    resolve_reply_payload,
)
from castrun.i18n import load_catalog, t
from castrun.models import (
    PlanSpec,
    QuestionOption,
    RunManifest,
    TaskQuestion,
    TaskResult,
    TaskSpec,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

PHASE3_LOCALE_KEYS = (
    "notify.needs_input_title",
    "notify.needs_input_subtitle",
    "notify.needs_input_summary",
    "timeline.needs_input",
    "timeline.user_reply",
    "cli.argparse.reply.help",
    "cli.argparse.reply.run_id",
    "cli.argparse.reply.task_id",
    "cli.argparse.reply.answer",
    "cli.argparse.reply.option",
    "cli.argparse.reply.escalate",
    "cli.argparse.reply.abort",
    "cli.argparse.reply.detach",
    "cli.argparse.reply.json",
    "cli.argparse.cast.allow_ask",
    "cli.reply.sent_live",
    "cli.reply.resumed",
    "cli.reply.spawned",
    "cli.reply.aborted",
    "cli.reply.pending_header",
    "cli.reply.option_recommended",
    "cli.reply.hint_cmd",
    "cli.watch.needs_input",
)


class TestModelsBackwardCompatAndRoundtrip:
    def test_question_option_roundtrip(self) -> None:
        opt = QuestionOption(id="1", label="Use SQLite", recommended=True)
        restored = QuestionOption.from_dict(opt.to_dict())
        assert restored == opt

        default_opt = QuestionOption.from_dict({"id": "2", "label": "Use Postgres"})
        assert default_opt.recommended is False

    def test_task_question_roundtrip(self) -> None:
        q = TaskQuestion(
            ask_id="ask-1",
            round=1,
            question="Choose storage backend?",
            context="Both SQLite and Postgres adapters exist.",
            options=[
                QuestionOption(id="1", label="SQLite", recommended=True),
                QuestionOption(id="2", label="Postgres", recommended=False),
            ],
            allow_free_text=True,
            asked_at="2026-12-27T05:00:00Z",
            answer="SQLite",
            selected_option="1",
            replied_at="2026-12-27T05:05:00Z",
            replied_by="cli",
        )
        payload = q.to_dict()
        restored = TaskQuestion.from_dict(payload)
        assert restored == q

    def test_task_spec_legacy_and_new_fields(self) -> None:
        legacy = {
            "id": "task-1",
            "prompt": "Implement feature",
            "workspace": "sample-app",
        }
        spec = TaskSpec.from_dict(legacy)
        assert spec.allow_ask is None
        assert spec.max_asks == 3

        explicit = {
            **legacy,
            "allow_ask": True,
            "max_asks": 0,
        }
        spec_zero = TaskSpec.from_dict(explicit)
        assert spec_zero.allow_ask is True
        assert spec_zero.max_asks == 0

        negative = {
            **legacy,
            "allow_ask": False,
            "max_asks": -5,
        }
        spec_neg = TaskSpec.from_dict(negative)
        assert spec_neg.allow_ask is False
        assert spec_neg.max_asks == 0

        roundtripped = TaskSpec.from_dict(spec_zero.to_dict())
        assert roundtripped.allow_ask is True
        assert roundtripped.max_asks == 0

    def test_task_result_legacy_and_new_fields(self) -> None:
        legacy = {
            "task_id": "task-1",
            "status": "completed",
            "worker": "codex",
            "model": "default",
        }
        result = TaskResult.from_dict(legacy)
        assert result.pending_question is None
        assert result.ask_history == []
        assert result.ask_count == 0

        q1 = TaskQuestion(
            ask_id="ask-1",
            round=1,
            question="Confirm migration strategy?",
            options=[QuestionOption(id="1", label="Zero-downtime", recommended=True)],
            asked_at="2026-12-27T05:00:00Z",
            answer="Zero-downtime",
            selected_option="1",
            replied_at="2026-12-27T05:01:00Z",
            replied_by="monitor",
        )
        q2 = TaskQuestion(
            ask_id="ask-2",
            round=2,
            question="Keep legacy endpoint?",
            asked_at="2026-12-27T05:02:00Z",
        )
        rich = TaskResult(
            task_id="task-1",
            status="needs_input",
            worker="codex",
            model="default",
            pending_question=q2,
            ask_history=[q1],
            ask_count=2,
        )
        restored = TaskResult.from_dict(rich.to_dict())
        assert restored.pending_question == q2
        assert restored.ask_history == [q1]
        assert restored.ask_count == 2

    def test_run_manifest_roundtrip_preserves_questions(self) -> None:
        q = TaskQuestion(
            ask_id="ask-1",
            round=1,
            question="Proceed with breaking schema change?",
            options=[QuestionOption(id="1", label="Yes"), QuestionOption(id="2", label="No")],
            allow_free_text=False,
            asked_at="2026-12-27T05:00:00Z",
        )
        manifest = RunManifest(
            run_id="run-001",
            run_name="sample-run",
            status="needs_input",
            created_at="2026-12-27T04:55:00Z",
            updated_at="2026-12-27T05:00:00Z",
            plan=PlanSpec(
                run_name="sample-run",
                tasks=[
                    TaskSpec(
                        id="t1",
                        prompt="Update schema",
                        workspace="sample-app",
                        allow_ask=True,
                        max_asks=2,
                    )
                ],
            ),
            results={
                "t1": TaskResult(
                    task_id="t1",
                    status="needs_input",
                    worker="codex",
                    model="default",
                    pending_question=q,
                    ask_count=1,
                )
            },
        )
        raw = json.loads(json.dumps(manifest.to_dict()))
        restored = RunManifest.from_dict(raw)
        assert restored.plan.tasks[0].allow_ask is True
        assert restored.plan.tasks[0].max_asks == 2
        assert restored.results["t1"].pending_question == q
        assert restored.results["t1"].ask_count == 1


class TestParseCastrunAsk:
    def test_parses_valid_trailing_block_with_object_options(self) -> None:
        reply = (
            "I found two conflicting auth configurations in sample-app.\n\n"
            "```castrun-ask\n"
            "{\n"
            '  "question": "Which auth flow should we keep?",\n'
            '  "context": "OAuth2 and API key middlewares both bind /v1/login.",\n'
            '  "options": [\n'
            '    {"id": "oauth", "label": "Keep OAuth2 only", "recommended": true},\n'
            '    {"label": "Keep both behind feature flag"}\n'
            "  ],\n"
            '  "allow_free_text": false\n'
            "}\n"
            "```\n"
        )
        parsed = parse_castrun_ask(reply, ask_round=2)
        assert parsed is not None
        assert parsed.ask_id == "ask-2"
        assert parsed.round == 2
        assert parsed.question == "Which auth flow should we keep?"
        assert parsed.context == "OAuth2 and API key middlewares both bind /v1/login."
        assert parsed.allow_free_text is False
        assert parsed.asked_at.endswith("Z")
        assert parsed.options == [
            QuestionOption(id="oauth", label="Keep OAuth2 only", recommended=True),
            QuestionOption(id="2", label="Keep both behind feature flag", recommended=False),
        ]

    def test_parses_string_options_and_caps_at_six(self) -> None:
        options = [f"Option {i}" for i in range(1, 9)]
        payload = json.dumps({"question": "Pick one", "options": options})
        reply = f"Need confirmation.\n```castrun-ask\n{payload}\n```。"
        parsed = parse_castrun_ask(
            reply,
            ask_round=1,
            ask_id="custom-id",
            asked_at="2026-12-27T06:00:00Z",
        )
        assert parsed is not None
        assert parsed.ask_id == "custom-id"
        assert parsed.asked_at == "2026-12-27T06:00:00Z"
        assert parsed.allow_free_text is True
        assert len(parsed.options) == 6
        assert [o.id for o in parsed.options] == ["1", "2", "3", "4", "5", "6"]
        assert [o.label for o in parsed.options] == options[:6]

    def test_handles_crlf_and_trailing_punctuation(self) -> None:
        reply = 'Checking config.\r\n```castrun-ask\r\n{"question": "Confirm port?"}\r\n```\r\n  .  \r\n'
        parsed = parse_castrun_ask(reply)
        assert parsed is not None
        assert parsed.question == "Confirm port?"

    def test_ignores_mid_body_example_followed_by_prose(self) -> None:
        reply = (
            "Here is how the protocol looks:\n\n"
            "```castrun-ask\n"
            '{"question": "Example only?"}\n'
            "```\n\n"
            "All tests pass and the task is complete."
        )
        assert parse_castrun_ask(reply) is None

    def test_ignores_mid_body_example_followed_by_other_code_block(self) -> None:
        reply = (
            "Example ask block:\n"
            "```castrun-ask\n"
            '{"question": "Not trailing"}\n'
            "```\n\n"
            "Final diff snippet:\n"
            "```python\n"
            "print('done')\n"
            "```\n"
        )
        assert parse_castrun_ask(reply) is None

    def test_ignores_nested_example_inside_four_backtick_fence(self) -> None:
        reply = (
            "Documentation update:\n"
            "````markdown\n"
            "```castrun-ask\n"
            '{"question": "Nested example?"}\n'
            "```\n"
            "````\n"
        )
        assert parse_castrun_ask(reply) is None

    def test_parses_only_final_block_when_example_appears_earlier(self) -> None:
        reply = (
            "Protocol sample:\n"
            "```castrun-ask\n"
            '{"question": "Earlier sample"}\n'
            "```\n\n"
            "Actual blocker:\n"
            "```castrun-ask\n"
            '{"question": "Real blocker question?"}\n'
            "```\n"
        )
        parsed = parse_castrun_ask(reply)
        assert parsed is not None
        assert parsed.question == "Real blocker question?"

    @pytest.mark.parametrize(
        "bad_reply",
        [
            "",
            "Plain text without fences",
            "```castrun-ask\n{invalid json\n```",
            '```castrun-ask\n["not", "an", "object"]\n```',
            '```castrun-ask\n{"context": "missing question"}\n```',
            '```castrun-ask\n{"question": "   "}\n```',
            '```castrun-ask\n{"question": 123}\n```',
        ],
    )
    def test_returns_none_for_invalid_payloads(self, bad_reply: str) -> None:
        assert parse_castrun_ask(bad_reply) is None


class TestPromptBuildersAndReplyResolution:
    def test_build_ask_prompt_section_respects_budget(self) -> None:
        assert build_ask_prompt_section(max_asks=0, ask_count=0) == ""
        assert build_ask_prompt_section(max_asks=-1, ask_count=0) == ""
        assert build_ask_prompt_section(max_asks=2, ask_count=2) == ""
        assert build_ask_prompt_section(max_asks=2, ask_count=3) == ""

        section = build_ask_prompt_section(max_asks=3, ask_count=1)
        assert "castrun-ask" in section
        assert "2" in section
        # Must never falsely trigger parse_castrun_ask on itself.
        assert parse_castrun_ask(section) is None

    def test_resolve_reply_payload_option_and_free_text(self) -> None:
        q = TaskQuestion(
            ask_id="ask-1",
            round=1,
            question="Choose DB?",
            options=[
                QuestionOption(id="1", label="PostgreSQL", recommended=True),
                QuestionOption(id="2", label="SQLite"),
            ],
            allow_free_text=True,
        )
        text, selected = resolve_reply_payload(q, option_id="1")
        assert text == "PostgreSQL"
        assert selected == "1"

        merged, selected2 = resolve_reply_payload(
            q, option_id="2", answer="Use WAL mode"
        )
        assert selected2 == "2"
        assert "SQLite" in merged
        assert "Use WAL mode" in merged

        free_text, selected_none = resolve_reply_payload(q, answer="  Use DuckDB  ")
        assert free_text == "Use DuckDB"
        assert selected_none is None

    def test_resolve_reply_payload_validation_errors(self) -> None:
        strict_q = TaskQuestion(
            ask_id="ask-1",
            round=1,
            question="Pick one?",
            options=[QuestionOption(id="1", label="Alpha")],
            allow_free_text=False,
        )
        with pytest.raises(ValueError):
            resolve_reply_payload(strict_q)
        with pytest.raises(ValueError):
            resolve_reply_payload(strict_q, answer="   ", option_id="   ")
        with pytest.raises(ValueError):
            resolve_reply_payload(strict_q, option_id="99")
        with pytest.raises(ValueError):
            resolve_reply_payload(strict_q, answer="Custom answer")

        # When allow_free_text=False but options is empty, free text is allowed.
        no_opt_q = TaskQuestion(
            ask_id="ask-2",
            round=1,
            question="Provide API endpoint?",
            options=[],
            allow_free_text=False,
        )
        ans, sel = resolve_reply_payload(no_opt_q, answer="https://api.example.com")
        assert ans == "https://api.example.com"
        assert sel is None

    def test_build_reply_followup_prompt_normal_and_final(self) -> None:
        q = TaskQuestion(
            ask_id="ask-1",
            round=1,
            question="Which cache backend?",
            options=[QuestionOption(id="1", label="Redis", recommended=True)],
            selected_option="1",
            answer="Redis\n补充说明：TTL 设为 300s",
        )
        followup = build_reply_followup_prompt(q, remaining_asks=2)
        assert "Redis" in followup
        assert "TTL 设为 300s" in followup
        assert "2" in followup

        final_followup = build_reply_followup_prompt(q, remaining_asks=0)
        assert "Redis" in final_followup
        assert "不再接受" in final_followup or "no further" in final_followup.lower()


class TestRulesAndLocales:
    def test_executor_rules_mentions_castrun_ask(self) -> None:
        rules_text = (REPO_ROOT / "castrun" / "rules" / "executor.md").read_text(
            encoding="utf-8"
        )
        assert "castrun-ask" in rules_text

    def test_phase3_locale_keys_present_in_both_languages(self) -> None:
        zh = load_catalog("zh-CN")
        en = load_catalog("en")
        for key in PHASE3_LOCALE_KEYS:
            assert key in zh, f"Missing key in zh-CN.json: {key}"
            assert key in en, f"Missing key in en.json: {key}"
            assert zh[key].strip()
            assert en[key].strip()

        # Verify formatted output renders cleanly without leftover placeholders
        rendered_zh = t(
            "cli.reply.pending_header",
            lang="zh-CN",
            task_id="t1",
            round=1,
            question="Continue?",
        )
        rendered_en = t(
            "cli.reply.pending_header",
            lang="en",
            task_id="t1",
            round=1,
            question="Continue?",
        )
        assert "t1" in rendered_zh and "Continue?" in rendered_zh
        assert "t1" in rendered_en and "Continue?" in rendered_en
