"""Quota audit helpers: Antigravity conversation token usage + external worker usage."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import get_home_dir
from .i18n import t as _t
from .origin import resolve_origin
from .security import ensure_within_dir, validate_safe_id
from .store import RunStore
from .usage import has_token_usage

BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
_has_token_usage = has_token_usage


def _transcript_path(conv_id: str, brain_dir: Path | None = None) -> Path:
    safe_conv_id = validate_safe_id(conv_id, label="conv_id")
    root = brain_dir or BRAIN_DIR
    return ensure_within_dir(
        root,
        root / safe_conv_id / ".system_generated" / "logs" / "transcript.jsonl",
        label="transcript_path",
    )


def latest_conversation_id(brain_dir: Path | None = None) -> str | None:
    """Most recently active conversation (by transcript mtime)."""
    root = brain_dir or BRAIN_DIR
    best: tuple[float, str] | None = None
    if not root.is_dir():
        return None
    for d in root.iterdir():
        t = d / ".system_generated" / "logs" / "transcript.jsonl"
        if t.is_file():
            m = t.stat().st_mtime
            if best is None or m > best[0]:
                best = (m, d.name)
    return best[1] if best else None


def read_model_steps(conv_id: str, brain_dir: Path | None = None) -> list[dict[str, Any]]:
    path = _transcript_path(conv_id, brain_dir)
    if not path.is_file():
        raise FileNotFoundError(f"Transcript not found: {path}")
    steps: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("source") == "MODEL" and "input_tokens" in d:
            steps.append(d)
    return steps


def current_context_tokens(conv_id: str | None = None, brain_dir: Path | None = None) -> tuple[str | None, int]:
    """Approximate current context size = last model step input + cache_read tokens."""
    cid = conv_id or latest_conversation_id(brain_dir)
    if not cid:
        return None, 0
    try:
        steps = read_model_steps(cid, brain_dir)
    except FileNotFoundError:
        return cid, 0
    if not steps:
        return cid, 0
    last = steps[-1]
    return cid, int(last.get("input_tokens", 0)) + int(last.get("cache_read_tokens", 0))


def audit_conversation(
    conv_id: str,
    brain_dir: Path | None = None,
    runs_dir: Path | None = None,
    invalidation_threshold: int = 100_000,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Aggregate per-model token use, flag large cache invalidations, and list external worker usage."""
    steps = read_model_steps(conv_id, brain_dir)
    per_model: dict[str, dict[str, int]] = defaultdict(
        lambda: {"steps": 0, "input": 0, "cache_read": 0, "output": 0}
    )
    transitions: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"count": 0, "uncached_input": 0}
    )
    invalidations: list[dict[str, Any]] = []
    prev_model: str | None = None
    total_uncached_input = 0
    for d in steps:
        m = str(d.get("model", "unknown"))
        inp = int(d.get("input_tokens", 0))
        cr = int(d.get("cache_read_tokens", 0))
        out = int(d.get("output_tokens", 0))
        total_uncached_input += inp
        switched = prev_model is not None and m != prev_model
        if switched:
            assert prev_model is not None
            tr = transitions[(prev_model, m)]
            tr["count"] += 1
            tr["uncached_input"] += inp
        agg = per_model[m]
        agg["steps"] += 1
        agg["input"] += inp
        agg["cache_read"] += cr
        agg["output"] += out
        if inp >= invalidation_threshold:
            invalidations.append(
                {
                    "step_index": d.get("step_index"),
                    "created_at": d.get("created_at"),
                    "model": m,
                    "uncached_input": inp,
                    "cache_read": cr,
                    "prev_model": prev_model,
                    "model_switched": switched,
                }
            )
        prev_model = m
    models_out = []
    for m, a in sorted(per_model.items()):
        total_in = a["input"] + a["cache_read"]
        models_out.append(
            {
                "model": m,
                **a,
                "cache_hit_rate": round(a["cache_read"] / total_in, 3) if total_in else 0.0,
            }
        )

    total_switches = sum(v["count"] for v in transitions.values())
    switch_uncached_input = sum(v["uncached_input"] for v in transitions.values())
    switch_uncached_ratio = (
        round(switch_uncached_input / total_uncached_input, 3) if total_uncached_input else 0.0
    )

    ping_pong_switches = 0
    ping_pong_uncached_input = 0
    for (src, dst), v in transitions.items():
        if (dst, src) in transitions:
            ping_pong_switches += v["count"]
            ping_pong_uncached_input += v["uncached_input"]
    ping_pong_uncached_ratio = (
        round(ping_pong_uncached_input / total_uncached_input, 3) if total_uncached_input else 0.0
    )

    transitions_out = [
        {
            "from": src,
            "to": dst,
            "count": v["count"],
            "uncached_input": v["uncached_input"],
            "ratio": round(v["uncached_input"] / total_uncached_input, 3) if total_uncached_input else 0.0,
        }
        for (src, dst), v in sorted(
            transitions.items(),
            key=lambda kv: (kv[1]["uncached_input"], kv[1]["count"]),
            reverse=True,
        )
    ]
    model_switches = {
        "total_switches": total_switches,
        "total_uncached_input": total_uncached_input,
        "switch_uncached_input": switch_uncached_input,
        "switch_uncached_ratio": switch_uncached_ratio,
        "ping_pong_switches": ping_pong_switches,
        "ping_pong_uncached_input": ping_pong_uncached_input,
        "ping_pong_uncached_ratio": ping_pong_uncached_ratio,
        "transitions": transitions_out,
    }

    workers: list[dict[str, Any]] = []
    if runs_dir is not None:
        summary_paths = sorted(runs_dir.glob("*/tasks/*/summary.json")) if runs_dir.is_dir() else []
    else:
        store = RunStore(home_override=home_override, origin=origin)
        summary_paths = sorted(
            summary
            for rdir in store.iter_run_dirs()
            for summary in rdir.glob("tasks/*/summary.json")
        )
    for summary in summary_paths:
        try:
            data = json.loads(summary.read_text(encoding="utf-8"))
        except Exception:
            continue
        usage = data.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        has_tokens = _has_token_usage(usage)
        entry: dict[str, Any] = {
            "run_id": summary.parents[2].name,
            "task_id": data.get("task_id"),
            "worker": data.get("worker"),
            "model": data.get("model"),
            "status": data.get("status"),
            "usage": usage,
        }
        if not has_tokens:
            dur_ms = usage.get("duration_ms")
            if dur_ms is None:
                dur_ms = int(round(float(data.get("duration_seconds") or 0) * 1000))
            else:
                dur_ms = int(dur_ms)
            entry["duration_ms"] = dur_ms
            entry["num_turns"] = usage.get("num_turns")
            entry["usage_unavailable"] = True
            entry["usage_unavailable_reason"] = "acp"
        workers.append(entry)
    return {
        "conversation_id": conv_id,
        "total_steps": len(steps),
        "models": models_out,
        "model_switches": model_switches,
        "cache_invalidations": invalidations,
        "external_workers": workers[-20:],
    }


def format_audit(report: dict[str, Any]) -> str:
    lines = [
        _t("audit.title", conv_id=report["conversation_id"], steps=report["total_steps"]),
        "",
    ]
    lines.append(_t("audit.table_header"))
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
    for m in report["models"]:
        lines.append(
            f"| `{m['model']}` | {m['steps']} | {m['input']:,} | {m['cache_read']:,} | "
            f"{m['output']:,} | {m['cache_hit_rate']:.1%} |"
        )
    ms = report.get("model_switches")
    if ms is not None:
        lines.append("")
        total_sw = ms.get("total_switches", 0)
        if total_sw == 0:
            lines.append(_t("audit.switches.none"))
        else:
            lines.append(
                _t(
                    "audit.switches.summary",
                    count=total_sw,
                    switch_input=f"{ms['switch_uncached_input']:,}",
                    total_input=f"{ms['total_uncached_input']:,}",
                    ratio=f"{ms['switch_uncached_ratio']:.1%}",
                )
            )
            if ms.get("ping_pong_switches", 0) > 0:
                lines.append(
                    _t(
                        "audit.switches.ping_pong",
                        count=ms["ping_pong_switches"],
                        input=f"{ms['ping_pong_uncached_input']:,}",
                        ratio=f"{ms['ping_pong_uncached_ratio']:.1%}",
                    )
                )
            for tr in ms.get("transitions", []):
                lines.append(
                    _t(
                        "audit.switches.transition",
                        src=tr["from"],
                        dst=tr["to"],
                        count=tr["count"],
                        input=f"{tr['uncached_input']:,}",
                        ratio=f"{tr['ratio']:.1%}",
                    )
                )
    inv = report["cache_invalidations"]
    lines.append("")
    if inv:
        lines.append(_t("audit.invalidations.heading", count=len(inv)))
        for i in inv:
            sw_note = (
                _t("audit.invalidations.switched_note", prev_model=i["prev_model"])
                if i.get("model_switched")
                else ""
            )
            lines.append(
                _t(
                    "audit.invalidations.item",
                    step_index=i["step_index"],
                    created_at=i["created_at"],
                    model=i["model"],
                    uncached_input=f"{i['uncached_input']:,}",
                    cache_read=f"{i['cache_read']:,}",
                    switch_note=sw_note,
                )
            )
    else:
        lines.append(_t("audit.invalidations.none"))
    ws = report["external_workers"]
    if ws:
        lines.append("")
        lines.append(_t("audit.workers.heading"))
        for w in ws:
            u = w.get("usage") or {}
            if w.get("usage_unavailable") or (u.get("acp_unavailable") and not _has_token_usage(u)):
                reason = w.get("usage_unavailable_reason") or "acp"
                dur_ms = w.get("duration_ms")
                if dur_ms is None:
                    dur_ms = u.get("duration_ms", 0)
                turns = w.get("num_turns")
                if turns is None:
                    turns = u.get("num_turns")
                turns_str = "-" if turns is None else str(turns)
                lines.append(
                    f"- `{w['run_id']}/{w['task_id']}` {w['worker']}:{w['model']} {w['status']} | "
                    f"usage: unavailable ({reason}) | duration={int(dur_ms or 0)}ms turns={turns_str}"
                )
            else:
                lines.append(
                    f"- `{w['run_id']}/{w['task_id']}` {w['worker']}:{w['model']} {w['status']} | "
                    f"in={u.get('input_tokens', 0):,} cache={u.get('cache_read_input_tokens', 0):,} "
                    f"out={u.get('output_tokens', 0):,} cost=${u.get('total_cost_usd', 0)}"
                )
    return "\n".join(lines)


_FILE_URI_RE = re.compile(r"file://+[^\s'\"`,;()\[\]{}]+", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"(?:^|(?<=[\s'\"`(=:,\[{]))[A-Za-z]:[\\/][^\s'\"`,;()\[\]{}]+")
_UNIX_PATH_RE = re.compile(
    r"(?:^|(?<=[\s'\"`(=:,\[{]))/(?:Users|home|var|tmp|opt|private|etc|usr|root|mnt|srv|Volumes|Library|Applications|System|nix|proc|run|bin|sbin|lib|data|workspaces?)"
    r"(?:/[^\s'\"`,;()\[\]{}:]*|(?=$|[\s'\"`,;()\[\]{}:]))",
    re.IGNORECASE,
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_HEX_ID_RE = re.compile(r"\b(?:0x[0-9a-fA-F]{4,}|(?=[0-9a-fA-F]{8,}\b)(?=[0-9a-fA-F]*[0-9])[0-9a-fA-F]{8,})\b")
_DURATION_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:ms|secs?|seconds?|mins?|hours?|s|m|h)\b",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")

_LEVER_RANK: dict[str, int] = {
    "architecture_or_config": 0,
    "whitelist_or_scope": 1,
    "verification_or_lint": 2,
    "routing_or_quota": 3,
    "rule_last_resort": 4,
    "cascade_effect": 5,
}

_UPSTREAM_SKIPPED_TEXT = "skipped because an upstream dependency failed"


def _sanitize_error_signature(text: str) -> str:
    """Normalize an error string to a short, path-free signature for clustering."""
    if not text:
        return ""
    first_line = ""
    for raw in str(text).splitlines():
        stripped = raw.strip()
        if stripped:
            first_line = stripped
            break
    if not first_line:
        return ""
    cleaned = _FILE_URI_RE.sub("<path>", first_line)
    cleaned = _WIN_PATH_RE.sub("<path>", cleaned)
    cleaned = _UNIX_PATH_RE.sub("<path>", cleaned)
    cleaned = _UUID_RE.sub("<id>", cleaned)
    cleaned = _HEX_ID_RE.sub("<id>", cleaned)
    cleaned = _DURATION_RE.sub("<num>", cleaned)
    cleaned = _NUMBER_RE.sub("<num>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rstrip()
    return cleaned


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _run_created_at(manifest: dict[str, Any], run_dir: Path) -> datetime:
    parsed = _parse_iso_datetime(manifest.get("created_at"))
    if parsed is not None:
        return parsed
    try:
        mtime = run_dir.stat().st_mtime
    except OSError:
        mtime = 0.0
    return datetime.fromtimestamp(mtime, tz=timezone.utc)


def _normalize_run_mode(manifest: dict[str, Any]) -> str:
    raw = str(manifest.get("mode") or "").strip().lower()
    if not raw or raw == "dispatch":
        return "run"
    return raw


def _workspace_tokens(raw_value: Any) -> set[str]:
    if not isinstance(raw_value, str):
        return set()
    cleaned = raw_value.strip()
    if not cleaned:
        return set()
    tokens = {cleaned.lower()}
    normalized = cleaned.replace("\\", "/").rstrip("/")
    if normalized:
        tokens.add(normalized.lower())
        leaf = normalized.rsplit("/", 1)[-1].lower()
        if leaf:
            tokens.add(leaf)
            if leaf.endswith(".code-workspace") and len(leaf) > len(".code-workspace"):
                tokens.add(leaf[: -len(".code-workspace")])
    return tokens


def _collect_run_dirs(
    *,
    runs_dir: Path | None,
    home_override: Path | str | None,
    origin: str | None,
    all_origins: bool,
) -> tuple[str, list[Path]]:
    if runs_dir is not None:
        root = Path(runs_dir)
        scope_origin = "all" if all_origins else (origin or resolve_origin(None))
        if not root.is_dir():
            return scope_origin, []
        dirs = sorted(
            d for d in root.iterdir() if d.is_dir() and (d / "manifest.json").is_file()
        )
        return scope_origin, dirs

    if not all_origins:
        store = RunStore(home_override=home_override, origin=origin)
        return store.origin, store.iter_run_dirs()

    runs_base = get_home_dir(home_override) / "runs"
    if not runs_base.is_dir():
        return "all", []
    dirs: list[Path] = []
    for origin_dir in sorted(runs_base.iterdir()):
        if not origin_dir.is_dir() or (origin_dir / "manifest.json").is_file():
            continue
        for run_dir in sorted(origin_dir.iterdir()):
            if run_dir.is_dir() and (run_dir / "manifest.json").is_file():
                dirs.append(run_dir)
    return "all", dirs


def _merge_task_results(manifest: dict[str, Any], run_dir: Path) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    raw_results = manifest.get("results")
    if isinstance(raw_results, dict):
        for tid, item in raw_results.items():
            if isinstance(item, dict):
                entry = dict(item)
                entry.setdefault("task_id", str(tid))
                merged[str(tid)] = entry

    tasks_dir = run_dir / "tasks"
    if tasks_dir.is_dir():
        for tdir in sorted(tasks_dir.iterdir()):
            if not tdir.is_dir():
                continue
            summary_path = tdir / "summary.json"
            if not summary_path.is_file():
                continue
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(summary, dict):
                continue
            tid = str(summary.get("task_id") or tdir.name)
            if tid not in merged:
                entry = dict(summary)
                entry.setdefault("task_id", tid)
                merged[tid] = entry
            else:
                existing = merged[tid]
                for key, val in summary.items():
                    cur = existing.get(key)
                    if cur is None or cur == "" or cur == [] or cur == {}:
                        if val is not None and val != "" and val != [] and val != {}:
                            existing[key] = val

    routes = manifest.get("routes")
    if isinstance(routes, list):
        route_by_tid = {
            str(r.get("task_id")): r
            for r in routes
            if isinstance(r, dict) and r.get("task_id")
        }
        for tid, entry in merged.items():
            route = route_by_tid.get(tid)
            if route:
                if not entry.get("worker") and route.get("worker"):
                    entry["worker"] = route.get("worker")
                if not entry.get("model") and route.get("model"):
                    entry["model"] = route.get("model")
    return merged


def _build_task_workspace_tokens(manifest: dict[str, Any]) -> dict[str, set[str]]:
    ws_map: dict[str, set[str]] = defaultdict(set)
    plan = manifest.get("plan")
    if isinstance(plan, dict):
        tasks = plan.get("tasks")
        if isinstance(tasks, list):
            for task in tasks:
                if isinstance(task, dict) and task.get("id"):
                    tid = str(task["id"])
                    ws_map[tid].update(_workspace_tokens(task.get("workspace")))
    routes = manifest.get("routes")
    if isinstance(routes, list):
        for route in routes:
            if isinstance(route, dict) and route.get("task_id"):
                tid = str(route["task_id"])
                ws_map[tid].update(_workspace_tokens(route.get("workspace_alias")))
                ws_map[tid].update(_workspace_tokens(route.get("workspace_path")))
    return ws_map


def _flatten_file_map(raw: Any) -> list[str]:
    paths: list[str] = []
    if isinstance(raw, dict):
        for files in raw.values():
            if isinstance(files, list):
                for item in files:
                    if isinstance(item, str) and item.strip():
                        paths.append(item.strip())
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                paths.append(item.strip())
    return paths


def _normalize_rel_oob_path(raw_path: str) -> str:
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return ""
    if _WIN_PATH_RE.match(raw_path.strip()) or cleaned.startswith("/"):
        return _sanitize_error_signature(cleaned)
    return cleaned.lstrip("./") or cleaned


def _has_report_mismatch(task: dict[str, Any]) -> bool:
    rdc = task.get("report_diff_check")
    if not isinstance(rdc, dict):
        return False
    if rdc.get("mismatch"):
        return True
    claimed = rdc.get("claimed_not_changed")
    changed = rdc.get("changed_not_claimed")
    return bool((isinstance(claimed, list) and claimed) or (isinstance(changed, list) and changed))


def _task_ask_count(task: dict[str, Any]) -> int:
    raw_count = task.get("ask_count")
    try:
        count = max(0, int(raw_count)) if raw_count is not None else 0
    except (TypeError, ValueError):
        count = 0
    history = task.get("ask_history")
    if isinstance(history, list):
        count = max(count, len(history))
    if count == 0 and task.get("pending_question"):
        count = 1
    return count


def _classify_task_mistakes(
    task: dict[str, Any],
) -> list[tuple[str, str, str, str, bool]]:
    """Return list of (class_id, lever, recommendation_key, sample_detail, is_cascade)."""
    hits: list[tuple[str, str, str, str, bool]] = []
    status = str(task.get("status") or "").strip().lower()
    error_text = str(task.get("error") or "").strip()

    if status == "verify_failed":
        kind = str(task.get("verify_error_kind") or "").strip() or "unknown"
        rec_key = (
            "audit.runs.rec.verify_env"
            if kind in ("command_not_found", "permission_denied")
            else "audit.runs.rec.verify_failed"
        )
        detail = _sanitize_error_signature(
            str(task.get("verify_output") or "") or error_text or f"verify_failed:{kind}"
        )
        hits.append((f"verify_failed:{kind}", "verification_or_lint", rec_key, detail, False))

    oob_paths = [_normalize_rel_oob_path(p) for p in _flatten_file_map(task.get("out_of_bounds_files"))]
    oob_paths = [p for p in oob_paths if p]
    if oob_paths:
        sample = ", ".join(oob_paths[:3])
        hits.append(
            (
                "out_of_bounds",
                "whitelist_or_scope",
                "audit.runs.rec.out_of_bounds",
                sample,
                False,
            )
        )

    read_viols = _flatten_file_map(task.get("read_repo_violations"))
    if bool(task.get("read_only_violation")) or read_viols:
        sample = (
            ", ".join(_normalize_rel_oob_path(p) for p in read_viols[:3])
            if read_viols
            else "read_only_violation"
        )
        hits.append(
            (
                "read_only_violation",
                "architecture_or_config",
                "audit.runs.rec.read_only_violation",
                sample,
                False,
            )
        )

    if bool(task.get("rate_limited")):
        worker = str(task.get("worker") or "unknown")
        model = str(task.get("model") or "unknown")
        fb = str(task.get("fallback_from") or "").strip()
        sample = f"{fb} -> {worker}:{model}" if fb else f"{worker}:{model}"
        hits.append(
            (
                "rate_limited",
                "routing_or_quota",
                "audit.runs.rec.rate_limited",
                sample,
                False,
            )
        )

    if _has_report_mismatch(task):
        rdc = task.get("report_diff_check") or {}
        parts: list[str] = []
        for k in ("changed_not_claimed", "claimed_not_changed"):
            vals = rdc.get(k)
            if isinstance(vals, list) and vals:
                parts.append(f"{k}={','.join(str(x) for x in vals[:2])}")
        sample = "; ".join(parts) if parts else "report_diff_mismatch"
        hits.append(
            (
                "report_diff_mismatch",
                "verification_or_lint",
                "audit.runs.rec.report_diff_mismatch",
                _sanitize_error_signature(sample),
                False,
            )
        )

    if status == "skipped":
        hits.append(
            (
                "upstream_skipped",
                "cascade_effect",
                "audit.runs.rec.upstream_skipped",
                _sanitize_error_signature(error_text) or "upstream dependency failed",
                True,
            )
        )
    else:
        is_pure_upstream_msg = _UPSTREAM_SKIPPED_TEXT in error_text.lower()
        if (status == "failed" or (error_text and status != "verify_failed")) and not is_pure_upstream_msg:
            err_lower = error_text.lower()
            sanitized = _sanitize_error_signature(error_text)
            if "runner process not running" in err_lower or "stopped:" in err_lower:
                hits.append(
                    (
                        "runner_stopped",
                        "architecture_or_config",
                        "audit.runs.rec.runner_stopped",
                        sanitized or "runner_stopped",
                        False,
                    )
                )
            elif "timed out" in err_lower or "timeout" in err_lower:
                hits.append(
                    (
                        "timeout",
                        "architecture_or_config",
                        "audit.runs.rec.timeout",
                        sanitized or "timeout",
                        False,
                    )
                )
            elif "protected sensitive path" in err_lower or "unsafepatherror" in err_lower:
                hits.append(
                    (
                        "protected_path_blocked",
                        "architecture_or_config",
                        "audit.runs.rec.protected_path_blocked",
                        sanitized or "protected_path_blocked",
                        False,
                    )
                )
            else:
                sig = sanitized or "unknown"
                hits.append(
                    (
                        f"other_error:{sig}",
                        "rule_last_resort",
                        "audit.runs.rec.other_error",
                        sig,
                        False,
                    )
                )

    return hits


def audit_runs(
    *,
    runs_dir: Path | None = None,
    home_override: Path | str | None = None,
    origin: str | None = None,
    all_origins: bool = False,
    days: int | None = None,
    limit: int | None = None,
    workspace: str | None = None,
    mode: str = "all",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate cross-run execution health, worker stats, mistake classes, and recommendations."""
    mode_norm = (mode or "all").strip().lower()
    if mode_norm not in ("all", "run", "cast"):
        raise ValueError(f"Unsupported mode: {mode!r}")

    if now is not None:
        now_dt = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    else:
        now_dt = datetime.now(timezone.utc)

    cutoff = now_dt - timedelta(days=days) if days is not None else None
    target_ws = workspace.strip().lower() if isinstance(workspace, str) and workspace.strip() else None

    scope_origin, candidate_dirs = _collect_run_dirs(
        runs_dir=runs_dir,
        home_override=home_override,
        origin=origin,
        all_origins=all_origins,
    )

    runs_scanned = 0
    skipped_corrupt_runs = 0
    matched_runs: list[tuple[datetime, str, dict[str, Any], list[dict[str, Any]]]] = []

    for rdir in candidate_dirs:
        runs_scanned += 1
        manifest_path = rdir / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            skipped_corrupt_runs += 1
            continue
        if not isinstance(manifest, dict):
            skipped_corrupt_runs += 1
            continue

        run_mode = _normalize_run_mode(manifest)
        if mode_norm != "all" and run_mode != mode_norm:
            continue

        created_dt = _run_created_at(manifest, rdir)
        if cutoff is not None and created_dt < cutoff:
            continue

        run_id = str(manifest.get("run_id") or rdir.name)
        merged_tasks = _merge_task_results(manifest, rdir)
        ws_tokens_by_tid = _build_task_workspace_tokens(manifest)

        selected_tasks: list[dict[str, Any]] = []
        for tid, task in merged_tasks.items():
            if target_ws is not None:
                tokens = set(ws_tokens_by_tid.get(tid, set()))
                tokens.update(_workspace_tokens(task.get("workspace")))
                if target_ws not in tokens:
                    continue
            selected_tasks.append(task)

        if target_ws is not None and not selected_tasks:
            continue

        matched_runs.append((created_dt, run_id, manifest, selected_tasks))

    matched_runs.sort(key=lambda item: (item[0], item[1]), reverse=True)
    if limit is not None and limit > 0:
        matched_runs = matched_runs[:limit]

    runs_by_mode: dict[str, int] = {"run": 0, "cast": 0}
    runs_by_status: dict[str, int] = defaultdict(int)
    tasks_by_status: dict[str, int] = defaultdict(int)

    total_tasks = 0
    completed_tasks = 0
    failed_tasks = 0
    verify_failed_tasks = 0
    skipped_tasks = 0
    first_pass_tasks = 0
    retry_tasks = 0
    oob_tasks = 0
    read_violation_tasks = 0
    rate_limited_tasks = 0
    fallback_tasks = 0
    ask_tasks = 0
    total_asks = 0
    rolled_back_tasks = 0
    report_mismatch_tasks = 0
    duration_sum = 0.0
    duration_count = 0

    worker_agg: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "tasks": 0,
            "actionable": 0,
            "completed": 0,
            "failed": 0,
            "verify_failed": 0,
            "retries": 0,
            "rate_limited": 0,
            "oob": 0,
            "duration_sum": 0.0,
            "duration_count": 0,
            "total_cost_usd": 0.0,
        }
    )
    oob_path_counter: Counter[str] = Counter()
    mistake_agg: dict[str, dict[str, Any]] = {}

    for _, run_id, manifest, tasks in matched_runs:
        rmode = _normalize_run_mode(manifest)
        runs_by_mode[rmode] = runs_by_mode.get(rmode, 0) + 1
        rstatus = str(manifest.get("status") or "unknown").strip().lower()
        runs_by_status[rstatus] += 1

        for task in tasks:
            total_tasks += 1
            tstatus = str(task.get("status") or "unknown").strip().lower()
            tasks_by_status[tstatus] += 1

            worker = str(task.get("worker") or "unknown")
            model = str(task.get("model") or "unknown")
            wstats = worker_agg[(worker, model)]
            wstats["tasks"] += 1

            attempts = task.get("attempts")
            attempt_count = len(attempts) if isinstance(attempts, list) else 0
            is_retry = attempt_count > 1

            if tstatus == "skipped":
                skipped_tasks += 1
            else:
                wstats["actionable"] += 1
                try:
                    dur = float(task.get("duration_seconds") or 0.0)
                except (TypeError, ValueError):
                    dur = 0.0
                duration_sum += dur
                duration_count += 1
                wstats["duration_sum"] += dur
                wstats["duration_count"] += 1

            if tstatus == "completed":
                completed_tasks += 1
                wstats["completed"] += 1
                if attempt_count <= 1:
                    first_pass_tasks += 1
            elif tstatus == "failed":
                failed_tasks += 1
                wstats["failed"] += 1
            elif tstatus == "verify_failed":
                verify_failed_tasks += 1
                wstats["verify_failed"] += 1

            if is_retry:
                retry_tasks += 1
                wstats["retries"] += 1

            oob_files = [
                _normalize_rel_oob_path(p)
                for p in _flatten_file_map(task.get("out_of_bounds_files"))
            ]
            oob_files = [p for p in oob_files if p]
            if oob_files:
                oob_tasks += 1
                wstats["oob"] += 1
                for p in oob_files:
                    oob_path_counter[p] += 1

            if bool(task.get("read_only_violation")) or bool(
                _flatten_file_map(task.get("read_repo_violations"))
            ):
                read_violation_tasks += 1

            if bool(task.get("rate_limited")):
                rate_limited_tasks += 1
                wstats["rate_limited"] += 1

            if task.get("fallback_from"):
                fallback_tasks += 1

            asks = _task_ask_count(task)
            if asks > 0:
                ask_tasks += 1
                total_asks += asks

            if bool(task.get("rolled_back")):
                rolled_back_tasks += 1

            if _has_report_mismatch(task):
                report_mismatch_tasks += 1

            usage = task.get("usage")
            if isinstance(usage, dict):
                try:
                    wstats["total_cost_usd"] += float(usage.get("total_cost_usd") or 0.0)
                except (TypeError, ValueError):
                    pass

            for class_id, lever, rec_key, detail, is_cascade in _classify_task_mistakes(task):
                entry = mistake_agg.get(class_id)
                if entry is None:
                    entry = {
                        "class_id": class_id,
                        "count": 0,
                        "is_cascade": is_cascade,
                        "lever": lever,
                        "affected_runs": [],
                        "sample_detail": detail,
                        "recommendation_key": rec_key,
                    }
                    mistake_agg[class_id] = entry
                entry["count"] += 1
                if run_id not in entry["affected_runs"] and len(entry["affected_runs"]) < 5:
                    entry["affected_runs"].append(run_id)
                if not entry["sample_detail"] and detail:
                    entry["sample_detail"] = detail

    actionable_tasks = total_tasks - skipped_tasks
    denom = actionable_tasks if actionable_tasks > 0 else 0

    workers_out: list[dict[str, Any]] = []
    for (worker, model), ws in sorted(
        worker_agg.items(),
        key=lambda kv: (-kv[1]["tasks"], kv[0][0], kv[0][1]),
    ):
        w_denom = ws["actionable"]
        workers_out.append(
            {
                "worker": worker,
                "model": model,
                "tasks": ws["tasks"],
                "completed": ws["completed"],
                "failed": ws["failed"],
                "verify_failed": ws["verify_failed"],
                "retries": ws["retries"],
                "rate_limited": ws["rate_limited"],
                "oob": ws["oob"],
                "success_rate": round(ws["completed"] / w_denom, 4) if w_denom > 0 else 0.0,
                "avg_duration_seconds": (
                    round(ws["duration_sum"] / ws["duration_count"], 2)
                    if ws["duration_count"] > 0
                    else 0.0
                ),
                "total_cost_usd": round(ws["total_cost_usd"], 4),
            }
        )

    top_oob_paths = [
        {"path": path, "count": count}
        for path, count in sorted(oob_path_counter.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    ]

    mistake_classes: list[dict[str, Any]] = []
    for item in mistake_agg.values():
        mistake_classes.append(
            {
                "class_id": item["class_id"],
                "count": item["count"],
                "repeated": item["count"] >= 2,
                "is_cascade": item["is_cascade"],
                "lever": item["lever"],
                "affected_runs": item["affected_runs"],
                "sample_detail": item["sample_detail"],
                "recommendation_key": item["recommendation_key"],
                "recommendation": _t(item["recommendation_key"]),
            }
        )
    mistake_classes.sort(
        key=lambda m: (
            1 if m["is_cascade"] else 0,
            0 if m["repeated"] else 1,
            -m["count"],
            m["class_id"],
        )
    )

    recommendations: list[dict[str, Any]] = []
    seen_rec_keys: set[str] = set()
    repeated_root_causes = [
        m for m in mistake_classes if m["repeated"] and not m["is_cascade"]
    ]
    repeated_root_causes.sort(
        key=lambda m: (_LEVER_RANK.get(m["lever"], 99), -m["count"], m["class_id"])
    )
    for m in repeated_root_causes:
        rkey = m["recommendation_key"]
        if rkey in seen_rec_keys:
            continue
        seen_rec_keys.add(rkey)
        recommendations.append(
            {
                "lever": m["lever"],
                "class_id": m["class_id"],
                "count": m["count"],
                "recommendation_key": rkey,
                "recommendation": m["recommendation"],
            }
        )
        if len(recommendations) >= 5:
            break

    return {
        "scope": {
            "origin": scope_origin,
            "days": days,
            "limit": limit,
            "workspace": workspace,
            "mode": mode_norm,
            "runs_scanned": runs_scanned,
            "runs_matched": len(matched_runs),
            "skipped_corrupt_runs": skipped_corrupt_runs,
        },
        "overview": {
            "total_runs": len(matched_runs),
            "runs_by_mode": runs_by_mode,
            "runs_by_status": dict(sorted(runs_by_status.items())),
            "total_tasks": total_tasks,
            "actionable_tasks": actionable_tasks,
            "tasks_by_status": dict(sorted(tasks_by_status.items())),
            "completed_tasks": completed_tasks,
            "failed_tasks": failed_tasks,
            "verify_failed_tasks": verify_failed_tasks,
            "skipped_tasks": skipped_tasks,
            "task_success_rate": round(completed_tasks / denom, 4) if denom > 0 else 0.0,
            "first_pass_rate": round(first_pass_tasks / denom, 4) if denom > 0 else 0.0,
            "retry_tasks": retry_tasks,
            "retry_rate": round(retry_tasks / denom, 4) if denom > 0 else 0.0,
            "oob_tasks": oob_tasks,
            "oob_rate": round(oob_tasks / denom, 4) if denom > 0 else 0.0,
            "read_violation_tasks": read_violation_tasks,
            "rate_limited_tasks": rate_limited_tasks,
            "fallback_tasks": fallback_tasks,
            "ask_tasks": ask_tasks,
            "total_asks": total_asks,
            "rolled_back_tasks": rolled_back_tasks,
            "report_mismatch_tasks": report_mismatch_tasks,
            "avg_duration_seconds": (
                round(duration_sum / duration_count, 2) if duration_count > 0 else 0.0
            ),
        },
        "workers": workers_out,
        "top_oob_paths": top_oob_paths,
        "mistake_classes": mistake_classes,
        "recommendations": recommendations,
    }


def format_runs_audit(report: dict[str, Any]) -> str:
    """Format cross-run diagnostic report as compact localized Markdown."""
    scope = report.get("scope") or {}
    ov = report.get("overview") or {}
    workers = report.get("workers") or []
    mistakes = report.get("mistake_classes") or []
    top_oob = report.get("top_oob_paths") or []
    recs = report.get("recommendations") or []

    filters: list[str] = [f"mode={scope.get('mode', 'all')}"]
    if scope.get("days") is not None:
        filters.append(f"days={scope['days']}")
    if scope.get("limit") is not None:
        filters.append(f"limit={scope['limit']}")
    if scope.get("workspace"):
        filters.append(f"workspace={scope['workspace']}")

    lines: list[str] = [
        _t(
            "audit.runs.title",
            origin=scope.get("origin", "all"),
            runs=ov.get("total_runs", 0),
            tasks=ov.get("total_tasks", 0),
        ),
        _t(
            "audit.runs.scope_line",
            filters=", ".join(filters),
            scanned=scope.get("runs_scanned", 0),
            matched=scope.get("runs_matched", 0),
        ),
    ]

    corrupt = int(scope.get("skipped_corrupt_runs") or 0)
    if corrupt > 0:
        lines.append(_t("audit.runs.corrupt_skipped", count=corrupt))

    if int(ov.get("total_runs") or 0) == 0:
        lines.append("")
        lines.append(_t("audit.runs.empty"))
        return "\n".join(lines)

    runs_by_mode = ov.get("runs_by_mode") or {}
    lines.extend(
        [
            "",
            _t("audit.runs.overview.heading"),
            _t("audit.runs.overview.table_header"),
            "| :--- | :--- |",
            _t(
                "audit.runs.overview.row_runs",
                total=ov.get("total_runs", 0),
                run_count=runs_by_mode.get("run", 0),
                cast_count=runs_by_mode.get("cast", 0),
            ),
            _t(
                "audit.runs.overview.row_tasks",
                total=ov.get("total_tasks", 0),
                completed=ov.get("completed_tasks", 0),
                failed=ov.get("failed_tasks", 0),
                verify_failed=ov.get("verify_failed_tasks", 0),
                skipped=ov.get("skipped_tasks", 0),
            ),
            _t(
                "audit.runs.overview.row_rates",
                success_rate=f"{float(ov.get('task_success_rate') or 0.0):.1%}",
                first_pass_rate=f"{float(ov.get('first_pass_rate') or 0.0):.1%}",
                retry_rate=f"{float(ov.get('retry_rate') or 0.0):.1%}",
                retry_tasks=ov.get("retry_tasks", 0),
            ),
            _t(
                "audit.runs.overview.row_guardrails",
                oob_tasks=ov.get("oob_tasks", 0),
                oob_rate=f"{float(ov.get('oob_rate') or 0.0):.1%}",
                read_violations=ov.get("read_violation_tasks", 0),
                report_mismatches=ov.get("report_mismatch_tasks", 0),
            ),
            _t(
                "audit.runs.overview.row_runtime",
                rate_limited=ov.get("rate_limited_tasks", 0),
                fallback=ov.get("fallback_tasks", 0),
                ask_tasks=ov.get("ask_tasks", 0),
                total_asks=ov.get("total_asks", 0),
                rolled_back=ov.get("rolled_back_tasks", 0),
                avg_duration=f"{float(ov.get('avg_duration_seconds') or 0.0):.1f}",
            ),
        ]
    )

    if workers:
        lines.extend(
            [
                "",
                _t("audit.runs.workers.heading"),
                _t("audit.runs.workers.table_header"),
                "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for w in workers:
            lines.append(
                f"| `{w['worker']}` | `{w['model']}` | {w['tasks']} | "
                f"{float(w.get('success_rate') or 0.0):.1%} | {w['retries']} | "
                f"{w['verify_failed']} | {w['oob']} | {w['rate_limited']} | "
                f"{float(w.get('avg_duration_seconds') or 0.0):.1f}s |"
            )

    lines.append("")
    lines.append(_t("audit.runs.mistakes.heading"))
    if not mistakes:
        lines.append(_t("audit.runs.mistakes.none"))
    else:
        for m in mistakes:
            if m.get("is_cascade"):
                badge = _t("audit.runs.badge.cascade")
            elif m.get("repeated"):
                badge = _t("audit.runs.badge.repeat")
            else:
                badge = _t("audit.runs.badge.once")
            lever_label = _t(f"audit.runs.lever.{m.get('lever', 'rule_last_resort')}")
            runs_str = ", ".join(f"`{r}`" for r in (m.get("affected_runs") or []))
            detail = m.get("sample_detail") or "-"
            lines.append(
                _t(
                    "audit.runs.mistakes.item",
                    badge=badge,
                    class_id=m["class_id"],
                    count=m["count"],
                    lever=lever_label,
                    runs=runs_str,
                    detail=detail,
                )
            )

    if top_oob:
        lines.append("")
        lines.append(_t("audit.runs.oob_paths.heading"))
        for item in top_oob:
            lines.append(
                _t("audit.runs.oob_paths.item", path=item["path"], count=item["count"])
            )

    lines.append("")
    lines.append(_t("audit.runs.recommendations.heading"))
    if not recs:
        lines.append(_t("audit.runs.recommendations.healthy"))
    else:
        for idx, rec in enumerate(recs, start=1):
            lever_label = _t(f"audit.runs.lever.{rec.get('lever', 'rule_last_resort')}")
            rec_text = _t(rec["recommendation_key"]) if rec.get("recommendation_key") else rec.get("recommendation", "")
            lines.append(
                _t(
                    "audit.runs.recommendations.item",
                    index=idx,
                    lever=lever_label,
                    class_id=rec["class_id"],
                    count=rec["count"],
                    recommendation=rec_text,
                )
            )

    return "\n".join(lines)
