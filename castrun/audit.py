"""Quota audit helpers: Antigravity conversation token usage + external worker usage."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .i18n import t as _t
from .security import ensure_within_dir, validate_safe_id
from .store import RunStore

BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
TOKEN_USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "total_tokens")


def _has_token_usage(usage: Any) -> bool:
    """Return True when usage contains at least one numeric token count."""
    if not isinstance(usage, dict):
        return False
    return any(
        isinstance(usage.get(k), (int, float)) and not isinstance(usage.get(k), bool)
        for k in TOKEN_USAGE_KEYS
    )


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
