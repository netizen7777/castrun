"""Command-line interface (`castrun`) for B1 orchestration."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from . import platform_utils
from .audit import (
    audit_conversation,
    audit_runs,
    current_context_tokens,
    format_audit,
    format_runs_audit,
)
from .cast import (
    CastError,
    PANEL_INLINE_MEMBER_CHAR_LIMIT,
    PANEL_INLINE_TOTAL_CHAR_LIMIT,
    format_cast_sandbox_summary,
    format_cast_show,
    run_cast,
    run_cast_panel,
)
from .config import (
    atomic_write_json,
    get_runs_dir,
    init_default_config,
    init_origin_config,
    load_config,
    parse_jsonc,
    resolve_role_label,
)
from .context_adapters import analyze_plan_risks, split_plan_risks
from .doctor import format_doctor_report, run_doctor
from .engine import DispatcherEngine, _tasks_to_rerun, adapt_npx_command, validate_dev_server_url
from .i18n import get_runtime_lang, normalize_lang, set_runtime_lang, t
from .installer import (
    DEFAULT_REPO,
    InstallerError,
    SUPPORTED_IDE_TARGETS,
    install_ide_extension,
    install_release,
    list_releases,
    rollback_release,
    sync_skills,
    uninstall_runtime,
)
from .migrate import format_migration_report, migrate_origins
from .monitor_config import load_monitor_config, save_monitor_config
from .models import PlanSpec, QuotaSnapshot, RouteDecision, TaskSpec
from .notify import notify_run_complete
from .origin import is_antigravity_ide, resolve_origin
from .overlay_hosts import (
    authorize_overlay_host,
    get_overlay_diagnostics,
    start_overlay_daemon,
    stop_overlay_daemon,
)
from .planner import build_planner_plan, validate_serial_exec_plan
from .quota import (
    clear_quota_state,
    get_quota_snapshot,
    is_worker_binary_available,
    run_agy_login,
    set_manual_quota,
)
from .registry import discover_agents, load_agents_registry
from .run_guard import (
    WorkspaceConflict,
    WorkspaceConflictError,
    collect_direct_write_repos,
    find_active_workspace_conflicts,
)
from .runtime_env import maybe_warn_source_prod_home, restore_home_backup
from .scenes import get_scene, reset_scene_prefs, set_scene_pref
from .security import set_writes_paused
from .store import RunStore, make_run_id
from .timeline import _compute_live_elapsed, list_runs
from .toolchain_probe import format_toolchain_facts_markdown, probe_repo_toolchains
from .usage import has_token_usage, summarize_run_usage
from .workspace import resolve_target

TERMINAL_RUN_STATUSES = ("completed", "completed_with_errors", "failed", "partial")
HANDOFF_LARGE_DIFF_FILES = 8
HANDOFF_LARGE_DIFF_BYTES = 16_384
HANDOFF_LARGE_DIFF_LINES = 300
_ORIG_ENGINE_RUN_PLAN = DispatcherEngine.run_plan


def _is_pid_alive(pid: int | None) -> bool:
    if pid is None:
        return False
    return platform_utils.pid_alive(pid)


def _load_plan(path_str: str) -> PlanSpec:
    p = Path(path_str).expanduser().resolve()
    data = parse_jsonc(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Plan file {p} must contain a JSON object")
    return PlanSpec.from_dict(data)


def _format_quota_summary(quota: QuotaSnapshot) -> str:
    parts: list[str] = []
    if quota.agy_groups:
        for g in quota.agy_groups:
            b_str = ", ".join(f"{b.window}:{b.remaining_fraction:.0%}" for b in g.buckets)
            parts.append(f"AGY[{g.name}]({b_str})")
    elif quota.agy_error:
        parts.append(t("cli.quota.agy_probe_failed", error=quota.agy_error))
    else:
        parts.append(t("cli.quota.agy_unsampled"))

    parts.append(t("cli.quota.cursor_manual_level", level=quota.cursor_level))
    gemini_state = (
        t("cli.status.available")
        if is_worker_binary_available("gemini-cli")
        else t("cli.status.not_installed")
    )
    parts.append(f"GeminiCLI[{gemini_state}]")
    if quota.cooldowns:
        cd = ", ".join(quota.cooldowns.keys())
        parts.append(t("cli.quota.cooldowns", workers=cd))
    return " | ".join(parts)


def _format_role_cell(
    task: TaskSpec,
    route: RouteDecision,
    roles_cfg: dict[str, Any],
) -> str:
    role_id = (route.role or task.role or "").strip()
    if not role_id:
        return "-"
    raw_label = (route.role_label or "").strip()
    if not raw_label:
        raw_label = str((roles_cfg.get(role_id) or {}).get("label") or "").strip()
    role_label = resolve_role_label(role_id, raw_label)
    if role_label and role_label != role_id:
        return f"{role_label} ({role_id})"
    return f"`{role_id}`"


def _format_preview_markdown(
    plan: PlanSpec,
    quota: QuotaSnapshot,
    routes: list[RouteDecision],
    config: dict[str, Any] | None = None,
) -> str:
    cfg = config if config is not None else load_config()
    roles_cfg = cfg.get("roles") or {}
    task_map = {t_spec.id: t_spec for t_spec in plan.tasks}
    lines: list[str] = [
        t("cli.preview.title", run_name=plan.run_name),
        t("cli.preview.quota_status", summary=_format_quota_summary(quota)),
        "",
        t("cli.preview.table_header"),
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in routes:
        task_spec = task_map[r.task_id]
        role_str = _format_role_cell(task_spec, r, roles_cfg)
        iso_label = (
            t("cli.preview.isolation_auto_upgraded", isolation=r.isolation)
            if r.auto_upgraded_worktree
            else r.isolation
        )
        repos_str = ", ".join(r.write_repos) or "-"
        shown_verify = task_spec.verify_cmd
        if shown_verify and r.primary_repo:
            shown_verify = adapt_npx_command(shown_verify, r.primary_repo)
        verify_str = f"`{shown_verify}`" if shown_verify else "-"
        lines.append(
            f"| `{r.task_id}` | {role_str} | `{task_spec.workspace}` | `{repos_str}` | `{r.track}` | "
            f"`{iso_label}` | **{r.worker}** | `{r.model}` | {verify_str} | {r.reason} |"
        )
    return "\n".join(lines)


def _context_warning(config: dict[str, Any], caller_conv: str | None) -> str | None:
    """Warn when the calling Antigravity session context is large (cache-expiry risk)."""
    threshold = int(config.get("handoff", {}).get("context_warn_tokens", 100_000))
    try:
        cid, tokens = current_context_tokens(caller_conv)
    except Exception:
        return None
    if tokens >= threshold:
        return t("cli.preview.context_warning", cid=cid, tokens=tokens, threshold=threshold)
    return None


_QA_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_QA_NEGATIVE_ISSUE_RE = re.compile(
    r"(?:无阻塞|没有阻塞|未阻塞|0\s*个?阻塞|无缺陷|没有缺陷|未发现缺陷|0\s*个?缺陷|零缺陷|无失败|0\s*失败|"
    r"\bno\s+(?:blockers?|defects?|issues?|failures?)\b|\b0\s+(?:blockers?|defects?|issues?|failures?)\b)",
    re.IGNORECASE,
)
_QA_ISSUE_SIGNAL_RE = re.compile(
    r"(?:阻塞|登录门禁|验证码|缺陷|\bD\d{2,}\b|未通过|不通过|失败|\bblocked\b|\bblocker\b|\bdefect\b|\bfailed?\b)",
    re.IGNORECASE,
)


def _norm_rel_path(path_str: str) -> str:
    norm = str(path_str).replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_qa_artifact_path(path_str: str) -> bool:
    norm = _norm_rel_path(path_str)
    return norm.startswith(".qa-artifacts/") or "/.qa-artifacts/" in norm


def _qa_result_has_issue(res: Any) -> bool:
    if res is None:
        return False
    if res.status != "completed" or bool(res.error):
        return True
    if res.verify_exit_code is not None and res.verify_exit_code != 0:
        return True
    summary = str(res.response_summary or "")
    if not summary:
        return False
    cleaned = _QA_NEGATIVE_ISSUE_RE.sub("", summary)
    return bool(_QA_ISSUE_SIGNAL_RE.search(cleaned))


def _extract_qa_artifact_paths(res: Any) -> tuple[list[str], list[str]]:
    """Extract (report_paths, screenshot_or_artifact_dirs) from a TaskResult's changed_files."""
    reports: list[str] = []
    screenshot_dirs: list[str] = []
    fallback_dirs: list[str] = []
    if res is None:
        return reports, screenshot_dirs

    def _append_unique(target: list[str], value: str) -> None:
        if value and value not in target:
            target.append(value)

    for repo_name, files in (res.changed_files or {}).items():
        for raw in files or []:
            norm = _norm_rel_path(raw)
            if not _is_qa_artifact_path(norm):
                continue
            display = f"{repo_name}:{norm}" if repo_name else norm
            parent = norm.rsplit("/", 1)[0] if "/" in norm else norm
            parent_display = f"{repo_name}:{parent}/" if repo_name else f"{parent}/"
            if norm.endswith("/report.md") or norm == "report.md":
                _append_unique(reports, display)
                _append_unique(fallback_dirs, parent_display)
                continue
            ext = Path(norm).suffix.lower()
            if ext in _QA_IMAGE_EXTS or "screenshot" in norm.lower() or "screen" in norm.lower():
                _append_unique(screenshot_dirs, parent_display)
            else:
                _append_unique(fallback_dirs, parent_display)

    return reports, (screenshot_dirs or fallback_dirs)


def _build_qa_handoff_section(manifest: Any) -> list[str]:
    route_roles = {r.task_id: r.role for r in manifest.routes}
    qa_ids: list[str] = []
    seen: set[str] = set()

    for task_spec in manifest.plan.tasks:
        res = manifest.results.get(task_spec.id)
        has_qa_files = bool(
            res
            and any(
                _is_qa_artifact_path(str(f))
                for files in (res.changed_files or {}).values()
                for f in (files or [])
            )
        )
        if task_spec.role == "qa" or route_roles.get(task_spec.id) == "qa" or has_qa_files:
            qa_ids.append(task_spec.id)
            seen.add(task_spec.id)

    for tid, res in manifest.results.items():
        if tid in seen:
            continue
        has_qa_files = any(
            _is_qa_artifact_path(str(f))
            for files in (res.changed_files or {}).values()
            for f in (files or [])
        )
        if route_roles.get(tid) == "qa" or has_qa_files:
            qa_ids.append(tid)
            seen.add(tid)

    if not qa_ids:
        return []

    list_sep = t("cli.common.list_sep")
    section: list[str] = ["", t("cli.handoff.qa_title")]
    has_issue = False
    for tid in qa_ids:
        res = manifest.results.get(tid)
        if res is None:
            section.append(t("cli.handoff.qa_pending", task_id=tid))
            continue
        reports, artifact_dirs = _extract_qa_artifact_paths(res)
        report_txt = list_sep.join(f"`{p}`" for p in reports) if reports else t("cli.handoff.qa_no_report")
        dir_txt = list_sep.join(f"`{d}`" for d in artifact_dirs) if artifact_dirs else t("cli.handoff.qa_no_dir")
        section.append(
            t(
                "cli.handoff.qa_item",
                task_id=tid,
                status=res.status,
                duration=res.duration_seconds,
                reports=report_txt,
                dirs=dir_txt,
            )
        )
        if _qa_result_has_issue(res):
            has_issue = True

    if has_issue:
        section.append(t("cli.handoff.qa_review_issue"))
    else:
        section.append(t("cli.handoff.qa_review_ok"))
    return section


def _normalize_pending_question(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if hasattr(raw, "to_dict") and callable(raw.to_dict):
        data = raw.to_dict()
    elif isinstance(raw, dict):
        data = dict(raw)
    else:
        return None
    question = str(data.get("question") or "").strip()
    if not question:
        return None
    return data


def _waiting_needs_input_task_ids(manifest: Any) -> list[str]:
    ordered_plan_ids = [t_spec.id for t_spec in manifest.plan.tasks]
    waiting_ids: list[str] = [
        tid
        for tid in ordered_plan_ids
        if (r := manifest.results.get(tid)) is not None and r.status == "needs_input"
    ]
    for tid, r in manifest.results.items():
        if r.status == "needs_input" and tid not in waiting_ids:
            waiting_ids.append(tid)
    return waiting_ids


def _format_pending_question_lines(
    run_id: str,
    task_id: str,
    pending_question: Any,
    *,
    origin: str | None = None,
    indent: str = "",
) -> list[str]:
    origin_suffix = _origin_flag(origin)
    pq = _normalize_pending_question(pending_question)
    if pq is None:
        return [
            f"{indent}[NEEDS_INPUT] {task_id}",
            f"{indent}  "
            + t(
                "cli.reply.hint_cmd",
                run_id=run_id,
                task_id=task_id,
                origin_suffix=origin_suffix,
            ),
        ]

    round_num = int(pq.get("round") or 1)
    question_text = str(pq.get("question") or "").strip()
    context_text = str(pq.get("context") or "").strip()
    options = pq.get("options") or []

    lines: list[str] = [
        f"{indent}[NEEDS_INPUT] "
        + t(
            "cli.reply.pending_header",
            task_id=task_id,
            round=round_num,
            question=question_text,
        )
    ]
    if context_text:
        lines.append(f"{indent}  Context: {context_text}")

    sample_opt: str | None = None
    first_opt: str | None = None
    for idx, opt in enumerate(options, start=1):
        if isinstance(opt, dict):
            opt_id = str(opt.get("id") or idx)
            opt_label = str(opt.get("label") or "").strip()
            recommended = bool(opt.get("recommended", False))
        else:
            opt_id = str(getattr(opt, "id", idx))
            opt_label = str(getattr(opt, "label", "")).strip()
            recommended = bool(getattr(opt, "recommended", False))
        if first_opt is None:
            first_opt = opt_id
        if recommended and sample_opt is None:
            sample_opt = opt_id
        rec_tag = t("cli.reply.option_recommended") if recommended else ""
        lines.append(f"{indent}  [{opt_id}] {opt_label}{rec_tag}")

    lines.append(
        f"{indent}  "
        + t(
            "cli.reply.hint_cmd",
            run_id=run_id,
            task_id=task_id,
            origin_suffix=origin_suffix,
        )
    )
    chosen_sample = sample_opt or first_opt
    if chosen_sample:
        lines.append(
            f"{indent}  castrun reply {run_id} {task_id} --option {chosen_sample}{origin_suffix}"
        )
    return lines


def _summarize_run_diff_footprint(store: RunStore, manifest: Any) -> tuple[int, int, int]:
    """Return (total_changed_files, total_diff_bytes, total_diff_lines) for a run manifest."""
    total_files = 0
    total_bytes = 0
    total_lines = 0
    seen_paths: set[str] = set()
    for tid, res in manifest.results.items():
        total_files += sum(len(v) for v in (res.changed_files or {}).values())
        raw_path = getattr(res, "diff_path", None)
        if raw_path:
            diff_file = Path(str(raw_path).strip())
        else:
            diff_file = store.task_dir(manifest.run_id, tid) / "diff.patch"
        path_str = str(diff_file)
        if not path_str or path_str in seen_paths:
            continue
        seen_paths.add(path_str)
        try:
            if not diff_file.is_file():
                continue
            raw = diff_file.read_bytes()
        except OSError:
            continue
        total_bytes += len(raw)
        if raw:
            total_lines += raw.count(b"\n") + (0 if raw.endswith(b"\n") else 1)
    return total_files, total_bytes, total_lines


def build_handoff(
    run_id: str,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> str:
    store = RunStore(home_override=home_override, origin=origin)
    manifest = store.load_manifest(run_id)
    ctx_files: list[str] = []
    for task_spec in manifest.plan.tasks:
        for f in task_spec.context_files:
            if f not in ctx_files:
                ctx_files.append(f)

    list_sep = t("cli.common.list_sep")
    is_terminal = manifest.status in TERMINAL_RUN_STATUSES
    effective_origin = manifest.origin or origin
    origin_suffix = _origin_flag(effective_origin)
    lines = [
        t("cli.handoff.header", run_id=run_id, run_name=manifest.run_name, status=manifest.status),
    ]
    waiting_ids = _waiting_needs_input_task_ids(manifest)
    if waiting_ids:
        for tid in waiting_ids:
            res_obj = manifest.results.get(tid)
            pq = res_obj.pending_question if res_obj is not None else None
            if pq is None:
                live = store.load_task_status(run_id, tid) or {}
                pq = live.get("pending_question")
            lines.extend(
                _format_pending_question_lines(
                    run_id,
                    tid,
                    pq,
                    origin=effective_origin,
                )
            )
    if is_terminal:
        for tid, res in manifest.results.items():
            chg_cnt = sum(len(v) for v in res.changed_files.values())
            lines.append(
                t(
                    "cli.handoff.task_summary",
                    task_id=tid,
                    status=res.status,
                    worker=res.worker,
                    model=res.model,
                    changed_count=chg_cnt,
                    verify_exit_code=res.verify_exit_code,
                    duration=res.duration_seconds,
                )
            )
        lines.append(t("cli.handoff.step_inspect_direct", run_id=run_id, origin_suffix=origin_suffix))
        lines.append(t("cli.handoff.step_check_fields", step=2))
        if ctx_files:
            lines.append(
                t("cli.handoff.step_context_files", step=3, files=list_sep.join(f"`{f}`" for f in ctx_files))
            )
        total_files, total_bytes, total_lines = _summarize_run_diff_footprint(store, manifest)
        if (
            total_files >= HANDOFF_LARGE_DIFF_FILES
            or total_bytes >= HANDOFF_LARGE_DIFF_BYTES
            or total_lines >= HANDOFF_LARGE_DIFF_LINES
        ):
            lines.append(
                t(
                    "cli.handoff.large_diff_hint",
                    files=total_files,
                    lines=total_lines,
                    kb=f"{total_bytes / 1024:.1f}",
                )
            )
    else:
        lines.extend(
            [
                t("cli.handoff.step_status_wait", run_id=run_id, origin_suffix=origin_suffix),
                t("cli.handoff.step_inspect_after", run_id=run_id, origin_suffix=origin_suffix),
                t("cli.handoff.step_check_fields", step=3),
            ]
        )
        if ctx_files:
            lines.append(
                t("cli.handoff.step_context_files", step=4, files=list_sep.join(f"`{f}`" for f in ctx_files))
            )
    if manifest.origin == "cursor":
        lines.append(t("cli.handoff.rework_cursor", run_id=run_id, origin_suffix=origin_suffix))
    else:
        lines.append(t("cli.handoff.rework_default", run_id=run_id, origin_suffix=origin_suffix))
    lines.extend(_build_qa_handoff_section(manifest))
    return "\n".join(lines)


def _cmd_origin(args: argparse.Namespace) -> str:
    return resolve_origin(getattr(args, "origin", None))


def _origin_flag(origin: str | None) -> str:
    val = str(origin or "").strip()
    if not val or val == "unknown":
        return ""
    return f" --origin {val}"


def _find_run_in_other_origins(
    run_id: str,
    current_origin: str,
    home_override: Path | str | None = None,
) -> tuple[list[str], bool]:
    """Locate run_id in other origin buckets (or legacy flat runs/) for friendly CLI hints."""
    runs_root = get_runs_dir(home_override, origin=None)
    if not runs_root.is_dir():
        return [], False
    legacy_exists = (runs_root / run_id / "manifest.json").is_file()
    matches: list[str] = []
    for entry in sorted(runs_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name == current_origin:
            continue
        if (entry / run_id / "manifest.json").is_file():
            matches.append(entry.name)
    return matches, legacy_exists


def _format_run_not_found_hint(
    run_id: str,
    command: str,
    current_origin: str,
    home_override: Path | str | None = None,
) -> str:
    other_origins, legacy_exists = _find_run_in_other_origins(
        run_id, current_origin, home_override=home_override
    )
    lines: list[str] = []
    if other_origins:
        joined = ", ".join(other_origins)
        example_origin = other_origins[0]
        lines.append(
            t(
                "cli.error.run_found_in_other_origins",
                origins=joined,
                command=command,
                run_id=run_id,
                example_origin=example_origin,
            )
        )
    if legacy_exists:
        lines.append(t("cli.error.run_found_in_legacy", run_id=run_id))
    return "\n".join(lines)


def _add_origin_arg(parser: argparse.ArgumentParser, *, suppress_default: bool = False) -> None:
    kwargs: dict[str, Any] = {
        "help": t("cli.argparse.common.origin"),
    }
    if suppress_default:
        kwargs["default"] = argparse.SUPPRESS
    parser.add_argument("--origin", **kwargs)


def _add_lang_arg(parser: argparse.ArgumentParser, *, suppress_default: bool = False) -> None:
    kwargs: dict[str, Any] = {
        "help": t("cli.argparse.common.lang"),
    }
    if suppress_default:
        kwargs["default"] = argparse.SUPPRESS
    parser.add_argument("--lang", **kwargs)


def _extract_cli_lang(argv: list[str]) -> str | None:
    """Pre-extract --lang from argv before argparse runs so --help respects it."""
    raw_lang: str | None = None
    has_flag = False
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok == "--":
            break
        if tok == "--prompt":
            idx += 2
            continue
        if tok == "--lang":
            has_flag = True
            if idx + 1 >= len(argv):
                raise ValueError(t("cli.lang.flag_missing_value"))
            raw_lang = argv[idx + 1]
            idx += 2
            continue
        if tok.startswith("--lang="):
            has_flag = True
            raw_lang = tok.split("=", 1)[1]
            idx += 1
            continue
        idx += 1
    if not has_flag:
        return None
    normalized = normalize_lang(raw_lang)
    if normalized is None:
        raise ValueError(t("cli.lang.flag_unsupported", value=repr(raw_lang)))
    return normalized


def _cmd_lang(args: argparse.Namespace) -> int:
    raw = args.language
    if raw is None:
        cfg = load_monitor_config()
        configured = str(cfg["appearance"]["language"])
        effective = get_runtime_lang()
        payload = {"configured": configured, "effective": effective}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(t("cli.lang.current", configured=configured, effective=effective))
        return 0

    cleaned = raw.strip().lower()
    if cleaned == "auto":
        normalized = "auto"
    else:
        normalized = normalize_lang(raw)
        if normalized is None:
            raise ValueError(t("cli.lang.value_unsupported", value=repr(raw)))
    updated = save_monitor_config({"appearance": {"language": normalized}})
    configured = str(updated["appearance"]["language"])
    effective = get_runtime_lang()
    payload = {"configured": configured, "effective": effective}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(t("cli.lang.updated", configured=configured, effective=effective))
    return 0


def _cmd_handoff(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    print(build_handoff(args.run_id, origin=origin))
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    is_runs = bool(getattr(args, "runs", False))
    days = getattr(args, "days", None)
    limit = getattr(args, "limit", None)
    workspace = getattr(args, "workspace", None)
    mode = getattr(args, "mode", None)
    all_origins = bool(getattr(args, "all_origins", False))

    if is_runs and args.conversation_id:
        print(t("cli.audit.runs_conflict_conv"), file=sys.stderr)
        return 2

    if not is_runs:
        runs_only_flags: list[str] = []
        if days is not None:
            runs_only_flags.append("--days")
        if limit is not None:
            runs_only_flags.append("--limit")
        if workspace is not None:
            runs_only_flags.append("--workspace")
        if mode is not None:
            runs_only_flags.append("--mode")
        if all_origins:
            runs_only_flags.append("--all-origins")
        if runs_only_flags:
            print(
                t("cli.audit.runs_flag_requires_runs", flags=", ".join(runs_only_flags)),
                file=sys.stderr,
            )
            return 2
    else:
        if days is not None and days <= 0:
            print(
                t("cli.audit.invalid_positive_int", flag="--days", value=days),
                file=sys.stderr,
            )
            return 2
        if limit is not None and limit <= 0:
            print(
                t("cli.audit.invalid_positive_int", flag="--limit", value=limit),
                file=sys.stderr,
            )
            return 2
        report = audit_runs(
            origin=origin,
            all_origins=all_origins,
            days=days,
            limit=limit,
            workspace=workspace,
            mode=mode or "all",
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_runs_audit(report))
        return 0

    conv = args.conversation_id
    if not conv:
        from .audit import latest_conversation_id

        conv = latest_conversation_id()
        if not conv:
            print(t("cli.audit.no_transcript"))
            return 1
    report = audit_conversation(conv, invalidation_threshold=args.threshold, origin=origin)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_audit(report))
    return 0


SCOUT_TEMPLATE = (
    "你是只读代码调研员（Scout）。**禁止修改任何文件**。请通读相关源码后，输出不超过 3KB 的结构化摘要：\n"
    "1. 相关文件路径 + 行号 + 关键符号/函数；\n"
    "2. 调用链 / 数据流（用箭头列出）；\n"
    "3. 接口字段 / 配置映射（字段名、类型、来源）；\n"
    "4. 风险点与待确认问题。\n"
    "不要粘贴大段源码，只给 `path:line` 引用与一句话说明。\n\n## 调研问题\n"
)


def _cmd_scout(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    if DispatcherEngine.run_plan is not _ORIG_ENGINE_RUN_PLAN:
        prompt = SCOUT_TEMPLATE + args.question
        task = TaskSpec(
            id="scout",
            prompt=prompt,
            workspace=args.workspace,
            read_only=True,
            profile="fast",
            role="scout",
            timeout_seconds=args.timeout,
            context_files=list(args.context or []),
        )
        plan = PlanSpec(run_name=f"scout-{args.workspace}", tasks=[task])
        engine = DispatcherEngine(origin=origin)
        manifest = engine.run_plan(plan, run_id=make_run_id(plan.run_name), origin=origin)
        res = manifest.results.get("scout")
        if res is None:
            print(t("cli.scout.no_result"))
            return 1
        print(f"Run `{manifest.run_id}` — {res.status} ({res.worker}:{res.model}, {res.duration_seconds}s)")
        print(res.response_summary or res.error or t("cli.common.empty"))
        return 0 if res.status == "completed" else 1

    payload = run_cast(
        "scout",
        args.workspace,
        args.question,
        context_files=list(args.context or []),
        timeout_seconds=args.timeout,
        origin=origin,
    )
    print(
        f"Run `{payload['run_id']}` — {payload['status']} "
        f"({payload['worker']}:{payload['model']}, {payload['duration_seconds']}s)"
    )
    print(payload.get("response_summary") or payload.get("response") or t("cli.common.empty"))
    return 0 if payload.get("status") == "completed" else 1


def _cast_usage_text() -> str:
    return t("cli.cast.usage")


def _split_leading_origin(tokens: list[str]) -> tuple[list[str], list[str]]:
    """Extract leading --origin flags placed before the cast sub-action."""
    lifted: list[str] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--origin" and idx + 1 < len(tokens):
            lifted.extend([tok, tokens[idx + 1]])
            idx += 2
            continue
        if tok.startswith("--origin="):
            lifted.append(tok)
            idx += 1
            continue
        break
    return lifted, tokens[idx:]


def _parse_cast_model_overrides(raw_items: list[str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in raw_items or []:
        for chunk in str(item).split(","):
            part = chunk.strip()
            if not part:
                continue
            sep = ":" if ":" in part else ("=" if "=" in part else "")
            if not sep:
                raise ValueError(f"Invalid --model mapping {part!r}; expected 'worker:model'")
            w, m = part.split(sep, 1)
            w_clean = w.strip()
            m_clean = m.strip()
            if not w_clean or not m_clean:
                raise ValueError(f"Invalid --model mapping {part!r}; expected 'worker:model'")
            result[w_clean] = m_clean
    return result


_PANEL_STRATEGY_KEYS: dict[str, str] = {
    "cross_model_pool": "cast.panel.strategy.cross_model_pool",
    "cross_worker": "cast.panel.strategy.cross_worker",
    "cross_worker_family": "cast.panel.strategy.cross_worker_family",
    "dual_lens": "cast.panel.strategy.dual_lens",
    "explicit": "cast.panel.strategy.explicit",
    "lenses": "cast.panel.strategy.lenses",
    "preset": "cast.panel.strategy.preset",
}


def _format_cast_panel_output(payload: dict[str, Any]) -> str:
    strategy_raw = str(payload.get("strategy") or "")
    strategy_key = _PANEL_STRATEGY_KEYS.get(strategy_raw)
    strategy_label = t(strategy_key) if strategy_key else strategy_raw

    lines: list[str] = [
        t(
            "cli.cast.panel.header",
            run_id=payload["run_id"],
            scene=payload["scene"],
            track=payload["track"],
            strategy=strategy_label,
            status=payload["status"],
            duration=payload["duration_seconds"],
        )
    ]

    if payload.get("degrade_reason"):
        lines.append(t("cli.cast.panel.degrade_notice", reason=payload["degrade_reason"]))

    members: list[dict[str, Any]] = list(payload.get("members") or [])
    override_workers: list[str] = []
    for m in members:
        if m.get("track_override"):
            w = str(m.get("worker") or "")
            if w and w not in override_workers:
                override_workers.append(w)
    if override_workers:
        lines.append(
            t(
                "cli.cast.panel.track_override",
                track=payload["track"],
                workers=", ".join(override_workers),
            )
        )

    lines.extend(
        [
            "",
            t("cli.cast.panel.table_header"),
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for m in members:
        lens_cell = f"`{m['lens']}`" if m.get("lens") else "-"
        lines.append(
            f"| `{m['slot']}` | `{m['worker']}` | `{m['model']}` | {lens_cell} | "
            f"`{m['status']}` | {m['duration_seconds']}s | `{m['reply_path']}` |"
        )

    completed_members = [m for m in members if m.get("status") == "completed"]
    total_chars = sum(len(str(m.get("response") or "")) for m in completed_members)
    completed_count = max(1, len(completed_members))
    remaining_total = PANEL_INLINE_TOTAL_CHAR_LIMIT

    for m in members:
        lens_part = f"#{m['lens']}" if m.get("lens") else ""
        lines.extend(
            [
                "",
                t(
                    "cli.cast.panel.member_heading",
                    slot=m["slot"],
                    worker=m["worker"],
                    model=m["model"],
                    lens_part=lens_part,
                    status=m["status"],
                ),
            ]
        )
        if m.get("status") != "completed":
            err_text = str(m.get("error") or t("cli.common.empty"))
            lines.append(t("cli.cast.panel.member_failed", error=err_text))
            continue

        body = str(m.get("response") or "")
        if not body:
            lines.append(t("cli.common.empty"))
            continue

        if total_chars > PANEL_INLINE_TOTAL_CHAR_LIMIT:
            per_seat_limit = min(
                PANEL_INLINE_MEMBER_CHAR_LIMIT,
                max(500, PANEL_INLINE_TOTAL_CHAR_LIMIT // completed_count),
            )
        else:
            per_seat_limit = PANEL_INLINE_MEMBER_CHAR_LIMIT

        limit = min(per_seat_limit, remaining_total)
        if len(body) > limit:
            preview = body[:limit]
            remaining_total = max(0, remaining_total - len(preview))
            if preview:
                lines.append(preview)
            lines.append(
                t(
                    "cli.cast.panel.truncated_hint",
                    shown=len(preview),
                    total=len(body),
                    reply_path=m["reply_path"],
                )
            )
        else:
            remaining_total = max(0, remaining_total - len(body))
            lines.append(body)

    if payload.get("read_only_violation"):
        lines.append(t("cli.cast.read_only_violation", files=payload.get("touched_files")))
    if payload.get("after_guidance"):
        lines.append(t("cli.cast.after_guidance", guidance=payload["after_guidance"]))
    lines.extend(["", t("cli.cast.panel.divergence_hint")])
    return "\n".join(lines)


def _cmd_cast(args: argparse.Namespace) -> int:
    raw_tokens = list(getattr(args, "cast_args", []) or [])
    lifted_origin, tokens = _split_leading_origin(raw_tokens)

    if not tokens or tokens[0] in ("-h", "--help"):
        print(_cast_usage_text())
        return 0

    action = tokens[0]

    if action == "show":
        p_show = argparse.ArgumentParser(prog="castrun cast show")
        p_show.add_argument("--me", help=t("cli.argparse.cast.me"))
        p_show.add_argument("--cwd", help=t("cli.argparse.cast.show.cwd"))
        _add_origin_arg(p_show)
        _add_lang_arg(p_show, suppress_default=True)
        sub_args = p_show.parse_args(lifted_origin + tokens[1:])
        me_val = sub_args.me or (sub_args.origin if getattr(sub_args, "origin", None) else None)
        print(format_cast_show(me_val, cwd=sub_args.cwd))
        return 0

    if action == "set":
        p_set = argparse.ArgumentParser(prog="castrun cast set")
        p_set.add_argument("scene", help=t("cli.argparse.cast.set.scene"))
        p_set.add_argument("--prefer", help=t("cli.argparse.cast.set.prefer"))
        p_set.add_argument(
            "--model",
            action="append",
            help=t("cli.argparse.cast.set.model"),
        )
        p_set.add_argument("--effort", help=t("cli.argparse.cast.set.effort"))
        p_set.add_argument("--json", action="store_true")
        _add_origin_arg(p_set)
        _add_lang_arg(p_set, suppress_default=True)
        sub_args = p_set.parse_args(lifted_origin + tokens[1:])

        try:
            existing_scene = get_scene(sub_args.scene)
        except KeyError as exc:
            raise ValueError(str(exc)) from exc

        prefer_list: list[str] | None = None
        if sub_args.prefer is not None:
            prefer_list = [w.strip() for w in sub_args.prefer.replace(" ", ",").split(",") if w.strip()]

        model_map: dict[str, str] | None = None
        if sub_args.model:
            parsed_models = _parse_cast_model_overrides(sub_args.model)
            model_map = dict(existing_scene.models)
            model_map.update(parsed_models)

        if prefer_list is None and model_map is None and sub_args.effort is None:
            raise ValueError(t("cli.cast.set_missing_option"))

        payload = set_scene_pref(
            sub_args.scene,
            prefer=prefer_list,
            model_map=model_map,
            effort=sub_args.effort,
        )
        if sub_args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            entry = (payload.get("scenes") or {}).get(sub_args.scene, {})
            print(
                t(
                    "cli.cast.set_updated",
                    scene=sub_args.scene,
                    entry=json.dumps(entry, ensure_ascii=False),
                )
            )
        return 0

    if action == "reset":
        p_reset = argparse.ArgumentParser(prog="castrun cast reset")
        p_reset.add_argument("scene", nargs="?", help=t("cli.argparse.cast.reset.scene"))
        p_reset.add_argument("--json", action="store_true")
        _add_origin_arg(p_reset)
        _add_lang_arg(p_reset, suppress_default=True)
        sub_args = p_reset.parse_args(lifted_origin + tokens[1:])
        payload = reset_scene_prefs(sub_args.scene)
        if sub_args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif sub_args.scene:
            print(t("cli.cast.reset_scene", scene=sub_args.scene))
        else:
            print(t("cli.cast.reset_all"))
        return 0

    p_exec = argparse.ArgumentParser(prog="castrun cast <scene>")
    p_exec.add_argument("scene", help=t("cli.argparse.cast.exec.scene"))
    p_exec.add_argument("workspace", help=t("cli.argparse.cast.exec.workspace"))
    p_exec.add_argument("task", nargs="?", default=None, help=t("cli.argparse.cast.exec.task"))
    p_exec.add_argument("--to", dest="to_worker", help=t("cli.argparse.cast.exec.to"))
    p_exec.add_argument(
        "--panel",
        nargs="?",
        const="auto",
        default=None,
        metavar="SPEC",
        help=t("cli.argparse.cast.exec.panel"),
    )
    p_exec.add_argument("--me", help=t("cli.argparse.cast.me"))
    p_exec.add_argument("--model", help=t("cli.argparse.cast.exec.model"))
    p_exec.add_argument("--effort", help=t("cli.argparse.cast.exec.effort"))
    p_exec.add_argument(
        "--diff",
        nargs="?",
        const="",
        default=None,
        metavar="BASE",
        help=t("cli.argparse.cast.exec.diff"),
    )
    p_exec.add_argument("--resume", dest="resume_ref", help=t("cli.argparse.cast.exec.resume"))
    p_exec.add_argument("--context", action="append", help=t("cli.argparse.cast.exec.context"))
    p_exec.add_argument("--allow-dirty", action="store_true", help=t("cli.argparse.cast.exec.allow_dirty"))
    p_exec.add_argument("--allow-ask", action="store_true", help=t("cli.argparse.cast.allow_ask"))
    p_exec.add_argument("--force", action="store_true", help=t("cli.argparse.cast.exec.force"))
    p_exec.add_argument("--timeout", type=int, default=600, help=t("cli.argparse.cast.exec.timeout"))
    p_exec.add_argument("--json", action="store_true", help=t("cli.argparse.cast.exec.json"))
    _add_origin_arg(p_exec)
    _add_lang_arg(p_exec, suppress_default=True)
    sub_args = p_exec.parse_args(lifted_origin + tokens)

    origin = _cmd_origin(sub_args)
    if sub_args.panel is not None:
        if sub_args.to_worker:
            raise CastError(t("cast.panel.error.mutual_exclusive", flag="--to"), exit_code=2)
        if sub_args.resume_ref:
            raise CastError(t("cast.panel.error.mutual_exclusive", flag="--resume"), exit_code=2)
        if sub_args.allow_ask:
            raise CastError(t("cast.panel.error.mutual_exclusive", flag="--allow-ask"), exit_code=2)
        panel_payload = run_cast_panel(
            sub_args.scene,
            sub_args.workspace,
            sub_args.task,
            panel_spec=sub_args.panel,
            me=sub_args.me,
            model=sub_args.model,
            effort=sub_args.effort,
            diff_ref=sub_args.diff,
            context_files=list(sub_args.context or []),
            allow_dirty=bool(sub_args.allow_dirty),
            force=bool(sub_args.force),
            timeout_seconds=sub_args.timeout,
            origin=origin,
        )
        if sub_args.json:
            print(json.dumps(panel_payload, ensure_ascii=False, indent=2))
            return 0
        print(_format_cast_panel_output(panel_payload))
        return 0

    payload = run_cast(
        sub_args.scene,
        sub_args.workspace,
        sub_args.task,
        to_worker=sub_args.to_worker,
        me=sub_args.me,
        model=sub_args.model,
        effort=sub_args.effort,
        diff_ref=sub_args.diff,
        resume_ref=sub_args.resume_ref,
        context_files=list(sub_args.context or []),
        allow_dirty=bool(sub_args.allow_dirty),
        allow_ask=bool(sub_args.allow_ask),
        force=bool(sub_args.force),
        timeout_seconds=sub_args.timeout,
        origin=origin,
    )
    if sub_args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if payload.get("notice"):
        print(t("cli.cast.notice", notice=payload["notice"]))
    if payload.get("track_override"):
        print(
            t(
                "cli.cast.track_override",
                track=payload["track"],
                worker=payload["worker"],
            )
        )
    print(
        f"Cast `{payload['run_id']}` [{payload['scene']}] "
        f"(round {payload['round']}/{payload['max_rounds']}) — "
        f"{payload['status']} ({payload['worker']}:{payload['model']}, {payload['duration_seconds']}s)"
    )
    print(payload.get("response") or t("cli.common.empty"))
    if payload.get("status") == "needs_input":
        for line in _format_pending_question_lines(
            payload["run_id"],
            str(payload.get("task_id") or payload["scene"]),
            payload.get("pending_question"),
            origin=payload.get("origin") or origin,
        ):
            print(line)
    sandbox_summary = format_cast_sandbox_summary(payload.get("sandbox") or {})
    if sandbox_summary:
        print(sandbox_summary)
    if payload.get("read_only_violation"):
        print(t("cli.cast.read_only_violation", files=payload.get("touched_files")))
    if payload.get("after_guidance"):
        print(t("cli.cast.after_guidance", guidance=payload["after_guidance"]))
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    raw_origin = getattr(args, "origin", None)
    if raw_origin is not None:
        if not str(raw_origin).strip():
            raise ValueError(f"Invalid origin identifier: {raw_origin!r}")
        origin = resolve_origin(raw_origin)
        cfg_path, written = init_origin_config(origin, force=args.force)
        if written:
            print(t("cli.init.origin_written", origin=origin, path=cfg_path))
        else:
            print(t("cli.init.origin_exists", origin=origin, path=cfg_path))
        return 0

    cfg_path, written = init_default_config(force=args.force)
    if written:
        print(t("cli.init.default_written", path=cfg_path))
    else:
        print(t("cli.init.default_exists", path=cfg_path))
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    config = load_config(origin=origin)
    ws_info = resolve_target(args.workspace, config)
    probes: list[dict[str, Any]] = []
    for repo in ws_info.repos:
        repo_path = Path(repo.path)
        if not repo_path.is_dir():
            continue
        try:
            probed = probe_repo_toolchains(repo_path)
            if repo.name:
                probed["repo_name"] = repo.name
            probes.append(probed)
        except OSError:
            continue

    payload = {
        "workspace": args.workspace,
        "alias": ws_info.alias,
        "workspace_file": ws_info.workspace_file,
        "repos": probes,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(t("cli.probe.title", workspace=ws_info.alias))
    md = format_toolchain_facts_markdown(probes, max_chars=8000)
    if md:
        print(md)
    else:
        print(t("cli.probe.empty", workspace=ws_info.alias))
    return 0


def _cmd_workspaces(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    config = load_config(origin=origin)
    workspaces = config.get("workspaces", {})
    rows: list[dict[str, Any]] = []
    for alias in workspaces:
        try:
            ws = resolve_target(alias, config)
            rows.append(ws.to_dict())
        except Exception as exc:
            rows.append({"alias": alias, "error": str(exc)})

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    for item in rows:
        if "error" in item:
            print(f"- {item['alias']}: [ERROR] {item['error']}")
            continue
        print(f"- {item['alias']} (track={item.get('track') or '-'}, file={item.get('workspace_file')})")
        for r in item.get("repos", []):
            git_state = f"branch={r['branch']}, dirty={r['dirty']}" if r["is_git"] else "non-git"
            print(f"    * {r['name']}: {r['path']} [{git_state}]")
    return 0


def _format_discover_table(rows: list[dict[str, Any]], total_count: int) -> str:
    installed_count = sum(1 for row in rows if row.get("installed"))
    if not rows:
        return t("cli.discover.empty", total=total_count)
    lines = [
        t("cli.discover.title", shown=len(rows), total=total_count, installed=installed_count),
        "",
        t("cli.discover.table_header"),
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in rows:
        status_str = t("cli.status.installed") if row.get("installed") else t("cli.status.not_installed")
        tracks_str = ", ".join(row.get("tracks") or []) or "-"
        cd_secs = int(row.get("cooldown_remaining_seconds") or 0)
        if cd_secs > 0:
            reason = row.get("cooldown_reason") or ""
            cd_str = f"{cd_secs}s ({reason})" if reason else f"{cd_secs}s"
        else:
            cd_str = "-"
        login_str = row.get("login") or "-"
        path_str = f"`{row['binary_path']}`" if row.get("binary_path") else "-"
        lines.append(
            f"| `{row['id']}` | {row['name']} | `{row['transport']}` | {status_str} | "
            f"{tracks_str} | {cd_str} | {login_str} | {path_str} |"
        )
    return "\n".join(lines)


def _cmd_discover(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    config = load_config(origin=origin)
    quota = get_quota_snapshot(config, fetch=False)
    all_rows = discover_agents(config=config, quota=quota)
    rows = all_rows if getattr(args, "all", False) else [r for r in all_rows if r.get("installed")]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    print(_format_discover_table(rows, total_count=len(all_rows)))
    return 0


def _validate_registry_worker(worker: str | None) -> str | None:
    if not worker:
        return None
    registry = load_agents_registry()
    if worker not in registry:
        known = ", ".join(sorted(registry.keys()))
        raise ValueError(f"Unknown worker {worker!r}. Registered workers: {known}")
    return worker


def _cmd_models(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    config = load_config(origin=origin)
    registry = load_agents_registry()
    if args.worker and args.worker not in registry:
        known = ", ".join(sorted(registry.keys()))
        raise ValueError(f"Unknown worker {args.worker!r}. Registered workers: {known}")
    if not args.live:
        models = config.get("models", {})
        if args.worker:
            models = {args.worker: models.get(args.worker, {})}
        print(json.dumps(models, ensure_ascii=False, indent=2))
        return 0

    targets = [args.worker] if args.worker else ["antigravity", "cursor", "gemini-cli"]
    for w in targets:
        if w == "antigravity":
            print("=== Antigravity (`agy models`) ===")
            proc = subprocess.run(
                ["agy", "models"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            print(proc.stdout.strip() or proc.stderr.strip())
        elif w == "cursor":
            print("=== Cursor (`agent models`) ===")
            proc = subprocess.run(
                ["agent", "models"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            print(proc.stdout.strip() or proc.stderr.strip())
        elif w == "gemini-cli":
            print("=== Gemini CLI ===")
            print(json.dumps(config.get("models", {}).get("gemini-cli", {}), ensure_ascii=False, indent=2))
            if is_worker_binary_available("gemini-cli"):
                proc = subprocess.run(
                    ["gemini", "--version"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                print((proc.stdout or proc.stderr or "").strip())
            else:
                print(t("cli.models.gemini_not_installed"))
        else:
            entry = registry.get(w)
            label = entry.name if entry else w
            print(f"=== {label} (`{w}`) ===")
            print(json.dumps(config.get("models", {}).get(w, {}), ensure_ascii=False, indent=2))
            if entry:
                installed = is_worker_binary_available(w)
                status = t("cli.status.installed") if installed else t("cli.status.not_installed")
                print(
                    t(
                        "cli.models.worker_summary",
                        transport=entry.transport,
                        status=status,
                        login=entry.login or "-",
                    )
                )
    return 0


def _cmd_quota(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    config = load_config(origin=origin)
    if args.quota_action == "show":
        snap = get_quota_snapshot(config, force_refresh=args.refresh)
        if args.json:
            print(json.dumps(snap.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(_format_quota_summary(snap))
            for g in snap.agy_groups:
                print(f"  - {g.name}:")
                for b in g.buckets:
                    print(f"      {b.window}: {b.remaining_fraction:.1%} (reset: {b.reset_time})")
        return 0
    if args.quota_action == "set":
        snap = set_manual_quota(args.worker, args.level)
        print(t("cli.quota.manual_updated", worker=args.worker, level=snap.cursor_level))
        return 0
    if args.quota_action == "clear":
        clear_quota_state()
        print(t("cli.quota.cleared"))
        return 0
    if args.quota_action == "login":
        code = run_agy_login(getattr(args, "code", None))
        if code == 0:
            get_quota_snapshot(config, force_refresh=True)
            print(t("cli.quota.login_refreshed"))
        return code
    return 1


def _format_plan_errors(errors: list[dict[str, str]]) -> str | None:
    if not errors:
        return None
    lines = [t("cli.preview.errors_title")]
    for item in errors:
        lines.append(t("cli.preview.error_item", task_id=item["task_id"], message=item["message"]))
    return "\n".join(lines)


def _format_plan_warnings(warnings: list[dict[str, str]]) -> str | None:
    if not warnings:
        return None
    lines = [t("cli.preview.warnings_title")]
    for item in warnings:
        lines.append(t("cli.preview.warning_item", task_id=item["task_id"], message=item["message"]))
    return "\n".join(lines)


def _format_plan_risks(risks: list[dict[str, str]]) -> str | None:
    errors, warnings = split_plan_risks(risks)
    blocks: list[str] = []
    err_block = _format_plan_errors(errors)
    if err_block:
        blocks.append(err_block)
    warn_block = _format_plan_warnings(warnings)
    if warn_block:
        blocks.append(warn_block)
    return "\n\n".join(blocks) if blocks else None


def _check_preflight_gate(
    plan: PlanSpec,
    config: dict[str, Any],
    *,
    ignore_preflight: bool = False,
) -> bool:
    """Run plan preflight checks, print findings to stderr, and return True if execution may proceed."""
    risks = analyze_plan_risks(plan, config=config)
    errors, warnings = split_plan_risks(risks)
    warn_block = _format_plan_warnings(warnings)
    if warn_block:
        print(warn_block, file=sys.stderr)
    if errors:
        err_block = _format_plan_errors(errors)
        if err_block:
            print(err_block, file=sys.stderr)
        if not ignore_preflight:
            print(t("cli.run.preflight_blocked_hint"), file=sys.stderr)
            return False
        print(t("cli.run.preflight_ignored_notice"), file=sys.stderr)
    return True


def _format_conflict_fields(conflict: WorkspaceConflict) -> dict[str, str]:
    return {
        "repo_path": conflict.repo_path,
        "run_id": conflict.run_id,
        "run_name": conflict.run_name or "-",
        "origin": conflict.origin or "-",
        "pid": str(conflict.pid) if conflict.pid is not None else "-",
        "source": conflict.source or "lock",
    }


def _format_workspace_conflicts_warning(conflicts: list[WorkspaceConflict]) -> str | None:
    if not conflicts:
        return None
    lines = [t("cli.preview.concurrency_conflicts_title")]
    for conflict in conflicts:
        lines.append(t("cli.preview.concurrency_conflict_item", **_format_conflict_fields(conflict)))
    return "\n".join(lines)


def _format_workspace_conflicts_error(conflicts: list[WorkspaceConflict]) -> str:
    lines = [t("cli.run.concurrency_conflicts_title")]
    for conflict in conflicts:
        lines.append(t("cli.run.concurrency_conflict_item", **_format_conflict_fields(conflict)))
    lines.append(t("cli.run.concurrency_conflict_blocked_hint"))
    return "\n".join(lines)


@contextlib.contextmanager
def _install_detached_sigterm_handler(enabled: bool):
    """Register a cross-platform SIGTERM handler that triggers graceful KeyboardInterrupt unwind."""
    if not enabled or not hasattr(signal, "SIGTERM"):
        yield
        return
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    signum = signal.SIGTERM
    state = {"triggered": False}
    try:
        prev_handler = signal.getsignal(signum)
    except (OSError, ValueError):
        yield
        return

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        if state["triggered"]:
            return
        state["triggered"] = True
        raise KeyboardInterrupt("Terminated by SIGTERM")

    try:
        signal.signal(signum, _handle_sigterm)
    except (OSError, ValueError):
        yield
        return
    try:
        yield state
    finally:
        with contextlib.suppress(OSError, ValueError):
            signal.signal(signum, prev_handler)


def _cmd_preview(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    plan = _load_plan(args.plan)
    engine = DispatcherEngine(origin=origin)
    quota, routes = engine.resolve_plan(plan, refresh_quota=args.refresh_quota)
    cfg = load_config(origin=origin)
    risks = analyze_plan_risks(
        plan,
        config=cfg,
        probe=bool(getattr(args, "probe", False)),
        routes=routes,
    )
    errors, warnings = split_plan_risks(risks)
    direct_repos = collect_direct_write_repos(plan, routes, cfg)
    conflicts = find_active_workspace_conflicts(direct_repos, home_override=engine.home_override)
    blocked = bool(errors) or (bool(getattr(args, "strict", False)) and bool(warnings))
    if args.json:
        print(
            json.dumps(
                {
                    "run_name": plan.run_name,
                    "quota": quota.to_dict(),
                    "routes": [r.to_dict() for r in routes],
                    "errors": errors,
                    "warnings": warnings,
                    "concurrency_conflicts": [c.to_dict() for c in conflicts],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2 if blocked else 0
    print(_format_preview_markdown(plan, quota, routes, config=cfg))
    conflict_block = _format_workspace_conflicts_warning(conflicts)
    if conflict_block:
        print("\n" + conflict_block)
    risk_block = _format_plan_risks(risks)
    if risk_block:
        print("\n" + risk_block)
    warn = _context_warning(cfg, getattr(args, "caller_conv", None))
    if warn:
        print("\n" + warn)
    return 2 if blocked else 0


_IDE_URI_AUTHORITY = "netizen7777.castrun-ide"


def _build_antigravity_ide_monitor_uri(run_id: str, *, origin: str = "antigravity") -> str:
    params = urllib.parse.urlencode({"origin": origin, "run": run_id})
    return f"antigravity-ide://{_IDE_URI_AUTHORITY}/open?{params}"


def _open_external_uri_detached(uri: str, *, platform_name: str | None = None) -> tuple[bool, str | None]:
    """Open an IDE URI non-blockingly using OS native launchers without shell interpolation."""
    plat = (platform_name or sys.platform).strip().lower()
    spawn_env: dict[str, str] | None = None
    if plat == "darwin":
        cmd = ["open", uri]
    elif plat.startswith("win"):
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Start-Process -FilePath $env:CASTRUN_OPEN_URL",
        ]
        spawn_env = {**os.environ, "CASTRUN_OPEN_URL": uri}
    else:
        cmd = ["xdg-open", uri]

    try:
        subprocess.Popen(
            cmd,
            env=spawn_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **platform_utils.subprocess_group_kwargs(detached=True),
        )
        return True, None
    except Exception as exc:
        return False, str(exc)


def _maybe_open_antigravity_ide_monitor(
    run_id: str,
    *,
    origin: str = "antigravity",
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> dict[str, Any] | None:
    """In Antigravity IDE, open the editor-tab CastRun Monitor instead of the Agent side-pane MCP App."""
    current = env if env is not None else os.environ
    if origin != "antigravity" or not is_antigravity_ide(current):
        return None
    if (current.get("CASTRUN_DISABLE_AUTO_OPEN_MONITOR") or "").strip() == "1":
        return None
    if (current.get("CASTRUN_DISABLE_NOTIFY") or "").strip() == "1":
        return None
    if env is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return None

    uri = _build_antigravity_ide_monitor_uri(run_id, origin=origin)
    opened, err = _open_external_uri_detached(uri, platform_name=platform_name)
    result: dict[str, Any] = {
        "target": "antigravity_ide_editor",
        "uri": uri,
        "opened": opened,
        "hint": (
            "Opened editor-tab CastRun Monitor in Antigravity IDE; "
            "do not call the open_monitor MCP tool unless the user explicitly asks for the Agent side pane."
        ),
    }
    if err:
        result["error"] = err
    return result


def _start_detached_run(
    engine: DispatcherEngine,
    plan: PlanSpec,
    plan_file_path: Path,
    actual_run_id: str,
    origin: str,
    *,
    refresh_quota: bool = False,
    no_notify: bool = False,
    trust_repo_hooks: bool = False,
    allow_concurrent: bool = False,
    extra_payload: dict[str, Any] | None = None,
) -> int:
    _, routes = engine.resolve_plan(plan, refresh_quota=refresh_quota)
    manifest = engine.store.init_run(
        actual_run_id, plan, routes, status="queued", origin=origin
    )
    log_path = engine.store.run_dir(actual_run_id) / "runner.log"
    plan_abs = str(plan_file_path.expanduser().resolve())
    repo_root = str(Path(__file__).resolve().parent.parent)
    child_env = os.environ.copy()
    existing_pp = child_env.get("PYTHONPATH", "")
    child_env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else repo_root

    cmd = [
        sys.executable,
        "-m",
        "castrun.cli",
        "run",
        plan_abs,
        "--run-id",
        actual_run_id,
        "--detached-child",
        "--origin",
        origin,
    ]
    if no_notify:
        cmd.append("--no-notify")
    if trust_repo_hooks:
        cmd.append("--trust-repo-hooks")
    if allow_concurrent:
        cmd.append("--allow-concurrent")

    with log_path.open("w", encoding="utf-8") as log_f:
        proc = subprocess.Popen(
            cmd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            **platform_utils.subprocess_group_kwargs(detached=True),
        )
    engine.store.save_runner_pid(actual_run_id, proc.pid)

    # Startup liveness check so immediate import/CLI failures never masquerade as `queued`.
    time.sleep(0.35)
    rc = proc.poll()
    if rc is not None and rc != 0:
        log_tail = engine.store.read_runner_log_tail(actual_run_id, max_lines=30)
        manifest.status = "failed"
        engine.store.save_manifest(manifest)
        print(
            t(
                "cli.run.detached_startup_failed",
                code=rc,
                log_path=log_path,
                log_tail=log_tail,
            ),
            file=sys.stderr,
        )
        return 1

    cfg = load_config(home_override=engine.home_override, origin=origin)
    auto_enabled = bool(
        (cfg.get("notifications") or {}).get("auto_conversation", {}).get("enabled", True)
    ) and not no_notify
    origin_suffix = _origin_flag(origin)
    monitor_opened = _maybe_open_antigravity_ide_monitor(
        manifest.run_id,
        origin=origin,
    )
    payload: dict[str, Any] = {
        "run_id": manifest.run_id,
        "status": "queued",
        "pid": proc.pid,
        "log_path": str(log_path),
        "status_cmd": f"castrun status {manifest.run_id}{origin_suffix}",
        "watch_cmd": f"castrun watch {manifest.run_id}{origin_suffix}",
        "handoff_cmd": f"castrun handoff {manifest.run_id}{origin_suffix}",
        "handoff_prompt": build_handoff(
            manifest.run_id,
            home_override=engine.home_override,
            origin=origin,
        ),
        "auto_conversation_enabled": auto_enabled,
    }
    if monitor_opened is not None:
        payload["monitor_opened"] = monitor_opened
    if extra_payload:
        payload.update(extra_payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _resolve_plan_requirement(args: argparse.Namespace) -> str | None:
    parts: list[str] = []
    if getattr(args, "requirement", None) and str(args.requirement).strip():
        parts.append(str(args.requirement).strip())
    if getattr(args, "req_file", None):
        req_path = Path(args.req_file).expanduser().resolve()
        if not req_path.is_file():
            print(t("cli.plan.req_file_not_found", path=req_path), file=sys.stderr)
            return None
        file_text = req_path.read_text(encoding="utf-8").strip()
        if file_text:
            parts.append(file_text)
    combined = "\n\n".join(parts).strip()
    if not combined:
        print(t("cli.plan.requirement_required"), file=sys.stderr)
        return None
    return combined


def _apply_plan_repo_constraints(
    task: TaskSpec,
    write_repos: list[str] | None,
    read_repos: list[str] | None,
) -> None:
    if read_repos:
        for rr in read_repos:
            s = str(rr).strip()
            if not s:
                continue
            p = Path(s).expanduser()
            normalized = str(p.resolve()) if (p.is_absolute() or s.startswith("~") or "/" in s) else s
            if normalized not in task.read_repos:
                task.read_repos.append(normalized)

    scope_lines: list[str] = []
    if write_repos:
        wr_list = ", ".join(f"`{w}`" for w in write_repos if str(w).strip())
        if wr_list:
            scope_lines.append(
                f"- 阶段 2 `plan-exec.json` 仅允许将以下仓库列入 `write_repos`：{wr_list}；工作区内其余业务仓库归入 `read_repos`。"
            )
    if read_repos:
        rr_list = ", ".join(f"`{r}`" for r in read_repos if str(r).strip())
        if rr_list:
            scope_lines.append(
                f"- 以下仓库须作为只读参考仓库（`read_repos`）：{rr_list}。"
            )
    if scope_lines:
        task.prompt = task.prompt + "\n\n## 阶段 2 仓库范围约束\n" + "\n".join(scope_lines)


def _validate_plan_qa_args(args: argparse.Namespace) -> tuple[bool, str | None, str | None, str | None]:
    """Validate --with-qa and related CLI options before building the Stage-1 plan."""
    with_qa = bool(getattr(args, "with_qa", False))
    qa_entry = str(getattr(args, "qa_entry", "url") or "url").strip()
    qa_url = (getattr(args, "qa_url", None) or "").strip() or None
    qa_start_cmd = (getattr(args, "qa_start_cmd", None) or "").strip() or None
    qa_ready_url = (getattr(args, "qa_ready_url", None) or "").strip() or None
    qa_ready_timeout = getattr(args, "qa_ready_timeout", None)

    if with_qa and qa_entry == "url" and not qa_url:
        print(t("cli.plan.qa_url_required"), file=sys.stderr)
        return False, None, None, None

    if qa_start_cmd and not (qa_ready_url or qa_url):
        print(t("cli.plan.qa_ready_url_required"), file=sys.stderr)
        return False, None, None, None

    for flag, url_val, require_lb in (
        ("--qa-url", qa_url, bool(qa_start_cmd and not qa_ready_url)),
        ("--qa-ready-url", qa_ready_url, True),
    ):
        if url_val:
            try:
                validate_dev_server_url(url_val, require_loopback=require_lb)
            except ValueError as exc:
                print(t("cli.plan.qa_url_invalid", flag=flag, error=exc), file=sys.stderr)
                return False, None, None, None

    if qa_ready_timeout is not None and qa_ready_timeout <= 0:
        print(t("cli.plan.qa_timeout_invalid"), file=sys.stderr)
        return False, None, None, None

    return True, qa_url, qa_start_cmd, qa_ready_url


def _cmd_plan(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    requirement = _resolve_plan_requirement(args)
    if requirement is None:
        return 1

    qa_ok, qa_url, qa_start_cmd, qa_ready_url = _validate_plan_qa_args(args)
    if not qa_ok:
        return 1

    with_qa = bool(getattr(args, "with_qa", False))
    qa_entry = str(getattr(args, "qa_entry", "url") or "url").strip()
    qa_level = str(getattr(args, "qa_level", "L0+L1") or "L0+L1").strip()
    qa_ready_timeout = getattr(args, "qa_ready_timeout", None)

    cfg = load_config(origin=origin)
    plan, out_dir = build_planner_plan(
        workspace=args.workspace,
        requirement=requirement,
        config=cfg,
        out_dir=args.out_dir,
        name=args.name,
        profile=args.profile,
        model=args.model,
        context_files=list(args.context or []),
        exec_worker=args.exec_worker,
        exec_profile=args.exec_profile,
        timeout_seconds=args.timeout,
        origin=origin,
        with_qa=with_qa,
        qa_url=qa_url,
        qa_entry=qa_entry,
        qa_level=qa_level,
        qa_start_cmd=qa_start_cmd,
        qa_ready_url=qa_ready_url,
        qa_ready_timeout=qa_ready_timeout,
    )
    task = plan.tasks[0]
    _apply_plan_repo_constraints(task, args.write_repo, args.read_repo)

    engine = DispatcherEngine(origin=origin)
    plan_analyze_path = out_dir / "plan-analyze.json"
    plan_exec_path = out_dir / "plan-exec.json"

    if args.dry_run:
        quota, routes = engine.resolve_plan(plan, refresh_quota=args.refresh_quota)
        r = routes[0]
        print(t("cli.plan.dry_run_title"))
        print(t("cli.plan.dry_run_workspace", workspace=args.workspace))
        print(t("cli.plan.dry_run_out_dir", out_dir=out_dir))
        print(t("cli.plan.dry_run_analyze_path", path=plan_analyze_path))
        print(t("cli.plan.dry_run_stage2_outputs", path=plan_exec_path))
        print(
            t(
                "cli.plan.dry_run_stage1_route",
                role=task.role,
                worker=r.worker,
                model=r.model,
                profile=task.profile,
                track=r.track,
            )
        )
        print(
            t(
                "cli.plan.dry_run_read_repos",
                repos=", ".join(f"`{x}`" for x in task.read_repos) or "-",
            )
        )
        print(
            t(
                "cli.plan.dry_run_stage2_prefs",
                exec_worker=args.exec_worker or t("cli.plan.dry_run_exec_worker_default"),
                exec_profile=args.exec_profile,
            )
        )
        if args.write_repo:
            print(
                t(
                    "cli.plan.dry_run_write_repos",
                    repos=", ".join(f"`{x}`" for x in args.write_repo),
                )
            )
        if with_qa:
            qa_parts = [f"entry=`{qa_entry}`", f"level=`{qa_level}`"]
            if qa_url:
                qa_parts.append(f"url=`{qa_url}`")
            if qa_start_cmd:
                effective_ready = qa_ready_url or qa_url
                default_to = int((cfg.get("qa") or {}).get("ready_timeout_seconds") or 45)
                effective_to = qa_ready_timeout if qa_ready_timeout is not None else default_to
                qa_parts.append(
                    f"dev_server=`{qa_start_cmd}` (ready=`{effective_ready}`, timeout={effective_to}s)"
                )
            print(t("cli.plan.dry_run_qa_enabled", details=" | ".join(qa_parts)))
        print("")
        print(_format_preview_markdown(plan, quota, routes, config=cfg))
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(plan_analyze_path, plan.to_dict())

    actual_run_id = make_run_id(plan.run_name)

    if args.detach:
        return _start_detached_run(
            engine,
            plan,
            plan_analyze_path,
            actual_run_id,
            origin,
            refresh_quota=args.refresh_quota,
            extra_payload={
                "out_dir": str(out_dir),
                "plan_analyze_path": str(plan_analyze_path),
                "plan_exec_path": str(plan_exec_path),
                "next_preview_cmd": f"castrun preview {plan_exec_path} --refresh-quota",
                "next_run_cmd": f"castrun run {plan_exec_path} --detach",
            },
        )

    manifest = engine.run_plan(
        plan,
        run_id=actual_run_id,
        refresh_quota=args.refresh_quota,
        origin=origin,
    )
    print(t("cli.run.finished", run_id=manifest.run_id, status=manifest.status))
    for tid, res in manifest.results.items():
        print(
            f"  - {tid}: {res.status} (worker={res.worker}, model={res.model}, "
            f"duration={res.duration_seconds}s, changed={sum(len(v) for v in res.changed_files.values())})"
        )

    if manifest.status != "completed":
        print(
            t(
                "cli.plan.stage1_failed",
                status=manifest.status,
                run_id=manifest.run_id,
                origin_suffix=_origin_flag(origin),
            ),
            file=sys.stderr,
        )
        return 1

    validation = validate_serial_exec_plan(plan_exec_path, config=cfg)
    if not validation["ok"]:
        print(t("cli.plan.stage2_validation_failed", path=plan_exec_path), file=sys.stderr)
        for err in validation["errors"]:
            tid = err.get("task_id") or "-"
            print(f"  - [{err.get('code')}] ({tid}) {err.get('message')}", file=sys.stderr)
        warn_block = _format_plan_warnings(validation.get("warnings") or [])
        if warn_block:
            print(warn_block, file=sys.stderr)
        print(
            t(
                "cli.plan.stage2_check_hint",
                out_dir=out_dir,
                run_id=manifest.run_id,
                origin_suffix=_origin_flag(origin),
            ),
            file=sys.stderr,
        )
        return 1

    exec_plan: PlanSpec = validation["plan"]
    quota2, routes2 = engine.resolve_plan(exec_plan, refresh_quota=args.refresh_quota)
    print("")
    print(_format_preview_markdown(exec_plan, quota2, routes2, config=cfg))
    warn_block = _format_plan_warnings(validation.get("warnings") or [])
    if warn_block:
        print("\n" + warn_block)
    print(t("cli.plan.output_dir", out_dir=out_dir))
    print(t("cli.plan.next_steps_title"))
    print(t("cli.plan.next_step_preview", path=plan_exec_path))
    print(t("cli.plan.next_step_run", path=plan_exec_path))
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    plan = _load_plan(args.plan)
    is_detached_child = bool(getattr(args, "detached_child", False))
    allow_concurrent = bool(getattr(args, "allow_concurrent", False))
    trust_repo_hooks = bool(getattr(args, "trust_repo_hooks", False))
    engine = DispatcherEngine(origin=origin, trust_repo_hooks=trust_repo_hooks)
    if not is_detached_child:
        cfg = load_config(home_override=engine.home_override, origin=origin)
        if not _check_preflight_gate(
            plan,
            cfg,
            ignore_preflight=bool(getattr(args, "ignore_preflight", False)),
        ):
            return 2
        if not allow_concurrent:
            _, routes = engine.resolve_plan(plan, refresh_quota=False)
            direct_repos = collect_direct_write_repos(plan, routes, cfg)
            conflicts = find_active_workspace_conflicts(
                direct_repos, home_override=engine.home_override
            )
            if conflicts:
                print(_format_workspace_conflicts_error(conflicts), file=sys.stderr)
                return 2
    actual_run_id = args.run_id or make_run_id(plan.run_name)

    if args.detach:
        return _start_detached_run(
            engine,
            plan,
            Path(args.plan),
            actual_run_id,
            origin,
            refresh_quota=args.refresh_quota,
            no_notify=bool(getattr(args, "no_notify", False)),
            trust_repo_hooks=trust_repo_hooks,
            allow_concurrent=allow_concurrent,
        )

    if not is_detached_child:
        _maybe_open_antigravity_ide_monitor(actual_run_id, origin=origin)

    try:
        with _install_detached_sigterm_handler(enabled=is_detached_child):
            manifest = engine.run_plan(
                plan,
                run_id=actual_run_id,
                refresh_quota=args.refresh_quota,
                origin=origin,
                allow_concurrent=allow_concurrent,
            )
    except WorkspaceConflictError as exc:
        print(_format_workspace_conflicts_error(exc.conflicts), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        if is_detached_child:
            print(t("cli.run.sigterm_received"), file=sys.stderr)
            return 143
        raise
    print(t("cli.run.finished", run_id=manifest.run_id, status=manifest.status))
    for tid, res in manifest.results.items():
        print(
            f"  - {tid}: {res.status} (worker={res.worker}, model={res.model}, "
            f"duration={res.duration_seconds}s, changed={sum(len(v) for v in res.changed_files.values())})"
        )

    if not getattr(args, "no_notify", False):
        notif = notify_run_complete(
            manifest=manifest,
            handoff_prompt=build_handoff(
                manifest.run_id,
                home_override=engine.home_override,
                origin=origin,
            ),
            config=load_config(home_override=engine.home_override, origin=origin),
            is_detached=is_detached_child,
            store=engine.store,
        )
        if notif.get("auto_conversation_id"):
            print(t("cli.run.auto_conv_created", conv_id=notif["auto_conversation_id"]))
        elif notif.get("auto_conversation_error") and is_detached_child:
            print(t("cli.run.auto_conv_failed", error=notif["auto_conversation_error"]))
    return 0 if manifest.status == "completed" else 1


def _collect_live_tasks(
    store: RunStore,
    manifest: Any,
    *,
    runner_dead: bool = False,
) -> list[dict[str, Any]]:
    route_map = {r.task_id: r for r in manifest.routes}
    now = time.time()
    rows: list[dict[str, Any]] = []
    for task in manifest.plan.tasks:
        r = route_map.get(task.id)
        res = manifest.results.get(task.id)
        if res is not None:
            row: dict[str, Any] = {
                "task_id": task.id,
                "status": res.status,
                "worker": res.worker,
                "model": res.model,
                "elapsed_seconds": res.duration_seconds,
                "elapsed_frozen": False,
                "latest_event": None,
            }
            if res.status == "needs_input":
                pq = _normalize_pending_question(res.pending_question)
                if pq is None:
                    live_fallback = store.load_task_status(manifest.run_id, task.id) or {}
                    pq = _normalize_pending_question(live_fallback.get("pending_question"))
                if pq is not None:
                    row["pending_question"] = pq
            rows.append(row)
            continue

        live = store.load_task_status(manifest.run_id, task.id) or {}
        st = str(live.get("status") or "pending")
        w = str(live.get("worker") or (r.worker if r else "-"))
        m = str(live.get("model") or (r.model if r else "-"))
        tdir = store.task_dir(manifest.run_id, task.id)
        elapsed = _compute_live_elapsed(
            live.get("started_at"),
            live,
            tdir,
            now=now,
            runner_dead=runner_dead,
        )
        elapsed_frozen = bool(runner_dead and st in ("queued", "running", "pending"))
        latest = store.read_latest_event_snippet(manifest.run_id, task.id) if st == "running" else None
        live_row: dict[str, Any] = {
            "task_id": task.id,
            "status": st,
            "worker": w,
            "model": m,
            "elapsed_seconds": elapsed,
            "elapsed_frozen": elapsed_frozen,
            "latest_event": latest,
        }
        if st == "needs_input":
            pq = _normalize_pending_question(live.get("pending_question"))
            if pq is not None:
                live_row["pending_question"] = pq
        rows.append(live_row)
    return rows


def _is_positive_usage_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _format_usage_extras(usage: dict[str, Any]) -> str:
    parts: list[str] = []
    if _is_positive_usage_number(usage.get("thinking_tokens")):
        parts.append(f"thinking={usage['thinking_tokens']:,}")
    if _is_positive_usage_number(usage.get("reasoning_tokens")):
        parts.append(f"reasoning={usage['reasoning_tokens']:,}")
    source = usage.get("usage_source")
    if isinstance(source, str) and source.strip():
        parts.append(f"source={source.strip()}")
    return (" " + " ".join(parts)) if parts else ""


def _format_compact_attempt_usage(usage: dict[str, Any]) -> str:
    parts: list[str] = []
    if isinstance(usage.get("input_tokens"), (int, float)) and not isinstance(usage.get("input_tokens"), bool):
        parts.append(f"in={usage['input_tokens']:,}")
    if _is_positive_usage_number(usage.get("cache_read_input_tokens")):
        parts.append(f"cache_read={usage['cache_read_input_tokens']:,}")
    if isinstance(usage.get("output_tokens"), (int, float)) and not isinstance(usage.get("output_tokens"), bool):
        parts.append(f"out={usage['output_tokens']:,}")
    if _is_positive_usage_number(usage.get("thinking_tokens")):
        parts.append(f"thinking={usage['thinking_tokens']:,}")
    if _is_positive_usage_number(usage.get("reasoning_tokens")):
        parts.append(f"reasoning={usage['reasoning_tokens']:,}")
    if _is_positive_usage_number(usage.get("total_tokens")):
        parts.append(f"total={usage['total_tokens']:,}")
    if _is_positive_usage_number(usage.get("total_cost_usd")):
        parts.append(f"cost=${usage['total_cost_usd']}")
    source = usage.get("usage_source")
    if isinstance(source, str) and source.strip():
        parts.append(f"source={source.strip()}")
    return " ".join(parts)


def _format_run_usage_summary_line(usage_summary: dict[str, Any], locale_key: str) -> str | None:
    if not usage_summary.get("has_usage"):
        return None
    totals = usage_summary.get("totals") or {}
    extra_parts: list[str] = []
    if _is_positive_usage_number(totals.get("thinking_tokens")):
        extra_parts.append(f"thinking={totals['thinking_tokens']:,}")
    if _is_positive_usage_number(totals.get("reasoning_tokens")):
        extra_parts.append(f"reasoning={totals['reasoning_tokens']:,}")
    extras = (" " + " ".join(extra_parts)) if extra_parts else ""
    return t(
        locale_key,
        total_tokens=totals.get("total_tokens", 0),
        input_tokens=totals.get("input_tokens", 0),
        cache_read=totals.get("cache_read_input_tokens", 0),
        output_tokens=totals.get("output_tokens", 0),
        extras=extras,
        cost=totals.get("total_cost_usd", 0),
        with_usage=usage_summary.get("tasks_with_usage", 0),
        total=usage_summary.get("tasks_total", 0),
    )


def _cmd_status(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    store = RunStore(origin=origin)
    manifest = store.load_manifest(args.run_id)
    pid = store.load_runner_pid(args.run_id)
    pid_alive = _is_pid_alive(pid) if pid is not None else None
    runner_dead = pid is not None and not pid_alive
    live_tasks = _collect_live_tasks(store, manifest, runner_dead=runner_dead)
    notif = store.load_notifications(args.run_id)
    usage_summary = summarize_run_usage(
        manifest.results.get(task.id) or {}
        for task in manifest.plan.tasks
    )

    if args.json:
        payload = manifest.to_dict()
        payload["runner_pid"] = pid
        payload["runner_alive"] = pid_alive
        payload["live_tasks"] = live_tasks
        payload["notifications"] = notif
        payload["usage_summary"] = usage_summary
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    pid_str = f" | pid={pid} ({'alive' if pid_alive else 'dead'})" if pid is not None else ""
    print(
        t(
            "cli.status.header",
            run_id=manifest.run_id,
            run_name=manifest.run_name,
            status=manifest.status,
            pid_str=pid_str,
        )
    )
    summary_line = _format_run_usage_summary_line(usage_summary, "cli.status.usage_summary")
    if summary_line:
        print(summary_line)

    if (
        manifest.status not in TERMINAL_RUN_STATUSES
        and manifest.status != "needs_input"
        and pid is not None
        and not pid_alive
    ):
        tail = store.read_runner_log_tail(args.run_id, max_lines=15)
        print(t("cli.status.runner_exited_non_terminal", pid=pid))
        if tail:
            print("  " + tail.replace("\n", "\n  "))

    effective_origin = manifest.origin or origin
    for row in live_tasks:
        dur = f"{row['elapsed_seconds']}s" if row["elapsed_seconds"] is not None else "-"
        if row.get("elapsed_frozen") and row["elapsed_seconds"] is not None:
            dur = f"{dur} ({t('cli.status.elapsed_frozen')})"
        ev = f" | {row['latest_event']}" if row.get("latest_event") else ""
        print(f"  - {row['task_id']}: {row['status']} | {row['worker']} ({row['model']}) | {dur}{ev}")
        if row["status"] == "needs_input":
            for line in _format_pending_question_lines(
                manifest.run_id,
                row["task_id"],
                row.get("pending_question"),
                origin=effective_origin,
                indent="    ",
            ):
                print(line)

    if notif and notif.get("auto_conversation_id"):
        print(t("cli.status.auto_conv_id", conv_id=notif["auto_conversation_id"]))
    _maybe_print_archive_hint(args)
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    store = RunStore(origin=origin)
    interval = max(0.5, float(args.interval))
    last_signature: tuple[Any, ...] | None = None
    last_print_ts = 0.0

    while True:
        manifest = store.load_manifest(args.run_id)
        pid = store.load_runner_pid(args.run_id)
        pid_alive = _is_pid_alive(pid) if pid is not None else None
        runner_dead = pid is not None and not pid_alive
        live_tasks = _collect_live_tasks(store, manifest, runner_dead=runner_dead)

        sig = (
            manifest.status,
            tuple(
                (row["task_id"], row["status"], row["worker"], row["model"], row.get("latest_event"))
                for row in live_tasks
            ),
        )
        now = time.time()
        if sig != last_signature or (now - last_print_ts) >= 15.0:
            ts = datetime.now().strftime("%H:%M:%S")
            parts = []
            for row in live_tasks:
                dur = f"{row['elapsed_seconds']}s" if row["elapsed_seconds"] is not None else "-"
                if row.get("elapsed_frozen") and row["elapsed_seconds"] is not None:
                    dur = f"{dur} ({t('cli.status.elapsed_frozen')})"
                ev = f" [{row['latest_event']}]" if row.get("latest_event") else ""
                parts.append(f"{row['task_id']}={row['status']}({row['worker']}:{row['model']}, {dur}){ev}")
            print(f"[{ts}] {manifest.run_id} ({manifest.status}) :: " + " ; ".join(parts), flush=True)
            last_signature = sig
            last_print_ts = now

        if manifest.status in TERMINAL_RUN_STATUSES:
            notif = store.load_notifications(args.run_id)
            print(t("cli.watch.finished", status=manifest.status))
            print(t("cli.watch.next_inspect", run_id=args.run_id, origin_suffix=_origin_flag(origin)))
            if notif and notif.get("auto_conversation_id"):
                print(t("cli.watch.auto_conv_id", conv_id=notif["auto_conversation_id"]))
            return 0 if manifest.status == "completed" else 1

        if manifest.status == "needs_input":
            effective_origin = manifest.origin or origin
            printed_any = False
            for row in live_tasks:
                if row["status"] != "needs_input":
                    continue
                pq = row.get("pending_question")
                if pq is None:
                    res_obj = manifest.results.get(row["task_id"])
                    if res_obj is not None:
                        pq = res_obj.pending_question
                for line in _format_pending_question_lines(
                    args.run_id,
                    row["task_id"],
                    pq,
                    origin=effective_origin,
                ):
                    print(line, flush=True)
                printed_any = True
            if not printed_any:
                for line in _format_pending_question_lines(
                    args.run_id,
                    "<task_id>",
                    None,
                    origin=effective_origin,
                ):
                    print(line, flush=True)
            return 2

        if pid is not None and not pid_alive:
            # Re-read once to guard against race right as runner finishes
            manifest_recheck = store.load_manifest(args.run_id)
            if (
                manifest_recheck.status in TERMINAL_RUN_STATUSES
                or manifest_recheck.status == "needs_input"
            ):
                continue
            tail = store.read_runner_log_tail(args.run_id, max_lines=20)
            print(t("cli.watch.runner_exited_abnormally", pid=pid, tail=tail), file=sys.stderr)
            return 1

        time.sleep(interval)


def _cmd_inspect(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    engine = DispatcherEngine(origin=origin)
    try:
        payload = engine.inspect_run(args.run_id, task_id=args.task)
    except FileNotFoundError:
        archived_rc = _inspect_archived_fallback(args, origin)
        if archived_rc is None:
            raise
        return archived_rc
    usage_summary = summarize_run_usage(item["result"] for item in payload["tasks"])
    payload["usage_summary"] = usage_summary
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(
        t(
            "cli.inspect.title",
            run_id=payload["run_id"],
            run_name=payload["run_name"],
            status=payload["status"],
        )
    )
    summary_line = _format_run_usage_summary_line(usage_summary, "cli.inspect.usage_summary")
    if summary_line:
        print(summary_line)
    for item in payload["tasks"]:
        res = item["result"]
        print(f"\n#### Task `{item['task_id']}`")
        print(
            t(
                "cli.inspect.task_meta",
                status=res["status"],
                worker=res["worker"],
                model=res["model"],
                session_id=res["session_id"],
            )
        )
        if res.get("status") == "needs_input" or res.get("pending_question"):
            for line in _format_pending_question_lines(
                payload["run_id"],
                item["task_id"],
                res.get("pending_question"),
                origin=origin,
            ):
                print(line)
        if res.get("fallback_from"):
            print(t("cli.inspect.fallback_from", fallback_from=res["fallback_from"]))
        print(t("cli.inspect.changed_files", files=res["changed_files"] or t("cli.common.none")))
        if res["out_of_bounds_files"]:
            print(t("cli.inspect.out_of_bounds", files=res["out_of_bounds_files"]))
        if res["read_repo_violations"]:
            print(t("cli.inspect.read_repo_violations", files=res["read_repo_violations"]))
        if res.get("read_only_violation"):
            print(t("cli.inspect.read_only_violation", files=res.get("touched_files")))
        step_report = res.get("step_report")
        if isinstance(step_report, dict) and step_report:
            rep_status = str(step_report.get("status") or "-")
            rep_notes = str(step_report.get("notes") or "").strip()
            notes_suffix = f" — {rep_notes}" if rep_notes else ""
            print(t("cli.inspect.step_report", status=rep_status, notes=notes_suffix))
        diff_check = res.get("report_diff_check")
        if isinstance(diff_check, dict):
            claimed_not_changed = diff_check.get("claimed_not_changed") or []
            if claimed_not_changed:
                print(
                    t(
                        "cli.inspect.report_claimed_not_changed",
                        files=", ".join(claimed_not_changed),
                    )
                )
            changed_not_claimed = diff_check.get("changed_not_claimed") or []
            if changed_not_claimed:
                print(
                    t(
                        "cli.inspect.report_changed_not_claimed",
                        files=", ".join(changed_not_claimed),
                    )
                )
        if res["verify_exit_code"] is not None:
            warn = ""
            if res["verify_exit_code"] not in (0, None) and res["status"] == "completed":
                warn = t("cli.inspect.verify_advisory_warn")
            print(t("cli.inspect.verify_exit_code", code=res["verify_exit_code"], warn=warn))
            if res["verify_output"]:
                print(t("cli.inspect.verify_output", output=res["verify_output"][:400]))
            err_kind = res.get("verify_error_kind")
            exit_code = res.get("verify_exit_code")
            if err_kind in ("command_not_found", "permission_denied") or (
                err_kind is None and exit_code in (126, 127)
            ):
                effective_kind = err_kind or (
                    "permission_denied" if exit_code == 126 else "command_not_found"
                )
                reason = t(f"cli.inspect.verify_env_hint_reason_{effective_kind}")
                origin_suffix = _origin_flag(origin)
                print(t("cli.inspect.verify_env_hint", reason=reason))
                print(
                    t(
                        "cli.inspect.verify_env_hint_cmd",
                        run_id=payload["run_id"],
                        task_id=item["task_id"],
                        origin_suffix=origin_suffix,
                    )
                )
        if res["error"]:
            print(t("cli.inspect.error", error=res["error"]))
        for att in res.get("attempts") or []:
            flag = "OK" if att.get("ok") else ("STALLED" if att.get("stalled") else "FAIL")
            att_line = t(
                "cli.inspect.attempt",
                worker=att.get("worker"),
                model=att.get("model"),
                flag=flag,
                duration=att.get("duration_seconds"),
            )
            att_usage = att.get("usage")
            if isinstance(att_usage, dict) and has_token_usage(att_usage):
                compact = _format_compact_attempt_usage(att_usage)
                if compact:
                    att_line += f" | {compact}"
            print(att_line)
        u = res.get("usage") or {}
        if u and u.get("acp_unavailable") and not has_token_usage(u):
            dur_ms = u.get("duration_ms")
            if dur_ms is None:
                dur_ms = int(round(float(res.get("duration_seconds") or 0) * 1000))
            turns = u.get("num_turns")
            turns_str = "-" if turns is None else str(turns)
            print(
                t(
                    "cli.inspect.usage_acp_unavailable",
                    duration_ms=int(dur_ms),
                    turns=turns_str,
                )
            )
        elif u:
            usage_line = t(
                "cli.inspect.usage_tokens",
                input_tokens=u.get("input_tokens", 0),
                cache_read=u.get("cache_read_input_tokens", 0),
                output_tokens=u.get("output_tokens", 0),
                cost=u.get("total_cost_usd", 0),
                turns=u.get("num_turns", "-"),
            )
            print(usage_line + _format_usage_extras(u))
        diag = item.get("diagnostics")
        if diag:
            print(t("cli.inspect.diagnostics"))
            for name, txt in (diag.get("stderr_tail") or {}).items():
                print(f"  [{name}]\n    " + txt.replace("\n", "\n    "))
            for name, evs in (diag.get("event_tail") or {}).items():
                print(f"  [{name}] " + " | ".join(evs))
        print(t("cli.inspect.diff_file", path=item["diff_path"]))
        if res["response_summary"]:
            print(t("cli.inspect.response_summary", summary=res["response_summary"][:600]))
    return 0


def _cmd_reply(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    engine = DispatcherEngine(origin=origin)

    pos_first = getattr(args, "task_id", None)
    pos_second = getattr(args, "answer", None)
    opt_answer = getattr(args, "answer_opt", None)
    option_id = getattr(args, "option_id", None)
    abort = bool(getattr(args, "abort", False))
    escalate = bool(getattr(args, "escalate", False))
    detach = bool(getattr(args, "detach", False))

    try:
        if pos_second is not None and opt_answer is not None:
            raise ValueError("Cannot specify both positional answer and --answer.")

        resolved_task_id: str | None = pos_first
        resolved_answer: str | None = opt_answer if opt_answer is not None else pos_second

        if (
            pos_first is not None
            and pos_second is None
            and opt_answer is None
            and not option_id
            and not abort
        ):
            manifest = engine.store.load_manifest(args.run_id)
            waiting_ids = _waiting_needs_input_task_ids(manifest)
            if pos_first not in waiting_ids and len(waiting_ids) == 1:
                resolved_task_id = waiting_ids[0]
                resolved_answer = pos_first

        result = engine.reply_task(
            args.run_id,
            resolved_task_id,
            answer=resolved_answer,
            option_id=option_id,
            abort=abort,
            escalate=escalate,
            replied_by="cli",
            detach=detach,
        )
    except (ValueError, FileNotFoundError, PermissionError) as exc:
        print(t("cli.error.prefix", message=exc), file=sys.stderr)
        if isinstance(exc, FileNotFoundError):
            hint = _format_run_not_found_hint(args.run_id, "reply", origin)
            if hint:
                print(hint, file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok", True) else 1

    action = str(result.get("action") or "")
    r_run_id = str(result.get("run_id") or args.run_id)
    r_task_id = str(result.get("task_id") or resolved_task_id or "-")
    r_status = str(result.get("status") or "-")

    if action == "aborted":
        print(
            t(
                "cli.reply.aborted",
                run_id=r_run_id,
                task_id=r_task_id,
                status=r_status,
            )
        )
    elif action == "signaled_live_runner":
        print(
            t(
                "cli.reply.sent_live",
                run_id=r_run_id,
                task_id=r_task_id,
            )
        )
    elif action == "spawned_resume_run":
        print(
            t(
                "cli.reply.spawned",
                run_id=r_run_id,
                task_id=r_task_id,
                pid=result.get("pid", "-"),
            )
        )
    else:
        print(
            t(
                "cli.reply.resumed",
                run_id=r_run_id,
                task_id=r_task_id,
                status=r_status,
            )
        )
    return 0 if result.get("ok", True) else 1


def _cmd_resume(args: argparse.Namespace) -> int:
    _validate_registry_worker(args.worker)
    origin = _cmd_origin(args)
    engine = DispatcherEngine(
        origin=origin,
        trust_repo_hooks=bool(getattr(args, "trust_repo_hooks", False)),
    )
    res = engine.resume_task(
        run_id=args.run_id,
        task_id=args.task_id,
        prompt=args.prompt,
        escalate=args.escalate,
        worker=args.worker,
        model=args.model,
        fresh=bool(getattr(args, "fresh", False)),
    )
    print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    return 0 if res.status == "completed" else 1


def _cmd_verify(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    engine = DispatcherEngine(
        origin=origin,
        trust_repo_hooks=bool(getattr(args, "trust_repo_hooks", False)),
    )
    try:
        res = engine.reverify_task(
            args.run_id,
            args.task_id,
            cmd=args.cmd,
            update_plan=bool(args.update_plan),
        )
    except (FileNotFoundError, KeyError, ValueError) as exc:
        msg = str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)
        print(t("cli.error.prefix", message=msg), file=sys.stderr)
        if isinstance(exc, FileNotFoundError):
            hint = _format_run_not_found_hint(args.run_id, "verify", origin)
            if hint:
                print(hint, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            t(
                "cli.verify.summary",
                run_id=args.run_id,
                task_id=args.task_id,
                status=res.status,
                exit_code=res.verify_exit_code,
            )
        )
        if res.verify_error_kind:
            print(t("cli.verify.error_kind", kind=res.verify_error_kind))
        if res.verify_output:
            print(t("cli.verify.output", output=res.verify_output[:400]))
        if res.status == "completed":
            manifest = engine.store.load_manifest(args.run_id)
            remaining = [
                tid
                for tid, r in manifest.results.items()
                if r.status in ("skipped", "failed", "verify_failed")
            ]
            if remaining:
                origin_suffix = _origin_flag(origin)
                print(
                    t(
                        "cli.verify.next_resume_run",
                        run_id=args.run_id,
                        origin_suffix=origin_suffix,
                        tasks=", ".join(remaining),
                    )
                )
    return 0 if res.status == "completed" else 1


def _start_detached_resume_run(
    engine: DispatcherEngine,
    run_id: str,
    origin: str,
    *,
    include_verify_failed: bool,
    refresh_quota: bool,
    trust_repo_hooks: bool = False,
    allow_concurrent: bool = False,
) -> int:
    manifest = engine.store.load_manifest(run_id)
    log_path = engine.store.run_dir(run_id) / "runner.log"
    repo_root = str(Path(__file__).resolve().parent.parent)
    child_env = os.environ.copy()
    existing_pp = child_env.get("PYTHONPATH", "")
    child_env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else repo_root
    cmd = [
        sys.executable,
        "-m",
        "castrun.cli",
        "resume-run",
        run_id,
        "--detached-child",
        "--origin",
        origin,
    ]
    if not include_verify_failed:
        cmd.append("--no-verify-failed")
    if refresh_quota:
        cmd.append("--refresh-quota")
    if trust_repo_hooks:
        cmd.append("--trust-repo-hooks")
    if allow_concurrent:
        cmd.append("--allow-concurrent")
    with log_path.open("a", encoding="utf-8") as log_f:
        proc = subprocess.Popen(
            cmd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            **platform_utils.subprocess_group_kwargs(detached=True),
        )
    engine.store.save_runner_pid(run_id, proc.pid)
    time.sleep(0.35)
    rc = proc.poll()
    if rc is not None and rc != 0:
        log_tail = engine.store.read_runner_log_tail(run_id, max_lines=30)
        print(
            t(
                "cli.resume_run.detached_startup_failed",
                code=rc,
                log_path=log_path,
                log_tail=log_tail,
            ),
            file=sys.stderr,
        )
        return 1
    origin_suffix = _origin_flag(origin)
    monitor_opened = _maybe_open_antigravity_ide_monitor(
        manifest.run_id,
        origin=origin,
    )
    resume_payload: dict[str, Any] = {
        "run_id": manifest.run_id,
        "status": "queued",
        "pid": proc.pid,
        "log_path": str(log_path),
        "status_cmd": f"castrun status {manifest.run_id}{origin_suffix}",
        "watch_cmd": f"castrun watch {manifest.run_id}{origin_suffix}",
    }
    if monitor_opened is not None:
        resume_payload["monitor_opened"] = monitor_opened
    print(json.dumps(resume_payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_resume_run(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    is_detached_child = bool(getattr(args, "detached_child", False))
    allow_concurrent = bool(getattr(args, "allow_concurrent", False))
    trust_repo_hooks = bool(getattr(args, "trust_repo_hooks", False))
    engine = DispatcherEngine(origin=origin, trust_repo_hooks=trust_repo_hooks)
    include_verify_failed = not bool(getattr(args, "no_verify_failed", False))
    try:
        if not is_detached_child:
            manifest = engine.store.load_manifest(args.run_id)
            plan_path = engine.store.run_dir(args.run_id) / "plan.json"
            if plan_path.is_file():
                raw_plan = parse_jsonc(plan_path.read_text(encoding="utf-8"))
                if not isinstance(raw_plan, dict):
                    raise ValueError(f"Plan file {plan_path} must contain a JSON object")
                effective_plan = PlanSpec.from_dict(raw_plan)
            else:
                effective_plan = manifest.plan
            rerun_ids = _tasks_to_rerun(
                effective_plan.tasks, manifest.results, include_verify_failed
            )
            if rerun_ids:
                sub_plan = PlanSpec(
                    run_name=effective_plan.run_name,
                    tasks=[task for task in effective_plan.tasks if task.id in rerun_ids],
                    notes=effective_plan.notes,
                )
                cfg = load_config(home_override=engine.home_override, origin=origin)
                if not _check_preflight_gate(
                    sub_plan,
                    cfg,
                    ignore_preflight=bool(getattr(args, "ignore_preflight", False)),
                ):
                    return 2
                if not allow_concurrent:
                    route_by_id = {r.task_id: r for r in manifest.routes}
                    if any(tid not in route_by_id for tid in rerun_ids):
                        _, fresh_routes = engine.resolve_plan(effective_plan, refresh_quota=False)
                        for fr in fresh_routes:
                            route_by_id.setdefault(fr.task_id, fr)
                    direct_repos = collect_direct_write_repos(
                        effective_plan,
                        list(route_by_id.values()),
                        cfg,
                        task_ids=rerun_ids,
                    )
                    conflicts = find_active_workspace_conflicts(
                        direct_repos,
                        home_override=engine.home_override,
                        exclude_run_id=args.run_id,
                    )
                    if conflicts:
                        print(_format_workspace_conflicts_error(conflicts), file=sys.stderr)
                        return 2
        if args.detach and not is_detached_child:
            return _start_detached_resume_run(
                engine,
                args.run_id,
                origin,
                include_verify_failed=include_verify_failed,
                refresh_quota=bool(args.refresh_quota),
                trust_repo_hooks=trust_repo_hooks,
                allow_concurrent=allow_concurrent,
            )
        with _install_detached_sigterm_handler(enabled=is_detached_child):
            manifest = engine.resume_run(
                args.run_id,
                include_verify_failed=include_verify_failed,
                refresh_quota=bool(args.refresh_quota),
                allow_concurrent=allow_concurrent,
            )
    except WorkspaceConflictError as exc:
        print(_format_workspace_conflicts_error(exc.conflicts), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        if is_detached_child:
            print(t("cli.run.sigterm_received"), file=sys.stderr)
            return 143
        raise
    except FileNotFoundError as exc:
        print(t("cli.error.prefix", message=exc), file=sys.stderr)
        hint = _format_run_not_found_hint(args.run_id, "resume-run", origin)
        if hint:
            print(hint, file=sys.stderr)
        return 2
    print(t("cli.resume_run.resumed", run_id=manifest.run_id, status=manifest.status))
    for tid, res in manifest.results.items():
        print(
            f"  - {tid}: {res.status} (worker={res.worker}, model={res.model}, "
            f"duration={res.duration_seconds}s)"
        )
    return 0 if manifest.status == "completed" else 1


def _cmd_merge(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    engine = DispatcherEngine(origin=origin)
    reports = engine.merge_run(args.run_id, task_ids=args.task)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0 if all(r["merged"] for r in reports) else 1


def _cmd_cleanup(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    engine = DispatcherEngine(origin=origin)
    errors = engine.cleanup_run(args.run_id, keep_branches=args.keep_branches)
    if errors:
        print(t("cli.cleanup.warnings", errors=errors))
        return 1
    print(t("cli.cleanup.done", run_id=args.run_id))
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    engine = DispatcherEngine(origin=origin)
    try:
        report = engine.rollback_run(
            args.run_id,
            task_id=args.task,
            repo=args.repo,
        )
    except KeyError as exc:
        print(t("cli.error.prefix", message=exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    results = report.get("results") or []
    errors = report.get("errors") or []
    if report.get("ok"):
        print(
            t(
                "cli.rollback.ok_header",
                run_id=args.run_id,
                count=report.get("rolled_back_count", 0),
            )
        )
    else:
        print(t("cli.rollback.failed_header", run_id=args.run_id), file=sys.stderr)
    for item in results:
        if item.get("restored"):
            pre_ckpt = item.get("pre_rollback_checkpoint") or "-"
            print(
                t(
                    "cli.rollback.item_restored",
                    task_id=item["task_id"],
                    repo=item["repo"],
                    head_sha=item.get("head_sha") or "-",
                    pre_ckpt=pre_ckpt,
                )
            )
        else:
            print(
                t(
                    "cli.rollback.item_failed",
                    task_id=item["task_id"],
                    repo=item["repo"],
                    error=item.get("error"),
                ),
                file=sys.stderr,
            )
    for err in errors:
        print(t("cli.rollback.error_item", error=err), file=sys.stderr)
    return 0 if report.get("ok") else 1


def _cmd_pause(args: argparse.Namespace) -> int:
    reason = str(args.reason or "").strip()
    state = set_writes_paused(True, reason=reason)
    if args.json:
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    if reason:
        print(t("cli.pause.enabled_with_reason", reason=reason))
    else:
        print(t("cli.pause.enabled"))
    return 0


def _cmd_unpause(args: argparse.Namespace) -> int:
    state = set_writes_paused(False, reason="")
    if args.json:
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    print(t("cli.pause.disabled"))
    return 0


def _cmd_console(args: argparse.Namespace) -> int:
    from .admin_server import DEFAULT_HOST, run_admin_server

    origin = _cmd_origin(args)
    port = int(args.port)
    if port < 1 or port > 65535:
        raise ValueError(f"Invalid port: {port}")
    print(t("cli.console.starting", host=DEFAULT_HOST, port=port))
    run_admin_server(
        host=DEFAULT_HOST,
        port=port,
        origin=origin,
        open_browser=bool(args.open),
    )
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    runs = list_runs(limit=args.limit, origin=origin)
    archived_rows: list[dict[str, Any]] = []
    if getattr(args, "archived", False):
        try:
            archived_rows = _list_archived_runs(origin)
        except Exception:
            archived_rows = []
    if args.json:
        if archived_rows:
            runs = [
                *runs,
                *(
                    {
                        "run_id": e.get("id") or e.get("item_id"),
                        "run_name": e.get("run_name"),
                        "status": e.get("status"),
                        "archived": True,
                        "archived_at": e.get("archived_at"),
                        "archive_size_bytes": e.get("archive_size_bytes"),
                    }
                    for e in archived_rows
                ),
            ]
        print(json.dumps(runs, ensure_ascii=False, indent=2))
        return 0
    if not runs and not archived_rows:
        print(t("cli.list.empty", origin=origin))
        _maybe_print_archive_hint(args)
        return 0
    if runs:
        print(t("cli.list.title", origin=origin, count=len(runs)))
    for item in runs:
        pid = item.get("runner_pid")
        pid_str = (
            f" | pid={pid}({'alive' if item.get('runner_alive') else 'dead'})"
            if pid is not None
            else ""
        )
        workers = ",".join(item.get("workers") or []) or "-"
        print(
            t(
                "cli.list.item",
                run_id=item["run_id"],
                run_name=item.get("run_name") or "-",
                status=item.get("status"),
                completed=item.get("completed_count", 0),
                total=item.get("task_count", 0),
                workers=workers,
                pid_str=pid_str,
                updated_at=item.get("updated_at") or "-",
            )
        )
    for entry in archived_rows:
        print(
            t(
                "archive.list.archived_item",
                item_id=entry.get("id") or entry.get("item_id"),
                run_name=entry.get("run_name") or "-",
                status=entry.get("status") or "-",
                compressed=_fmt_bytes(entry.get("archive_size_bytes")),
                archived_at=entry.get("archived_at") or "-",
            )
        )
    _maybe_print_archive_hint(args)
    return 0


def _cmd_migrate_origins(args: argparse.Namespace) -> int:
    report = migrate_origins(
        dry_run=bool(args.dry_run),
        default_origin=args.default_origin,
        create_backup=not args.no_backup,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_migration_report(report))
        backup_path = report.get("backup_path")
        restore_hint = report.get("restore_hint")
        if backup_path:
            print(t("cli.migrate.backup_path", path=backup_path))
        if restore_hint:
            print(t("cli.migrate.restore_hint", cmd=restore_hint))
    return 1 if report.get("errors") else 0


def _cmd_restore_backup(args: argparse.Namespace) -> int:
    result = restore_home_backup(args.backup_dir)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    files = result.get("restored_files") or []
    print(
        t(
            "cli.restore_backup.done",
            backup_dir=result.get("backup_dir"),
            count=len(files),
            home_dir=result.get("home_dir"),
        )
    )
    for rel in files:
        print(f"- {rel}")
    return 0


def _is_interactive_tty() -> bool:
    return bool(getattr(sys.stdin, "isatty", lambda: False)()) and bool(
        getattr(sys.stdout, "isatty", lambda: False)()
    )


def _cmd_self_update(args: argparse.Namespace) -> int:
    result = install_release(
        archive_path=args.archive,
        version=args.version,
        repo=args.repo,
        release_base_url=args.release_base_url,
        core_only=bool(args.core_only),
        pip_index=args.pip_index,
        modify_path=not bool(args.no_modify_path),
        non_interactive=True,
        yes=True,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(
        t(
            "cli.self.update.done",
            release_id=result["release_id"],
            version=result["version"],
        )
    )
    print(t("cli.self.update.entrypoint", entrypoint=result["entrypoint"]))
    if result.get("backup_dir"):
        print(t("cli.self.update.backup", backup_dir=result["backup_dir"]))
    if result.get("pruned_releases"):
        print(t("cli.self.update.pruned", releases=", ".join(result["pruned_releases"])))
    for warn in result.get("warnings") or []:
        print(t("cli.self.update.warning", warning=warn), file=sys.stderr)
    return 0


def _cmd_self_list(args: argparse.Namespace) -> int:
    result = list_releases()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    releases = result.get("releases") or []
    if not releases:
        print(t("cli.self.list.empty", home_dir=result.get("home_dir")))
        return 0
    print(t("cli.self.list.header", home_dir=result.get("home_dir")))
    for row in releases:
        mark = "*" if row.get("is_current") else " "
        ver = row.get("version") or "-"
        created = row.get("created_at") or "-"
        print(f"{mark} {row['release_id']}  (version={ver}, created={created})")
    return 0


def _cmd_self_rollback(args: argparse.Namespace) -> int:
    result = rollback_release(target_id=args.release_id)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if result.get("changed"):
        print(
            t(
                "cli.self.rollback.changed",
                previous=result["previous"],
                current=result["current"],
            )
        )
    else:
        print(t("cli.self.rollback.unchanged", current=result["current"]))
    return 0


def _cmd_self_sync_skills(args: argparse.Namespace) -> int:
    result = sync_skills(
        target_home=args.home,
        clients=args.clients,
        explicit_clients=args.clients is not None,
        dry_run=bool(args.dry_run),
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    prefix = "[dry-run] " if result.get("dry_run") else ""
    print(
        t(
            "cli.self.sync_skills.canonical",
            prefix=prefix,
            path=result.get("canonical_dir"),
        )
    )
    for row in result.get("clients") or []:
        print(f"{prefix}[{row['action']}] {row['client']}: {row['target']} ({row['message']})")
    return 0


def _cmd_self_install_ide(args: argparse.Namespace) -> int:
    result = install_ide_extension(
        target=args.target,
        vsix_path=args.vsix,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    for row in result.get("installed") or []:
        print(
            t(
                "cli.self.install_ide.installed",
                ide=row["ide"],
                vsix=row["vsix"],
                cli=row["cli"],
            )
        )
    for row in result.get("skipped") or []:
        print(t("cli.self.install_ide.skipped", ide=row["ide"], reason=row["reason"]))
    return 0


def _cmd_overlay_start(args: argparse.Namespace) -> int:
    result = start_overlay_daemon(
        standalone=bool(args.standalone),
        admin_port=args.port,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if not result.get("ok"):
        print(
            t("cli.overlay.start_failed", error=result.get("error") or "unknown error"),
            file=sys.stderr,
        )
        return 1
    if result.get("already_running"):
        print(
            t(
                "cli.overlay.already_running",
                pid=result.get("pid"),
                port=result.get("admin_port"),
                standalone=result.get("standalone"),
            )
        )
    else:
        print(
            t(
                "cli.overlay.started",
                pid=result.get("pid"),
                port=result.get("admin_port"),
                standalone=result.get("standalone"),
            )
        )
    return 0


def _cmd_overlay_stop(args: argparse.Namespace) -> int:
    result = stop_overlay_daemon()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(result.get("message") or t("cli.overlay.stopped_fallback"))
    return 0


def _cmd_overlay_status(args: argparse.Namespace) -> int:
    diag = get_overlay_diagnostics()
    if args.json:
        print(json.dumps(diag, ensure_ascii=False, indent=2))
        return 0
    daemon = diag.get("daemon") or {}
    state_str = f"running (pid={daemon.get('pid')})" if daemon.get("running") else "stopped"
    mounted = ", ".join(daemon.get("mounted_hosts") or []) or "-"
    print(
        t(
            "cli.overlay.status_line",
            state=state_str,
            admin_port=diag.get("admin_port"),
            capsule_enabled=diag.get("capsule_enabled"),
            mounted=mounted,
        )
    )
    for host in diag.get("hosts") or []:
        port_str = str(host["port"]) if host.get("port") is not None else "-"
        print(
            f"- {host['host']} ({host['label']}): status={host['status']}, port={port_str}, "
            f"mounted={host['mounted']}, authorized={host['authorized']} — {host['hint']}"
        )
    return 0


def _cmd_overlay_authorize_host(args: argparse.Namespace) -> int:
    result = authorize_overlay_host(args.host)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(result.get("message") or t("cli.overlay.authorized_fallback", host=result.get("host")))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    origin = _cmd_origin(args)
    report = run_doctor(
        workspace=args.workspace,
        live=bool(args.live),
        origin=origin,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_doctor_report(report))
        _maybe_print_archive_hint(args)
    return 0 if report.get("ok") else 1


def _cmd_self_uninstall(args: argparse.Namespace) -> int:
    purge = bool(args.purge)
    dry_run = bool(args.dry_run)
    yes = bool(args.yes)

    if not dry_run and not yes:
        if not _is_interactive_tty():
            raise InstallerError(t("cli.self.uninstall.non_interactive"))
        preview = uninstall_runtime(purge=purge, dry_run=True)
        planned = preview.get("planned_removals") or []
        if planned:
            print(t("cli.self.uninstall.planned_header"))
            for p in planned:
                print(f"  - {p}")
        else:
            print(t("cli.self.uninstall.nothing_detected"))
        if purge:
            print(t("cli.self.uninstall.purge_warning"))
        try:
            answer = input(t("cli.self.uninstall.confirm_prompt")).strip().lower()
        except EOFError:
            answer = ""
        if answer not in {"y", "yes"}:
            print(t("cli.self.uninstall.cancelled"))
            return 1

    result = uninstall_runtime(purge=purge, dry_run=dry_run)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    prefix = "[dry-run] " if result.get("dry_run") else ""
    planned = result.get("planned_removals") or []
    if not planned:
        print(t("cli.self.uninstall.nothing_to_remove", prefix=prefix))
    else:
        for path in planned:
            print(t("cli.self.uninstall.removed_item", prefix=prefix, path=path))
    preserved = result.get("preserved") or []
    if preserved:
        print(t("cli.self.uninstall.preserved", paths=", ".join(preserved)))
    return 0


# ---------------------------------------------------------------------------
# castrun archive {scan,run,list,restore,purge,pin,unpin,repo}
# ---------------------------------------------------------------------------


def _fmt_bytes(num: Any) -> str:
    try:
        size = float(num or 0)
    except (TypeError, ValueError):
        size = 0.0
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} GB"


def _archive_reasons(reasons: Any) -> str:
    out: list[str] = []
    for reason in reasons or []:
        key = f"archive.block.{reason}"
        text = t(key)
        out.append(str(reason) if text == key else text)
    return ", ".join(out) or "-"


def _archive_origins(args: argparse.Namespace) -> list[str]:
    """Resolve target origin buckets (`--all-origins` scans every bucket that exists on disk)."""
    from .config import get_archive_dir, get_runs_dir
    from .origin import KNOWN_ORIGINS, normalize_origin

    if not getattr(args, "all_origins", False):
        return [_cmd_origin(args)]
    names: set[str] = set()
    for root in (get_runs_dir(None, origin=None), get_archive_dir(None, origin=None)):
        if root.is_dir():
            for entry in root.iterdir():
                if entry.is_dir():
                    try:
                        names.add(normalize_origin(entry.name, strict=True))
                    except ValueError:
                        continue
    names.add(_cmd_origin(args))
    ordered = [o for o in KNOWN_ORIGINS if o in names]
    ordered.extend(sorted(names - set(ordered)))
    return ordered


def _archive_ws_match(entry: Mapping[str, Any], workspace: str | None) -> bool:
    if not workspace:
        return True
    needle = str(workspace).strip()
    if not needle:
        return True
    try:
        resolved = str(Path(needle).expanduser().resolve())
    except OSError:
        resolved = needle
    for key in ("workspace", "workspace_key", "repo_path"):
        val = str(entry.get(key) or "")
        if val and (val == needle or val == resolved or needle in val):
            return True
    return False


def _archive_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _archive_purge_days_left(entry: Mapping[str, Any], purge_days: int) -> int | None:
    from .archive import _parse_iso_ts

    ts = _parse_iso_ts(entry.get("archived_at"))
    if ts is None:
        return None
    left = purge_days - (time.time() - ts) / 86400.0
    return max(0, int(left + 0.999999))


def _purgeable_entries(origin: str, workspace: str | None = None) -> list[dict[str, Any]]:
    from .archive import _parse_iso_ts, list_archived, load_retention_config

    purge_days = int(load_retention_config()["purge_after_archive_days"])
    rows: list[dict[str, Any]] = []
    for entry in list_archived(origin=origin):
        if entry.get("pinned") or not _archive_ws_match(entry, workspace):
            continue
        ts = _parse_iso_ts(entry.get("archived_at"))
        if ts is not None and (time.time() - ts) / 86400.0 >= purge_days:
            rows.append(entry)
    return rows


def _print_repo_scan(repo: Mapping[str, Any]) -> None:
    tracked = list(repo.get("tracked_warnings") or [])
    temps = list(repo.get("temp_candidates") or [])
    print(t("archive.scan.repo_header", count=len(tracked), repo=repo.get("repo_path")))
    if repo.get("degraded"):
        print(t("archive.repo.degraded"))
    if not tracked:
        print(t("archive.none"))
    for item in tracked:
        suffix = t("archive.item.repo_tracked_suffix") if item.get("git_tracked") else ""
        print(t("archive.item.repo_warning", rel_path=item["rel_path"], age_days=item["age_days"], tracked=suffix))
    print(t("archive.scan.repo_temp_header", count=len(temps)))
    if not temps:
        print(t("archive.none"))
    for item in temps:
        blocked = (
            t("archive.item.repo_blocked_suffix", reasons=_archive_reasons(item.get("blocked_reasons")))
            if item.get("blocked_reasons")
            else ""
        )
        print(
            t(
                "archive.item.repo_temp",
                rel_path=item["rel_path"],
                size=_fmt_bytes(item.get("size_bytes")),
                age_days=item["age_days"],
                blocked=blocked,
            )
        )


def _cmd_archive_scan(args: argparse.Namespace) -> int:
    from .archive import scan_archive, scan_repo_artifacts

    if args.include_repo and not args.workspace:
        print(t("archive.scan.repo_needs_workspace"), file=sys.stderr)
        return 2
    payload: dict[str, Any] = {"origins": {}, "total_reclaimable_bytes": 0}
    total = 0
    for origin in _archive_origins(args):
        scan = scan_archive(origin=origin)
        eligible = [i for i in scan["eligible"] if _archive_ws_match(i, args.workspace)]
        blocked = [i for i in scan["blocked"] if _archive_ws_match(i, args.workspace)]
        purgeable = _purgeable_entries(origin, args.workspace)
        repo = scan_repo_artifacts(args.workspace, origin=origin) if args.include_repo else None
        reclaim = sum(int(i.get("size_bytes") or 0) for i in eligible) + sum(
            int(i.get("archive_size_bytes") or 0) for i in purgeable
        )
        total += reclaim
        payload["origins"][origin] = {
            "candidates": eligible,
            "blocked": blocked,
            "purgeable": purgeable,
            "repo": repo,
            "reclaimable_bytes": reclaim,
        }
        if args.json:
            continue
        print(t("archive.scan.title", origin=origin))
        print(t("archive.scan.candidates_header", count=len(eligible)))
        for item in eligible or []:
            print(
                t(
                    "archive.item.candidate",
                    item_id=item["item_id"],
                    kind=item["kind"],
                    size=_fmt_bytes(item.get("size_bytes")),
                    age_days=item.get("age_days"),
                    workspace=item.get("workspace") or "-",
                )
            )
        if not eligible:
            print(t("archive.none"))
        print(t("archive.scan.blocked_header", count=len(blocked)))
        for item in blocked:
            print(
                t(
                    "archive.item.blocked",
                    item_id=item["item_id"],
                    kind=item["kind"],
                    reasons=_archive_reasons(item.get("blocked_reasons")),
                )
            )
        if not blocked:
            print(t("archive.none"))
        print(t("archive.scan.purgeable_header", count=len(purgeable)))
        for item in purgeable:
            print(
                t(
                    "archive.item.purgeable",
                    item_id=item["item_id"],
                    kind=item.get("kind"),
                    size=_fmt_bytes(item.get("archive_size_bytes")),
                    archived_at=item.get("archived_at"),
                )
            )
        if not purgeable:
            print(t("archive.none"))
        if repo is not None:
            _print_repo_scan(repo)
    payload["total_reclaimable_bytes"] = total
    if args.json:
        _archive_json(payload)
    else:
        print(t("archive.scan.total", size=_fmt_bytes(total)))
    return 0


def _print_archive_blocked(blocked: list[Mapping[str, Any]]) -> None:
    print(t("archive.run.blocked_header", count=len(blocked)))
    for item in blocked:
        print(
            t(
                "archive.item.blocked",
                item_id=item.get("item_id") or item.get("rel_path"),
                kind=item.get("kind") or "-",
                reasons=_archive_reasons(item.get("blocked_reasons")),
            )
        )


def _cmd_archive_run(args: argparse.Namespace) -> int:
    from .archive import archive_items, scan_archive

    domains = {"run": ("runs",), "plan": ("plans",), "all": ("runs", "plans")}[args.type]
    exit_code = 0
    results: dict[str, Any] = {}
    for origin in _archive_origins(args):
        ids: list[str] | None = list(args.ids) if args.ids else None
        if ids is None and args.workspace:
            scan = scan_archive(origin=origin, domains=domains)
            ids = [i["item_id"] for i in scan["eligible"] if _archive_ws_match(i, args.workspace)]
        res = archive_items(ids, origin=origin, domains=domains, apply=bool(args.apply), operator_surface="cli")
        results[origin] = res
        if res.get("errors"):
            exit_code = 1
        if args.json:
            continue
        if res.get("dry_run"):
            print(t("archive.run.dry_run_title", origin=origin))
            would = res.get("would_archive") or []
            print(t("archive.run.would_archive", count=len(would)))
            for item in would:
                print(
                    t(
                        "archive.run.would_item",
                        item_id=item["item_id"],
                        kind=item["kind"],
                        size=_fmt_bytes(item.get("size_bytes")),
                    )
                )
            if not would:
                print(t("archive.run.nothing"))
        else:
            done = res.get("archived") or []
            print(t("archive.run.archived_header", count=len(done)))
            for item in done:
                print(
                    t(
                        "archive.run.archived_item",
                        item_id=item["item_id"],
                        kind=item.get("kind"),
                        raw=_fmt_bytes(item.get("original_size_bytes")),
                        compressed=_fmt_bytes(item.get("archive_size_bytes")),
                    )
                )
            print(t("archive.run.done", count=len(done), origin=origin))
        if res.get("blocked"):
            _print_archive_blocked(res["blocked"])
        if res.get("not_found"):
            print(t("archive.run.not_found", ids=", ".join(res["not_found"])))
        errs = res.get("errors") or []
        if errs:
            print(t("archive.run.errors_header", count=len(errs)))
            for err in errs:
                print(t("archive.run.error_item", item_id=err.get("item_id"), error=err.get("error")))
    if args.json:
        _archive_json({"origins": results})
    return exit_code


def _cmd_archive_list(args: argparse.Namespace) -> int:
    from .archive import list_archived, load_retention_config

    purge_days = int(load_retention_config()["purge_after_archive_days"])
    kind = {"run": "run", "plan": "plan", "repo": "repo_temp"}.get(args.type) if args.type else None
    out: dict[str, list[dict[str, Any]]] = {}
    for origin in _archive_origins(args):
        rows = [
            e
            for e in list_archived(origin=origin, kind=kind)
            if _archive_ws_match(e, args.workspace) and (not args.pinned or e.get("pinned"))
        ]
        out[origin] = rows
        if args.json:
            continue
        if not rows:
            print(t("archive.list.empty", origin=origin))
            continue
        print(t("archive.list.title", origin=origin, count=len(rows)))
        for e in rows:
            left = _archive_purge_days_left(e, purge_days)
            if e.get("pinned"):
                purge = t("archive.list.purge_never")
            elif left is None or left <= 0:
                purge = t("archive.list.purge_now")
            else:
                purge = t("archive.list.purge_in", days=left)
            print(
                t(
                    "archive.list.row",
                    item_id=e["item_id"],
                    kind=e.get("kind"),
                    workspace=e.get("workspace") or e.get("workspace_key") or "-",
                    status=e.get("status") or "-",
                    archived_at=e.get("archived_at") or "-",
                    raw=_fmt_bytes(e.get("original_size_bytes")),
                    compressed=_fmt_bytes(e.get("archive_size_bytes")),
                    pin=t("archive.list.pin_badge") if e.get("pinned") else "",
                    purge=purge,
                )
            )
    if args.json:
        _archive_json({"origins": out})
    return 0


def _cmd_archive_restore(args: argparse.Namespace) -> int:
    from .archive import restore_item

    origin = _cmd_origin(args)
    try:
        res = restore_item(args.item_id, origin=origin, operator_surface="cli")
    except (OSError, ValueError, RuntimeError) as exc:
        print(t("cli.error.prefix", message=exc), file=sys.stderr)
        return 1
    if args.json:
        _archive_json(res)
    else:
        print(t("archive.restore.done", item_id=res["item_id"], path=res["restored_path"]))
    return 0


def _confirm_purge(count: int) -> bool:
    try:
        answer = input(t("archive.purge.confirm_prompt", count=count))
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _cmd_archive_purge(args: argparse.Namespace) -> int:
    from .archive import purge_items

    results: dict[str, Any] = {}
    for origin in _archive_origins(args):
        ids = list(args.ids) if args.ids else None
        preview = purge_items(ids, apply=False, origin=origin, operator_surface="cli")
        would = preview.get("would_purge") or []
        res: dict[str, Any] = preview
        if not args.json:
            print(t("archive.purge.dry_run_title", origin=origin))
            print(t("archive.purge.would_purge", count=len(would)))
            for item in would:
                print(
                    t(
                        "archive.purge.item",
                        item_id=item["item_id"],
                        kind=item.get("kind"),
                        size=_fmt_bytes(item.get("archive_size_bytes")),
                    )
                )
            if not would:
                print(t("archive.purge.nothing"))
            if preview.get("blocked"):
                _print_archive_blocked(preview["blocked"])
            if preview.get("not_found"):
                print(t("archive.run.not_found", ids=", ".join(preview["not_found"])))
        if args.apply and would:
            confirmed = bool(args.yes)
            if not confirmed:
                if not _is_interactive_tty():
                    print(t("archive.purge.noninteractive"), file=sys.stderr)
                    return 1
                confirmed = _confirm_purge(len(would))
                if not confirmed:
                    print(t("archive.purge.aborted"))
                    return 1
            res = purge_items(
                [i["item_id"] for i in would],
                apply=True,
                confirm=True,
                origin=origin,
                operator_surface="cli",
            )
            if not args.json:
                purged = res.get("purged") or []
                print(t("archive.purge.purged_header", count=len(purged)))
                print(t("archive.purge.done", count=len(purged), origin=origin))
        results[origin] = res
    if args.json:
        _archive_json({"origins": results})
    return 0


def _cmd_archive_pin(args: argparse.Namespace, *, pinned: bool) -> int:
    from .archive import set_pin

    origin = _cmd_origin(args)
    res = set_pin(args.item_id, pinned, origin=origin, operator_surface="cli")
    if args.json:
        _archive_json(res)
    else:
        key = "archive.pin.done" if pinned else "archive.unpin.done"
        print(t(key, item_id=res["item_id"], origin=origin))
    return 0


def _cmd_archive_pin_on(args: argparse.Namespace) -> int:
    return _cmd_archive_pin(args, pinned=True)


def _cmd_archive_pin_off(args: argparse.Namespace) -> int:
    return _cmd_archive_pin(args, pinned=False)


def _cmd_archive_repo(args: argparse.Namespace) -> int:
    from .archive import archive_repo_temp, scan_repo_artifacts

    origin = _cmd_origin(args)
    if not args.archive_temp:
        res = scan_repo_artifacts(args.workspace, origin=origin)
        if args.json:
            _archive_json(res)
            return 0
        print(t("archive.repo.title", repo=res["repo_path"]))
        _print_repo_scan(res)
        print(t("archive.repo.hint_temp"))
        return 0

    res = archive_repo_temp(args.workspace, origin=origin, apply=bool(args.apply), operator_surface="cli")
    if args.json:
        _archive_json(res)
        return 1 if res.get("errors") else 0
    print(t("archive.repo.title", repo=res.get("repo_path")))
    if res.get("degraded") or res.get("read_only"):
        print(t("archive.repo.degraded"))
    if res.get("dry_run"):
        print(t("archive.repo.temp_dry_run"))
        would = res.get("would_archive") or []
        print(t("archive.repo.would_archive", count=len(would)))
        for item in would:
            print(
                t(
                    "archive.run.would_item",
                    item_id=item["rel_path"],
                    kind=item.get("kind", "repo_temp"),
                    size=_fmt_bytes(item.get("size_bytes")),
                )
            )
    else:
        done = res.get("archived") or []
        print(t("archive.repo.archived_header", count=len(done)))
        for item in done:
            print(
                t(
                    "archive.run.archived_item",
                    item_id=item.get("rel_path") or item.get("item_id"),
                    kind=item.get("kind", "repo_temp"),
                    raw=_fmt_bytes(item.get("original_size_bytes")),
                    compressed=_fmt_bytes(item.get("archive_size_bytes")),
                )
            )
    if res.get("blocked"):
        _print_archive_blocked(res["blocked"])
    for err in res.get("errors") or []:
        print(t("archive.run.error_item", item_id=err.get("item_id"), error=err.get("error")))
    return 1 if res.get("errors") else 0


def _maybe_print_archive_hint(args: argparse.Namespace) -> None:
    """Print a single subtle archive hint (text mode only); never fails the host command."""
    if getattr(args, "json", False):
        return
    try:
        from .archive import get_archive_summary

        summary = get_archive_summary(origin=_cmd_origin(args))
        candidates = int(summary.get("eligible_count") or 0)
        purgeable = int(summary.get("purge_eligible_count") or 0)
        if candidates > 0 or purgeable > 0:
            print(t("archive.hint.pending", candidates=candidates, purgeable=purgeable))
    except Exception:
        return


def _list_archived_runs(origin: str) -> list[dict[str, Any]]:
    from .archive import list_archived

    return list_archived(origin=origin, kind="run")


def _inspect_archived_fallback(args: argparse.Namespace, origin: str) -> int | None:
    """Read-only inspect preview for archived runs; returns None when not archived."""
    from .archive import extract_archive_preview

    try:
        preview = extract_archive_preview(args.run_id, origin=origin)
    except (FileNotFoundError, OSError, ValueError):
        return None
    pdir = Path(preview["preview_dir"])
    manifest_path = min(pdir.rglob("manifest.json"), key=lambda p: len(p.parts), default=None)
    if manifest_path is None:
        print(t("archive.inspect.no_manifest", run_id=args.run_id), file=sys.stderr)
        return 1
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(t("archive.inspect.no_manifest", run_id=args.run_id), file=sys.stderr)
        return 1
    run_root = manifest_path.parent
    results = manifest.get("results") or {}
    tasks: list[dict[str, Any]] = []
    for tid, res in results.items():
        if args.task and tid != args.task:
            continue
        res = res if isinstance(res, dict) else {}
        tasks.append(
            {
                "task_id": tid,
                "result": res,
                "diff_path": str(run_root / "tasks" / tid / "diff.patch"),
            }
        )
    payload = {
        "archived": True,
        "run_id": manifest.get("run_id") or preview["item_id"],
        "run_name": manifest.get("run_name") or "-",
        "status": manifest.get("status") or "-",
        "preview_dir": str(pdir),
        "tasks": tasks,
    }
    if args.json:
        _archive_json(payload)
        return 0
    print(t("archive.inspect.banner", run_id=payload["run_id"]))
    print(
        t(
            "cli.inspect.title",
            run_id=payload["run_id"],
            run_name=payload["run_name"],
            status=payload["status"],
        )
    )
    for item in tasks:
        res = item["result"]
        print(f"\n#### Task `{item['task_id']}`")
        print(
            t(
                "cli.inspect.task_meta",
                status=res.get("status", "-"),
                worker=res.get("worker", "-"),
                model=res.get("model", "-"),
                session_id=res.get("session_id", "-"),
            )
        )
        print(t("cli.inspect.changed_files", files=res.get("changed_files") or t("cli.common.none")))
        if res.get("error"):
            print(t("cli.inspect.error", error=res["error"]))
        print(t("cli.inspect.diff_file", path=item["diff_path"]))
        if res.get("response_summary"):
            print(t("cli.inspect.response_summary", summary=str(res["response_summary"])[:600]))
    return 0


def build_parser() -> argparse.ArgumentParser:
    from . import __version__

    parser = argparse.ArgumentParser(
        prog="castrun",
        description=t("cli.argparse.description"),
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"castrun {__version__}",
    )
    _add_lang_arg(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser(
        "init",
        help=t("cli.argparse.init.help"),
        description=t("cli.argparse.init.help"),
    )
    p_init.add_argument("--force", action="store_true", help=t("cli.argparse.init.force"))
    _add_origin_arg(p_init)
    _add_lang_arg(p_init, suppress_default=True)
    p_init.set_defaults(func=_cmd_init)

    p_ws = sub.add_parser(
        "workspaces",
        help=t("cli.argparse.workspaces.help"),
        description=t("cli.argparse.workspaces.help"),
    )
    p_ws.add_argument("--json", action="store_true")
    _add_origin_arg(p_ws)
    _add_lang_arg(p_ws, suppress_default=True)
    p_ws.set_defaults(func=_cmd_workspaces)

    p_probe = sub.add_parser(
        "probe",
        help=t("cli.argparse.probe.help"),
        description=t("cli.argparse.probe.help"),
    )
    p_probe.add_argument("workspace", help=t("cli.argparse.probe.workspace"))
    p_probe.add_argument("--json", action="store_true", help=t("cli.argparse.probe.json"))
    _add_origin_arg(p_probe)
    _add_lang_arg(p_probe, suppress_default=True)
    p_probe.set_defaults(func=_cmd_probe)

    p_disc = sub.add_parser(
        "discover",
        aliases=["workers"],
        help=t("cli.argparse.discover.help"),
        description=t("cli.argparse.discover.help"),
    )
    p_disc.add_argument("--all", action="store_true", help=t("cli.argparse.discover.all"))
    p_disc.add_argument("--json", action="store_true", help=t("cli.argparse.discover.json"))
    _add_origin_arg(p_disc)
    _add_lang_arg(p_disc, suppress_default=True)
    p_disc.set_defaults(func=_cmd_discover)

    p_doc = sub.add_parser(
        "doctor",
        help=t("cli.argparse.doctor.help"),
        description=t("cli.argparse.doctor.help"),
    )
    p_doc.add_argument(
        "workspace",
        nargs="?",
        default=None,
        help=t("cli.argparse.doctor.workspace"),
    )
    p_doc.add_argument(
        "--live",
        action="store_true",
        help=t("cli.argparse.doctor.live"),
    )
    p_doc.add_argument(
        "--json",
        action="store_true",
        help=t("cli.argparse.doctor.json"),
    )
    _add_origin_arg(p_doc)
    _add_lang_arg(p_doc, suppress_default=True)
    p_doc.set_defaults(func=_cmd_doctor)

    p_models = sub.add_parser(
        "models",
        help=t("cli.argparse.models.help"),
        description=t("cli.argparse.models.help"),
    )
    p_models.add_argument("--worker")
    p_models.add_argument("--live", action="store_true")
    _add_origin_arg(p_models)
    _add_lang_arg(p_models, suppress_default=True)
    p_models.set_defaults(func=_cmd_models)

    p_quota = sub.add_parser(
        "quota",
        help=t("cli.argparse.quota.help"),
        description=t("cli.argparse.quota.help"),
    )
    _add_origin_arg(p_quota)
    _add_lang_arg(p_quota, suppress_default=True)
    q_sub = p_quota.add_subparsers(dest="quota_action", required=True)
    q_show = q_sub.add_parser(
        "show",
        help=t("cli.argparse.quota.show.help"),
        description=t("cli.argparse.quota.show.help"),
    )
    q_show.add_argument("--refresh", action="store_true")
    q_show.add_argument("--json", action="store_true")
    _add_origin_arg(q_show, suppress_default=True)
    _add_lang_arg(q_show, suppress_default=True)
    q_show.set_defaults(func=_cmd_quota)

    q_set = q_sub.add_parser(
        "set",
        help=t("cli.argparse.quota.set.help"),
        description=t("cli.argparse.quota.set.help"),
    )
    q_set.add_argument("worker", choices=["cursor"])
    q_set.add_argument("level", choices=["normal", "low", "exhausted"])
    _add_origin_arg(q_set, suppress_default=True)
    _add_lang_arg(q_set, suppress_default=True)
    q_set.set_defaults(func=_cmd_quota)

    q_clear = q_sub.add_parser(
        "clear",
        help=t("cli.argparse.quota.clear.help"),
        description=t("cli.argparse.quota.clear.help"),
    )
    _add_origin_arg(q_clear, suppress_default=True)
    _add_lang_arg(q_clear, suppress_default=True)
    q_clear.set_defaults(func=_cmd_quota)

    q_login = q_sub.add_parser(
        "login",
        help=t("cli.argparse.quota.login.help"),
        description=t("cli.argparse.quota.login.help"),
    )
    q_login.add_argument("--code", help=t("cli.argparse.quota.login.code"))
    _add_origin_arg(q_login, suppress_default=True)
    _add_lang_arg(q_login, suppress_default=True)
    q_login.set_defaults(func=_cmd_quota)

    p_plan = sub.add_parser(
        "plan",
        help=t("cli.argparse.plan.help"),
        description=t("cli.argparse.plan.help"),
    )
    p_plan.add_argument("workspace", help=t("cli.argparse.plan.workspace"))
    p_plan.add_argument("requirement", nargs="?", help=t("cli.argparse.plan.requirement"))
    p_plan.add_argument("--req-file", help=t("cli.argparse.plan.req_file"))
    p_plan.add_argument("--name", help=t("cli.argparse.plan.name"))
    p_plan.add_argument(
        "--profile",
        choices=["fast", "balanced", "strong"],
        default="balanced",
        help=t("cli.argparse.plan.profile"),
    )
    p_plan.add_argument("--model", help=t("cli.argparse.plan.model"))
    p_plan.add_argument(
        "--exec-worker",
        choices=["codebuddy", "cursor", "antigravity"],
        help=t("cli.argparse.plan.exec_worker"),
    )
    p_plan.add_argument(
        "--exec-profile",
        choices=["fast", "balanced", "strong"],
        default="fast",
        help=t("cli.argparse.plan.exec_profile"),
    )
    p_plan.add_argument("--write-repo", action="append", help=t("cli.argparse.plan.write_repo"))
    p_plan.add_argument("--read-repo", action="append", help=t("cli.argparse.plan.read_repo"))
    p_plan.add_argument("--context", action="append", help=t("cli.argparse.plan.context"))
    p_plan.add_argument(
        "--out-dir",
        help=t("cli.argparse.plan.out_dir"),
    )
    p_plan.add_argument("--timeout", type=int, help=t("cli.argparse.plan.timeout"))
    p_plan.add_argument("--dry-run", action="store_true", help=t("cli.argparse.plan.dry_run"))
    p_plan.add_argument("--detach", action="store_true", help=t("cli.argparse.plan.detach"))
    p_plan.add_argument("--refresh-quota", action="store_true")
    p_plan.add_argument(
        "--with-qa",
        action="store_true",
        help=t("cli.argparse.plan.with_qa"),
    )
    p_plan.add_argument("--qa-url", help=t("cli.argparse.plan.qa_url"))
    p_plan.add_argument(
        "--qa-entry",
        choices=["url", "borrow"],
        default="url",
        help=t("cli.argparse.plan.qa_entry"),
    )
    p_plan.add_argument(
        "--qa-level",
        choices=["L0", "L0+L1"],
        default="L0+L1",
        help=t("cli.argparse.plan.qa_level"),
    )
    p_plan.add_argument("--qa-start-cmd", help=t("cli.argparse.plan.qa_start_cmd"))
    p_plan.add_argument("--qa-ready-url", help=t("cli.argparse.plan.qa_ready_url"))
    p_plan.add_argument("--qa-ready-timeout", type=int, help=t("cli.argparse.plan.qa_ready_timeout"))
    _add_origin_arg(p_plan)
    _add_lang_arg(p_plan, suppress_default=True)
    p_plan.set_defaults(func=_cmd_plan)

    p_prev = sub.add_parser(
        "preview",
        help=t("cli.argparse.preview.help"),
        description=t("cli.argparse.preview.help"),
    )
    p_prev.add_argument("plan", help=t("cli.argparse.common.plan_path"))
    p_prev.add_argument("--refresh-quota", action="store_true")
    p_prev.add_argument("--json", action="store_true")
    p_prev.add_argument("--strict", action="store_true", help=t("cli.argparse.preview.strict"))
    p_prev.add_argument("--probe", action="store_true", help=t("cli.argparse.preview.probe"))
    p_prev.add_argument("--caller-conv", help=t("cli.argparse.preview.caller_conv"))
    _add_origin_arg(p_prev)
    _add_lang_arg(p_prev, suppress_default=True)
    p_prev.set_defaults(func=_cmd_preview)

    p_run = sub.add_parser(
        "run",
        help=t("cli.argparse.run.help"),
        description=t("cli.argparse.run.help"),
    )
    p_run.add_argument("plan", help=t("cli.argparse.common.plan_path"))
    p_run.add_argument("--run-id", help=t("cli.argparse.run.run_id"))
    p_run.add_argument("--detach", action="store_true", help=t("cli.argparse.run.detach"))
    p_run.add_argument("--refresh-quota", action="store_true")
    p_run.add_argument("--no-notify", action="store_true", help=t("cli.argparse.run.no_notify"))
    p_run.add_argument(
        "--trust-repo-hooks",
        action="store_true",
        help=t("cli.argparse.run.trust_repo_hooks"),
    )
    p_run.add_argument(
        "--ignore-preflight",
        action="store_true",
        help=t("cli.argparse.run.ignore_preflight"),
    )
    p_run.add_argument(
        "--allow-concurrent",
        action="store_true",
        help=t("cli.argparse.run.allow_concurrent"),
    )
    p_run.add_argument("--detached-child", action="store_true", help=argparse.SUPPRESS)
    _add_origin_arg(p_run)
    _add_lang_arg(p_run, suppress_default=True)
    p_run.set_defaults(func=_cmd_run)

    p_list = sub.add_parser(
        "list",
        help=t("cli.argparse.list.help"),
        description=t("cli.argparse.list.help"),
    )
    p_list.add_argument("--limit", type=int, default=20, help=t("cli.argparse.list.limit"))
    p_list.add_argument("--archived", action="store_true", help=t("cli.argparse.list.archived"))
    p_list.add_argument("--json", action="store_true")
    _add_origin_arg(p_list)
    _add_lang_arg(p_list, suppress_default=True)
    p_list.set_defaults(func=_cmd_list)

    p_watch = sub.add_parser(
        "watch",
        help=t("cli.argparse.watch.help"),
        description=t("cli.argparse.watch.help"),
    )
    p_watch.add_argument("run_id")
    p_watch.add_argument("--interval", type=float, default=2.0, help=t("cli.argparse.watch.interval"))
    _add_origin_arg(p_watch)
    _add_lang_arg(p_watch, suppress_default=True)
    p_watch.set_defaults(func=_cmd_watch)

    p_hand = sub.add_parser(
        "handoff",
        help=t("cli.argparse.handoff.help"),
        description=t("cli.argparse.handoff.help"),
    )
    p_hand.add_argument("run_id")
    _add_origin_arg(p_hand)
    _add_lang_arg(p_hand, suppress_default=True)
    p_hand.set_defaults(func=_cmd_handoff)

    p_aud = sub.add_parser(
        "audit",
        help=t("cli.argparse.audit.help"),
        description=t("cli.argparse.audit.help"),
    )
    p_aud.add_argument("conversation_id", nargs="?", help=t("cli.argparse.audit.conversation_id"))
    p_aud.add_argument("--threshold", type=int, default=100_000, help=t("cli.argparse.audit.threshold"))
    p_aud.add_argument("--runs", action="store_true", help=t("cli.argparse.audit.runs"))
    p_aud.add_argument("--days", type=int, default=None, help=t("cli.argparse.audit.days"))
    p_aud.add_argument("--limit", type=int, default=None, help=t("cli.argparse.audit.limit"))
    p_aud.add_argument("--workspace", default=None, help=t("cli.argparse.audit.workspace"))
    p_aud.add_argument(
        "--mode",
        choices=["all", "run", "cast"],
        default=None,
        help=t("cli.argparse.audit.mode"),
    )
    p_aud.add_argument("--all-origins", action="store_true", help=t("cli.argparse.audit.all_origins"))
    p_aud.add_argument("--json", action="store_true")
    _add_origin_arg(p_aud)
    _add_lang_arg(p_aud, suppress_default=True)
    p_aud.set_defaults(func=_cmd_audit)

    p_scout = sub.add_parser(
        "scout",
        help=t("cli.argparse.scout.help"),
        description=t("cli.argparse.scout.help"),
    )
    p_scout.add_argument("workspace", help=t("cli.argparse.scout.workspace"))
    p_scout.add_argument("question", help=t("cli.argparse.scout.question"))
    p_scout.add_argument("--context", action="append", help=t("cli.argparse.scout.context"))
    p_scout.add_argument("--timeout", type=int, default=600)
    _add_origin_arg(p_scout)
    _add_lang_arg(p_scout, suppress_default=True)
    p_scout.set_defaults(func=_cmd_scout)

    p_cast = sub.add_parser(
        "cast",
        help=t("cli.argparse.cast.help"),
        add_help=False,
    )
    p_cast.add_argument("cast_args", nargs=argparse.REMAINDER)
    p_cast.set_defaults(func=_cmd_cast)

    p_stat = sub.add_parser(
        "status",
        help=t("cli.argparse.status.help"),
        description=t("cli.argparse.status.help"),
    )
    p_stat.add_argument("run_id")
    p_stat.add_argument("--json", action="store_true")
    _add_origin_arg(p_stat)
    _add_lang_arg(p_stat, suppress_default=True)
    p_stat.set_defaults(func=_cmd_status)

    p_insp = sub.add_parser(
        "inspect",
        help=t("cli.argparse.inspect.help"),
        description=t("cli.argparse.inspect.help"),
    )
    p_insp.add_argument("run_id")
    p_insp.add_argument("--task", help=t("cli.argparse.inspect.task"))
    p_insp.add_argument("--json", action="store_true")
    _add_origin_arg(p_insp)
    _add_lang_arg(p_insp, suppress_default=True)
    p_insp.set_defaults(func=_cmd_inspect)

    p_reply = sub.add_parser(
        "reply",
        help=t("cli.argparse.reply.help"),
        description=t("cli.argparse.reply.help"),
    )
    p_reply.add_argument("run_id", help=t("cli.argparse.reply.run_id"))
    p_reply.add_argument("task_id", nargs="?", default=None, help=t("cli.argparse.reply.task_id"))
    p_reply.add_argument("answer", nargs="?", default=None, help=t("cli.argparse.reply.answer"))
    p_reply.add_argument("--option", dest="option_id", help=t("cli.argparse.reply.option"))
    p_reply.add_argument("--answer", dest="answer_opt", default=None, help=t("cli.argparse.reply.answer"))
    p_reply.add_argument("--escalate", action="store_true", help=t("cli.argparse.reply.escalate"))
    p_reply.add_argument("--abort", action="store_true", help=t("cli.argparse.reply.abort"))
    p_reply.add_argument("--detach", action="store_true", help=t("cli.argparse.reply.detach"))
    p_reply.add_argument("--json", action="store_true", help=t("cli.argparse.reply.json"))
    _add_origin_arg(p_reply)
    _add_lang_arg(p_reply, suppress_default=True)
    p_reply.set_defaults(func=_cmd_reply)

    p_res = sub.add_parser(
        "resume",
        help=t("cli.argparse.resume.help"),
        description=t("cli.argparse.resume.help"),
    )
    p_res.add_argument("run_id")
    p_res.add_argument("task_id")
    p_res.add_argument("--prompt", required=True)
    p_res.add_argument("--escalate", action="store_true")
    p_res.add_argument("--fresh", action="store_true", help=t("cli.argparse.resume.fresh"))
    p_res.add_argument("--worker")
    p_res.add_argument("--model")
    p_res.add_argument(
        "--trust-repo-hooks",
        action="store_true",
        help=t("cli.argparse.run.trust_repo_hooks"),
    )
    _add_origin_arg(p_res)
    _add_lang_arg(p_res, suppress_default=True)
    p_res.set_defaults(func=_cmd_resume)

    p_verify = sub.add_parser(
        "verify",
        help=t("cli.argparse.verify.help"),
        description=t("cli.argparse.verify.help"),
    )
    p_verify.add_argument("run_id", help=t("cli.argparse.verify.run_id"))
    p_verify.add_argument("task_id", help=t("cli.argparse.verify.task_id"))
    p_verify.add_argument("--cmd", help=t("cli.argparse.verify.cmd"))
    p_verify.add_argument("--update-plan", action="store_true", help=t("cli.argparse.verify.update_plan"))
    p_verify.add_argument(
        "--trust-repo-hooks",
        action="store_true",
        help=t("cli.argparse.run.trust_repo_hooks"),
    )
    p_verify.add_argument("--json", action="store_true", help=t("cli.argparse.verify.json"))
    _add_origin_arg(p_verify)
    _add_lang_arg(p_verify, suppress_default=True)
    p_verify.set_defaults(func=_cmd_verify)

    p_resume_run = sub.add_parser(
        "resume-run",
        help=t("cli.argparse.resume_run.help"),
        description=t("cli.argparse.resume_run.help"),
    )
    p_resume_run.add_argument("run_id")
    p_resume_run.add_argument(
        "--no-verify-failed",
        action="store_true",
        help=t("cli.argparse.resume_run.no_verify_failed"),
    )
    p_resume_run.add_argument("--refresh-quota", action="store_true")
    p_resume_run.add_argument("--detach", action="store_true", help=t("cli.argparse.resume_run.detach"))
    p_resume_run.add_argument(
        "--trust-repo-hooks",
        action="store_true",
        help=t("cli.argparse.run.trust_repo_hooks"),
    )
    p_resume_run.add_argument(
        "--ignore-preflight",
        action="store_true",
        help=t("cli.argparse.run.ignore_preflight"),
    )
    p_resume_run.add_argument(
        "--allow-concurrent",
        action="store_true",
        help=t("cli.argparse.resume_run.allow_concurrent"),
    )
    p_resume_run.add_argument("--detached-child", action="store_true", help=argparse.SUPPRESS)
    _add_origin_arg(p_resume_run)
    _add_lang_arg(p_resume_run, suppress_default=True)
    p_resume_run.set_defaults(func=_cmd_resume_run)

    p_merge = sub.add_parser(
        "merge",
        help=t("cli.argparse.merge.help"),
        description=t("cli.argparse.merge.help"),
    )
    p_merge.add_argument("run_id")
    p_merge.add_argument("--task", action="append", help=t("cli.argparse.merge.task"))
    _add_origin_arg(p_merge)
    _add_lang_arg(p_merge, suppress_default=True)
    p_merge.set_defaults(func=_cmd_merge)

    p_clean = sub.add_parser(
        "cleanup",
        help=t("cli.argparse.cleanup.help"),
        description=t("cli.argparse.cleanup.help"),
    )
    p_clean.add_argument("run_id")
    p_clean.add_argument("--keep-branches", action="store_true")
    _add_origin_arg(p_clean)
    _add_lang_arg(p_clean, suppress_default=True)
    p_clean.set_defaults(func=_cmd_cleanup)

    p_arch = sub.add_parser(
        "archive",
        help=t("cli.argparse.archive.help"),
        description=t("cli.argparse.archive.help"),
    )
    _add_lang_arg(p_arch, suppress_default=True)
    arch_sub = p_arch.add_subparsers(dest="archive_action", required=True)

    def _arch_common(
        sp: argparse.ArgumentParser,
        *,
        workspace: bool = True,
        all_origins: bool = True,
    ) -> None:
        if workspace:
            sp.add_argument("--workspace", default=None, help=t("cli.argparse.archive.workspace"))
        if all_origins:
            sp.add_argument(
                "--all-origins", action="store_true", help=t("cli.argparse.archive.all_origins")
            )
        sp.add_argument("--json", action="store_true")
        _add_origin_arg(sp, suppress_default=True)
        _add_lang_arg(sp, suppress_default=True)

    a_scan = arch_sub.add_parser(
        "scan",
        help=t("cli.argparse.archive.scan.help"),
        description=t("cli.argparse.archive.scan.help"),
    )
    a_scan.add_argument("--include-repo", action="store_true", help=t("cli.argparse.archive.include_repo"))
    _arch_common(a_scan)
    a_scan.set_defaults(func=_cmd_archive_scan)

    a_run = arch_sub.add_parser(
        "run",
        help=t("cli.argparse.archive.run.help"),
        description=t("cli.argparse.archive.run.help"),
    )
    a_run.add_argument("ids", nargs="*", help=t("cli.argparse.archive.ids"))
    a_run.add_argument("--apply", action="store_true", help=t("cli.argparse.archive.apply"))
    a_run.add_argument(
        "--type", choices=["run", "plan", "all"], default="all", help=t("cli.argparse.archive.type")
    )
    _arch_common(a_run)
    a_run.set_defaults(func=_cmd_archive_run)

    a_list = arch_sub.add_parser(
        "list",
        help=t("cli.argparse.archive.list.help"),
        description=t("cli.argparse.archive.list.help"),
    )
    a_list.add_argument(
        "--type", choices=["run", "plan", "repo"], default=None, help=t("cli.argparse.archive.list_type")
    )
    a_list.add_argument("--pinned", action="store_true", help=t("cli.argparse.archive.pinned"))
    _arch_common(a_list)
    a_list.set_defaults(func=_cmd_archive_list)

    a_restore = arch_sub.add_parser(
        "restore",
        help=t("cli.argparse.archive.restore.help"),
        description=t("cli.argparse.archive.restore.help"),
    )
    a_restore.add_argument("item_id", help=t("cli.argparse.archive.restore_id"))
    _arch_common(a_restore, workspace=False, all_origins=False)
    a_restore.set_defaults(func=_cmd_archive_restore)

    a_purge = arch_sub.add_parser(
        "purge",
        help=t("cli.argparse.archive.purge.help"),
        description=t("cli.argparse.archive.purge.help"),
    )
    a_purge.add_argument("ids", nargs="*", help=t("cli.argparse.archive.purge_ids"))
    a_purge.add_argument("--apply", action="store_true", help=t("cli.argparse.archive.apply"))
    a_purge.add_argument("--yes", "-y", action="store_true", help=t("cli.argparse.archive.yes"))
    _arch_common(a_purge, workspace=False)
    a_purge.set_defaults(func=_cmd_archive_purge, workspace=None)

    for name, func in (("pin", _cmd_archive_pin_on), ("unpin", _cmd_archive_pin_off)):
        a_pin = arch_sub.add_parser(
            name,
            help=t(f"cli.argparse.archive.{name}.help"),
            description=t(f"cli.argparse.archive.{name}.help"),
        )
        a_pin.add_argument("item_id", help=t("cli.argparse.archive.pin_id"))
        _arch_common(a_pin, workspace=False, all_origins=False)
        a_pin.set_defaults(func=func)

    a_repo = arch_sub.add_parser(
        "repo",
        help=t("cli.argparse.archive.repo.help"),
        description=t("cli.argparse.archive.repo.help"),
    )
    a_repo.add_argument("workspace", help=t("cli.argparse.archive.repo_workspace"))
    a_repo.add_argument("--archive-temp", action="store_true", help=t("cli.argparse.archive.archive_temp"))
    a_repo.add_argument("--apply", action="store_true", help=t("cli.argparse.archive.apply"))
    _arch_common(a_repo, workspace=False, all_origins=False)
    a_repo.set_defaults(func=_cmd_archive_repo)

    p_rb = sub.add_parser(
        "rollback",
        help=t("cli.argparse.rollback.help"),
        description=t("cli.argparse.rollback.help"),
    )
    p_rb.add_argument("run_id")
    p_rb.add_argument("--task", help=t("cli.argparse.rollback.task"))
    p_rb.add_argument("--repo", help=t("cli.argparse.rollback.repo"))
    p_rb.add_argument("--json", action="store_true")
    _add_origin_arg(p_rb)
    _add_lang_arg(p_rb, suppress_default=True)
    p_rb.set_defaults(func=_cmd_rollback)

    p_pause = sub.add_parser(
        "pause",
        help=t("cli.argparse.pause.help"),
        description=t("cli.argparse.pause.help"),
    )
    p_pause.add_argument("--reason", default="", help=t("cli.argparse.pause.reason"))
    p_pause.add_argument("--json", action="store_true")
    _add_origin_arg(p_pause)
    _add_lang_arg(p_pause, suppress_default=True)
    p_pause.set_defaults(func=_cmd_pause)

    p_unpause = sub.add_parser(
        "unpause",
        help=t("cli.argparse.unpause.help"),
        description=t("cli.argparse.unpause.help"),
    )
    p_unpause.add_argument("--json", action="store_true")
    _add_origin_arg(p_unpause)
    _add_lang_arg(p_unpause, suppress_default=True)
    p_unpause.set_defaults(func=_cmd_unpause)

    p_console = sub.add_parser(
        "console",
        help=t("cli.argparse.console.help"),
        description=t("cli.argparse.console.help"),
    )
    p_console.add_argument("--port", type=int, default=28891, help=t("cli.argparse.console.port"))
    p_console.add_argument("--open", action="store_true", help=t("cli.argparse.console.open"))
    _add_origin_arg(p_console)
    _add_lang_arg(p_console, suppress_default=True)
    p_console.set_defaults(func=_cmd_console)

    p_lang = sub.add_parser(
        "lang",
        help=t("cli.argparse.lang.help"),
        description=t("cli.argparse.lang.help"),
    )
    p_lang.add_argument(
        "language",
        nargs="?",
        default=None,
        help=t("cli.argparse.lang.language"),
    )
    p_lang.add_argument("--json", action="store_true")
    _add_lang_arg(p_lang, suppress_default=True)
    p_lang.set_defaults(func=_cmd_lang)

    p_overlay = sub.add_parser(
        "overlay",
        help=t("cli.argparse.overlay.help"),
        description=t("cli.argparse.overlay.help"),
    )
    _add_lang_arg(p_overlay, suppress_default=True)
    ov_sub = p_overlay.add_subparsers(dest="overlay_action", required=True)

    p_ov_start = ov_sub.add_parser(
        "start",
        help=t("cli.argparse.overlay.start.help"),
        description=t("cli.argparse.overlay.start.help"),
    )
    p_ov_start.add_argument("--standalone", action="store_true", help=t("cli.argparse.overlay.start.standalone"))
    p_ov_start.add_argument("--port", type=int, default=None, help=t("cli.argparse.overlay.start.port"))
    p_ov_start.add_argument("--json", action="store_true")
    _add_lang_arg(p_ov_start, suppress_default=True)
    p_ov_start.set_defaults(func=_cmd_overlay_start)

    p_ov_stop = ov_sub.add_parser(
        "stop",
        help=t("cli.argparse.overlay.stop.help"),
        description=t("cli.argparse.overlay.stop.help"),
    )
    p_ov_stop.add_argument("--json", action="store_true")
    _add_lang_arg(p_ov_stop, suppress_default=True)
    p_ov_stop.set_defaults(func=_cmd_overlay_stop)

    p_ov_status = ov_sub.add_parser(
        "status",
        help=t("cli.argparse.overlay.status.help"),
        description=t("cli.argparse.overlay.status.help"),
    )
    p_ov_status.add_argument("--json", action="store_true")
    _add_lang_arg(p_ov_status, suppress_default=True)
    p_ov_status.set_defaults(func=_cmd_overlay_status)

    p_ov_auth = ov_sub.add_parser(
        "authorize-host",
        help=t("cli.argparse.overlay.authorize_host.help"),
        description=t("cli.argparse.overlay.authorize_host.help"),
    )
    p_ov_auth.add_argument("host", help=t("cli.argparse.overlay.authorize_host.host"))
    p_ov_auth.add_argument("--json", action="store_true")
    _add_lang_arg(p_ov_auth, suppress_default=True)
    p_ov_auth.set_defaults(func=_cmd_overlay_authorize_host)

    p_mig = sub.add_parser(
        "migrate-origins",
        help=t("cli.argparse.migrate_origins.help"),
        description=t("cli.argparse.migrate_origins.help"),
    )
    p_mig.add_argument("--dry-run", action="store_true", help=t("cli.argparse.migrate_origins.dry_run"))
    p_mig.add_argument(
        "--default-origin",
        default="unknown",
        help=t("cli.argparse.migrate_origins.default_origin"),
    )
    p_mig.add_argument(
        "--no-backup",
        action="store_true",
        help=t("cli.argparse.migrate_origins.no_backup"),
    )
    p_mig.add_argument("--json", action="store_true")
    _add_lang_arg(p_mig, suppress_default=True)
    p_mig.set_defaults(func=_cmd_migrate_origins)

    p_restore = sub.add_parser(
        "restore-backup",
        help=t("cli.argparse.restore_backup.help"),
        description=t("cli.argparse.restore_backup.help"),
    )
    p_restore.add_argument("backup_dir", help=t("cli.argparse.restore_backup.backup_dir"))
    p_restore.add_argument("--json", action="store_true")
    _add_lang_arg(p_restore, suppress_default=True)
    p_restore.set_defaults(func=_cmd_restore_backup)

    p_self = sub.add_parser(
        "self",
        help=t("cli.argparse.self.help"),
        description=t("cli.argparse.self.help"),
    )
    _add_lang_arg(p_self, suppress_default=True)
    self_sub = p_self.add_subparsers(dest="self_action", required=True)

    p_self_update = self_sub.add_parser(
        "update",
        help=t("cli.argparse.self.update.help"),
        description=t("cli.argparse.self.update.help"),
    )
    p_self_update.add_argument("--version", help=t("cli.argparse.self.update.version"))
    p_self_update.add_argument("--archive", help=t("cli.argparse.self.update.archive"))
    p_self_update.add_argument("--core-only", action="store_true", help=t("cli.argparse.self.update.core_only"))
    p_self_update.add_argument("--pip-index", help=t("cli.argparse.self.update.pip_index"))
    p_self_update.add_argument("--release-base-url", help=t("cli.argparse.self.update.release_base_url"))
    p_self_update.add_argument("--repo", default=DEFAULT_REPO, help=t("cli.argparse.self.update.repo"))
    p_self_update.add_argument("--no-modify-path", action="store_true", help=t("cli.argparse.self.update.no_modify_path"))
    p_self_update.add_argument("--json", action="store_true")
    _add_lang_arg(p_self_update, suppress_default=True)
    p_self_update.set_defaults(func=_cmd_self_update)

    p_self_list = self_sub.add_parser(
        "list",
        help=t("cli.argparse.self.list.help"),
        description=t("cli.argparse.self.list.help"),
    )
    p_self_list.add_argument("--json", action="store_true")
    _add_lang_arg(p_self_list, suppress_default=True)
    p_self_list.set_defaults(func=_cmd_self_list)

    p_self_rollback = self_sub.add_parser(
        "rollback",
        help=t("cli.argparse.self.rollback.help"),
        description=t("cli.argparse.self.rollback.help"),
    )
    p_self_rollback.add_argument("release_id", nargs="?", default=None, help=t("cli.argparse.self.rollback.release_id"))
    p_self_rollback.add_argument("--json", action="store_true")
    _add_lang_arg(p_self_rollback, suppress_default=True)
    p_self_rollback.set_defaults(func=_cmd_self_rollback)

    p_self_sync = self_sub.add_parser(
        "sync-skills",
        help=t("cli.argparse.self.sync_skills.help"),
        description=t("cli.argparse.self.sync_skills.help"),
    )
    p_self_sync.add_argument("--clients", help=t("cli.argparse.self.sync_skills.clients"))
    p_self_sync.add_argument("--home", help=t("cli.argparse.self.sync_skills.home"))
    p_self_sync.add_argument("--dry-run", action="store_true", help=t("cli.argparse.self.sync_skills.dry_run"))
    p_self_sync.add_argument("--json", action="store_true")
    _add_lang_arg(p_self_sync, suppress_default=True)
    p_self_sync.set_defaults(func=_cmd_self_sync_skills)

    p_self_ide = self_sub.add_parser(
        "install-ide",
        help=t("cli.argparse.self.install_ide.help"),
        description=t("cli.argparse.self.install_ide.help"),
    )
    p_self_ide.add_argument(
        "--target",
        default="antigravity",
        help=t(
            "cli.argparse.self.install_ide.target",
            targets="|".join((*SUPPORTED_IDE_TARGETS, "all")),
        ),
    )
    p_self_ide.add_argument("--vsix", help=t("cli.argparse.self.install_ide.vsix"))
    p_self_ide.add_argument("--json", action="store_true")
    _add_lang_arg(p_self_ide, suppress_default=True)
    p_self_ide.set_defaults(func=_cmd_self_install_ide)

    p_self_uninstall = self_sub.add_parser(
        "uninstall",
        help=t("cli.argparse.self.uninstall.help"),
        description=t("cli.argparse.self.uninstall.help"),
    )
    p_self_uninstall.add_argument("--purge", action="store_true", help=t("cli.argparse.self.uninstall.purge"))
    p_self_uninstall.add_argument("--dry-run", action="store_true", help=t("cli.argparse.self.uninstall.dry_run"))
    p_self_uninstall.add_argument("-y", "--yes", action="store_true", help=t("cli.argparse.self.uninstall.yes"))
    p_self_uninstall.add_argument("--json", action="store_true")
    _add_lang_arg(p_self_uninstall, suppress_default=True)
    p_self_uninstall.set_defaults(func=_cmd_self_uninstall)

    return parser


SUBAGENT_BLOCK_EXIT_CODE = 5
_RECURSION_BLOCKED_COMMANDS = frozenset(
    {"run", "cast", "scout", "plan", "resume", "resume-run", "verify", "reply"}
)
_SELF_BLOCKED_COMMANDS = _RECURSION_BLOCKED_COMMANDS | frozenset({"self"})


def main(argv: list[str] | None = None) -> int:
    platform_utils.configure_stdio_utf8()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    cli_lang_applied = False
    try:
        cli_lang = _extract_cli_lang(raw_argv)
        if cli_lang is not None:
            set_runtime_lang(cli_lang)
            cli_lang_applied = True
    except ValueError as exc:
        print(t("cli.error.prefix", message=exc), file=sys.stderr)
        return 2
    try:
        parser = build_parser()
        args = parser.parse_args(raw_argv)
        if (
            os.environ.get("CASTRUN_SUBAGENT") == "1"
            or os.environ.get("CASTRUN_WORKER") == "1"
        ) and args.command in _SELF_BLOCKED_COMMANDS:
            task_id = os.environ.get("CASTRUN_WORKER_TASK_ID", "").strip()
            details = [t("cli.guard.detail_command", command=args.command)]
            if task_id:
                details.append(t("cli.guard.detail_task", task_id=task_id))
            print(
                t(
                    "cli.guard.recursion_blocked",
                    details=t("cli.guard.detail_sep").join(details),
                ),
                file=sys.stderr,
            )
            return SUBAGENT_BLOCK_EXIT_CODE
        maybe_warn_source_prod_home()
        try:
            return int(args.func(args))
        except InstallerError as exc:
            print(t("cli.error.prefix", message=exc), file=sys.stderr)
            return 1
        except CastError as exc:
            print(t("cli.error.prefix", message=exc), file=sys.stderr)
            return exc.exit_code or 1
        except ValueError as exc:
            print(t("cli.error.prefix", message=exc), file=sys.stderr)
            return 2
        except FileNotFoundError as exc:
            print(t("cli.error.prefix", message=exc), file=sys.stderr)
            run_id = getattr(args, "run_id", None)
            if run_id:
                hint = _format_run_not_found_hint(str(run_id), str(args.command), _cmd_origin(args))
                if hint:
                    print(hint, file=sys.stderr)
            return 1
    finally:
        if cli_lang_applied:
            set_runtime_lang(None)


if __name__ == "__main__":
    raise SystemExit(main())
