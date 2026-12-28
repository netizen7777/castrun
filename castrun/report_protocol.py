"""Pure-stdlib parser and diff cross-checker for the castrun-report protocol."""

from __future__ import annotations

from collections.abc import Mapping
import json
import re
from typing import Any

VALID_REPORT_STATUSES: frozenset[str] = frozenset({"done", "blocked", "partial"})

# Allowed trailing noise after the closing ``` fence: whitespace and common punctuation.
_TRAILING_NOISE_RE = re.compile(r"[\s.。!！?？,，;；:：)\]）】…—]+\Z")
_OPEN_BACKTICK_FENCE_RE = re.compile(r"^[ \t]*(`{3,})([^`\n]*)$")
_OPEN_TILDE_FENCE_RE = re.compile(r"^[ \t]*(~{3,})([^\n]*)$")
_CLOSE_BACKTICK_FENCE_RE = re.compile(r"^[ \t]*(`{3,})[ \t]*$")
_CLOSE_TILDE_FENCE_RE = re.compile(r"^[ \t]*(~{3,})[ \t]*$")


def _extract_trailing_report_json_block(text: str) -> str | None:
    """Return the JSON body of a strict trailing ```castrun-report fenced block, or None."""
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
    if block_char != "`" or block_info != "castrun-report":
        return None

    return "\n".join(block_body).strip()


def _normalize_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw:
        if isinstance(item, str):
            stripped = item.strip()
            if stripped:
                result.append(stripped)
    return result


def parse_castrun_report(text: str) -> dict[str, Any] | None:
    """Best-effort parser for a strict trailing ```castrun-report JSON block."""
    payload_text = _extract_trailing_report_json_block(text)
    if not payload_text:
        return None

    try:
        data = json.loads(payload_text)
    except (ValueError, TypeError):
        return None

    if not isinstance(data, dict):
        return None

    raw_status = data.get("status")
    if not isinstance(raw_status, str):
        return None
    status = raw_status.strip().lower()
    if status not in VALID_REPORT_STATUSES:
        return None

    raw_notes = data.get("notes")
    notes = raw_notes.strip() if isinstance(raw_notes, str) else ""

    return {
        "status": status,
        "files_changed": _normalize_str_list(data.get("files_changed")),
        "commands_run": _normalize_str_list(data.get("commands_run")),
        "notes": notes,
    }


def _normalize_rel_path(path: str) -> str:
    value = path.strip().replace("\\", "/")
    while value.startswith("./") or value.startswith("/"):
        value = value[2:] if value.startswith("./") else value[1:]
    return value


def _normalize_claimed_path(path: str, known_repos: set[str]) -> str:
    value = _normalize_rel_path(path)
    if ":" in value:
        prefix, rest = value.split(":", 1)
        clean_prefix = prefix.strip().rstrip("/")
        clean_rest = _normalize_rel_path(rest)
        if clean_prefix and clean_rest and (len(clean_prefix) > 1 or clean_prefix in known_repos):
            return f"{clean_prefix}:{clean_rest}"
    return value


def cross_check_report_diff(
    report: Mapping[str, Any] | None,
    changed_files: Mapping[str, list[str]],
) -> dict[str, list[str]]:
    """Compare worker-claimed files_changed against actual repo diff files."""
    if not isinstance(report, Mapping):
        return {"claimed_not_changed": [], "changed_not_claimed": []}

    actual_entries: list[tuple[str, set[str]]] = []
    seen_canonicals: set[str] = set()
    known_repos: set[str] = set()

    for repo_name, paths in (changed_files or {}).items():
        repo_norm = _normalize_rel_path(str(repo_name)).rstrip("/") if repo_name is not None else ""
        if repo_norm:
            known_repos.add(repo_norm)
        for raw_path in paths or []:
            if not isinstance(raw_path, str):
                continue
            rel = _normalize_rel_path(raw_path)
            if not rel:
                continue
            canonical = f"{repo_norm}:{rel}" if repo_norm else rel
            if canonical in seen_canonicals:
                continue
            seen_canonicals.add(canonical)
            aliases = {rel}
            if repo_norm:
                aliases.add(f"{repo_norm}:{rel}")
                aliases.add(f"{repo_norm}/{rel}")
            actual_entries.append((canonical, aliases))

    raw_claimed = _normalize_str_list(report.get("files_changed"))
    claimed_set = {
        norm
        for item in raw_claimed
        if (norm := _normalize_claimed_path(item, known_repos))
    }

    matched_claimed: set[str] = set()
    changed_not_claimed: set[str] = set()

    for canonical, aliases in actual_entries:
        hits = claimed_set & aliases
        if hits:
            matched_claimed.update(hits)
        else:
            changed_not_claimed.add(canonical)

    claimed_not_changed = sorted(claimed_set - matched_claimed)
    return {
        "claimed_not_changed": claimed_not_changed,
        "changed_not_claimed": sorted(changed_not_claimed),
    }


__all__ = [
    "VALID_REPORT_STATUSES",
    "cross_check_report_diff",
    "parse_castrun_report",
]
