"""Pure-stdlib parser and prompt builders for the castrun-ask protocol."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any

from .models import QuestionOption, TaskQuestion

MAX_ASK_OPTIONS = 6

# Allowed trailing noise after the closing ``` fence: whitespace and common punctuation.
_TRAILING_NOISE_RE = re.compile(r"[\s.。!！?？,，;；:：)\]）】…—]+\Z")
_OPEN_BACKTICK_FENCE_RE = re.compile(r"^[ \t]*(`{3,})([^`\n]*)$")
_OPEN_TILDE_FENCE_RE = re.compile(r"^[ \t]*(~{3,})([^\n]*)$")
_CLOSE_BACKTICK_FENCE_RE = re.compile(r"^[ \t]*(`{3,})[ \t]*$")
_CLOSE_TILDE_FENCE_RE = re.compile(r"^[ \t]*(~{3,})[ \t]*$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_trailing_ask_json_block(text: str) -> str | None:
    """Return the JSON body of a strict trailing ```castrun-ask fenced block, or None."""
    if not isinstance(text, str) or not text.strip():
        return None

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    trimmed = _TRAILING_NOISE_RE.sub("", normalized)
    if not trimmed:
        return None

    lines = trimmed.split("\n")
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_info = ""
    body_lines: list[str] = []
    last_block: tuple[str, str, list[str], int] | None = None

    for idx, line in enumerate(lines):
        if not in_fence:
            m = _OPEN_BACKTICK_FENCE_RE.match(line)
            if m:
                in_fence = True
                fence_char = "`"
                fence_len = len(m.group(1))
                fence_info = m.group(2).strip()
                body_lines = []
                continue
            m = _OPEN_TILDE_FENCE_RE.match(line)
            if m:
                in_fence = True
                fence_char = "~"
                fence_len = len(m.group(1))
                fence_info = m.group(2).strip()
                body_lines = []
                continue
        else:
            close_re = _CLOSE_BACKTICK_FENCE_RE if fence_char == "`" else _CLOSE_TILDE_FENCE_RE
            cm = close_re.match(line)
            if cm and len(cm.group(1)) >= fence_len:
                last_block = (fence_char, fence_info, body_lines, idx)
                in_fence = False
                fence_char = ""
                fence_len = 0
                fence_info = ""
                body_lines = []
                continue
            body_lines.append(line)

    if in_fence or last_block is None:
        return None

    block_char, block_info, block_body, end_line_idx = last_block
    if end_line_idx != len(lines) - 1:
        return None
    if block_char != "`" or block_info != "castrun-ask":
        return None

    return "\n".join(block_body).strip()


def _normalize_options(raw_options: Any) -> list[QuestionOption]:
    if not isinstance(raw_options, list):
        return []

    options: list[QuestionOption] = []
    seen_ids: set[str] = set()
    for item in raw_options:
        if len(options) >= MAX_ASK_OPTIONS:
            break
        auto_id = str(len(options) + 1)
        if isinstance(item, str):
            label = item.strip()
            if not label:
                continue
            opt_id = auto_id
            while opt_id in seen_ids:
                opt_id = str(int(opt_id) + 1)
            seen_ids.add(opt_id)
            options.append(QuestionOption(id=opt_id, label=label, recommended=False))
        elif isinstance(item, dict):
            raw_label = item.get("label")
            if not isinstance(raw_label, str) or not raw_label.strip():
                continue
            raw_id = item.get("id")
            if raw_id is not None and not isinstance(raw_id, bool) and str(raw_id).strip():
                opt_id = str(raw_id).strip()
            else:
                opt_id = auto_id
            if opt_id in seen_ids:
                candidate = len(options) + 1
                while str(candidate) in seen_ids:
                    candidate += 1
                opt_id = str(candidate)
            seen_ids.add(opt_id)
            recommended = bool(item.get("recommended", False))
            options.append(
                QuestionOption(
                    id=opt_id,
                    label=raw_label.strip(),
                    recommended=recommended,
                )
            )
    return options


def parse_castrun_ask(
    text: str,
    *,
    ask_round: int = 1,
    ask_id: str | None = None,
    asked_at: str | None = None,
) -> TaskQuestion | None:
    """Parse a strict trailing ```castrun-ask JSON block from a Worker reply."""
    payload_text = _extract_trailing_ask_json_block(text)
    if not payload_text:
        return None

    try:
        data = json.loads(payload_text)
    except (ValueError, TypeError):
        return None

    if not isinstance(data, dict):
        return None

    raw_question = data.get("question")
    if not isinstance(raw_question, str) or not raw_question.strip():
        return None

    raw_context = data.get("context")
    context = raw_context.strip() if isinstance(raw_context, str) else ""

    options = _normalize_options(data.get("options"))
    raw_aft = data.get("allow_free_text")
    allow_free_text = True if raw_aft is None else bool(raw_aft)

    round_num = max(1, int(ask_round))
    resolved_ask_id = (
        ask_id.strip() if isinstance(ask_id, str) and ask_id.strip() else f"ask-{round_num}"
    )
    resolved_asked_at = (
        asked_at.strip() if isinstance(asked_at, str) and asked_at.strip() else _utc_now_iso()
    )

    return TaskQuestion(
        ask_id=resolved_ask_id,
        round=round_num,
        question=raw_question.strip(),
        context=context,
        options=options,
        allow_free_text=allow_free_text,
        asked_at=resolved_asked_at,
    )


def build_ask_prompt_section(*, max_asks: int, ask_count: int) -> str:
    """Build the task prompt protocol instructions for blocking Worker questions."""
    if max_asks <= 0 or ask_count >= max_asks:
        return ""
    remaining = max_asks - ask_count
    return (
        "## 阻塞提问协议（castrun-ask）\n"
        f"- 本任务最多可向用户提问 {max_asks} 次（当前剩余 {remaining} 次）。\n"
        "- 常规实现细节、命名、目录组织与默认策略必须按仓库既有惯例自主决定，不要为了小事暂停提问。\n"
        "- 仅在遇到以下真正阻塞时才允许提问：需求存在硬冲突、涉及不可逆高风险变更需要拍板、或缺少仓库之外的关键信息。\n"
        "- 如确需提问，请在回复最末尾输出唯一一个 ` ```castrun-ask ` JSON 代码块（闭合围栏后不得追加正文）并立即停止本回合，等待用户答复：\n"
        "```castrun-ask\n"
        '{"question": "需拍板的具体问题", "context": "可选背景说明", "options": [{"id": "1", "label": "推荐方案", "recommended": true}, {"id": "2", "label": "备选方案"}], "allow_free_text": true}\n'
        "```\n"
        "- `options` 可选（最多 6 项）；不要在普通回复正文中夹带 `castrun-ask` 代码块。"
    )


def resolve_reply_payload(
    question: TaskQuestion,
    *,
    answer: str | None = None,
    option_id: str | None = None,
) -> tuple[str, str | None]:
    """Validate and merge option_id and free-text answer into (resolved_text, selected_option_id)."""
    clean_opt = (
        str(option_id).strip()
        if option_id is not None and not isinstance(option_id, bool)
        else ""
    )
    clean_ans = answer.strip() if isinstance(answer, str) else ""

    if not clean_opt and not clean_ans:
        raise ValueError("Reply requires either a non-empty option_id or answer.")

    if clean_opt:
        matched = next((opt for opt in question.options if opt.id == clean_opt), None)
        if matched is None:
            valid = ", ".join(opt.id for opt in question.options) or "none"
            raise ValueError(f"Unknown option_id '{clean_opt}'; available options: {valid}")
        if clean_ans:
            merged = f"{matched.label}\n补充说明：{clean_ans}"
        else:
            merged = matched.label
        return merged, matched.id

    if not question.allow_free_text and question.options:
        raise ValueError(
            "Free-text reply is not allowed for this question; select one of the available options."
        )
    return clean_ans, None


def build_reply_followup_prompt(question: TaskQuestion, *, remaining_asks: int) -> str:
    """Build the follow-up prompt sent to resume the Worker session with the user's reply."""
    lines: list[str] = ["## 用户回复（继续执行）"]
    if question.question.strip():
        lines.append(f"- 原问题：{question.question.strip()}")

    selected_opt: QuestionOption | None = None
    if question.selected_option:
        selected_opt = next(
            (opt for opt in question.options if opt.id == question.selected_option),
            None,
        )
        if selected_opt is not None:
            lines.append(f"- 选定方案：[{selected_opt.id}] {selected_opt.label}")
        else:
            lines.append(f"- 选定方案：{question.selected_option}")

    clean_answer = question.answer.strip() if isinstance(question.answer, str) else ""
    if clean_answer:
        if selected_opt is None or clean_answer != selected_opt.label.strip():
            lines.append(f"- 回复内容：{clean_answer}")

    if remaining_asks <= 0:
        lines.append(
            "- 重要约束：本轮为最后一次用户回复，后续不再接受任何 `castrun-ask` 提问；请基于上述决策自主完成全部剩余工作并收尾。"
        )
    else:
        lines.append(
            f"- 请基于上述回复继续推进并完成任务（本任务剩余可提问次数：{remaining_asks}）。"
        )

    return "\n".join(lines)


__all__ = [
    "MAX_ASK_OPTIONS",
    "build_ask_prompt_section",
    "build_reply_followup_prompt",
    "parse_castrun_ask",
    "resolve_reply_payload",
]
