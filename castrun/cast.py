"""Lightweight read-only multi-agent cognitive collaboration engine (`cast`)."""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from . import security
from .ask_protocol import build_ask_prompt_section, parse_castrun_ask
from .config import clamp_effort_for_model, is_isolated_track, load_config
from .diff_collector import CollectedDiff, collect_uncommitted_diff
from .engine import _collect_external_context_dirs, _watchdog_for
from .fs_guard import DirSnapshot, capture_snapshot, diff_snapshot
from .i18n import get_runtime_lang, t
from .models import PlanSpec, QuotaSnapshot, RouteDecision, TaskQuestion, TaskResult, TaskSpec
from .notify import notify_run_needs_input
from .origin import detect_me, resolve_origin
from .quota import (
    classify_agy_pool,
    get_quota_snapshot,
    record_cooldown,
    resolve_model_for_worker,
)
from .registry import (
    AgentEntry,
    _resolve_cooldown_for_agent,
    _resolve_tracks_for_agent,
    discover_agents,
    load_agents_registry,
)
from .runners import get_runner
from .runners.base import ProcessResult, RunContext, execute_process
from .scenes import SceneSpec, get_scene, load_scenes, localized_scene_field
from .store import RunStore, utc_now_iso
from .workspace import resolve_target, resolve_track

_EFFORT_TO_PROFILE: dict[str, str] = {
    "low": "fast",
    "fast": "fast",
    "medium": "balanced",
    "balanced": "balanced",
    "high": "strong",
    "strong": "strong",
    "max": "strong",
    "xhigh": "strong",
}

def _self_explicit_notice() -> str:
    return t("cast.notice.self_explicit")


def _self_fallback_notice() -> str:
    return t("cast.notice.self_fallback")


class CastError(RuntimeError):
    """Error raised by cast validation, routing, cooldown, or execution failures."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        alternatives: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.alternatives: list[str] = list(alternatives) if alternatives else []


def make_cast_run_id(scene_id: str) -> str:
    """Generate a standard cast run ID: `cast-<scene>-YYYYMMDD-HHMMSS-<4hex>`."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", scene_id.strip()).strip("-").lower() or "cast"
    suffix = secrets.token_hex(2)
    return f"cast-{slug}-{ts}-{suffix}"


def _effort_to_profile(effort: str | None) -> str:
    key = str(effort or "medium").strip().lower()
    return _EFFORT_TO_PROFILE.get(key, "balanced")


def _parse_allowed_workers(config: dict[str, Any]) -> list[str] | None:
    raw = config.get("allowed_workers")
    if not isinstance(raw, (list, tuple)):
        return None
    allowed: list[str] = []
    for item in raw:
        val = str(item or "").strip()
        if val and val not in allowed:
            allowed.append(val)
    return allowed or None


def _is_isolated_only(
    worker_id: str,
    registry: dict[str, AgentEntry],
    config: dict[str, Any],
) -> bool:
    entry = registry.get(worker_id)
    if entry is None:
        return False
    tracks = _resolve_tracks_for_agent(entry, config)
    if not tracks:
        return False
    tracks_cfg = config.get("tracks") or {}
    if not isinstance(tracks_cfg, dict):
        return False
    return all(
        isinstance(tracks_cfg.get(tn), dict) and is_isolated_track(tracks_cfg.get(tn))
        for tn in tracks
    )


def _get_installed_workers(
    installed_workers: Sequence[str] | set[str] | None,
    *,
    home_override: Path | str | None,
    config: dict[str, Any],
    quota: QuotaSnapshot,
) -> list[str]:
    if installed_workers is not None:
        seen: set[str] = set()
        out: list[str] = []
        for item in installed_workers:
            w = str(item or "").strip()
            if w and w not in seen:
                seen.add(w)
                out.append(w)
        return out
    rows = discover_agents(home_override=home_override, config=config, quota=quota)
    return [str(r["id"]) for r in rows if r.get("installed")]


def _collect_non_cooling_alternatives(
    exclude_worker: str,
    priority_candidates: Sequence[str],
    installed_list: Sequence[str],
    quota: QuotaSnapshot,
    now: float,
    *,
    me: str | None = None,
) -> list[str]:
    alts: list[str] = []
    seen: set[str] = {exclude_worker}

    def _try_add(worker: str) -> None:
        if not worker or worker in seen:
            return
        cd_secs, _ = _resolve_cooldown_for_agent(worker, quota, now)
        if cd_secs > 0:
            return
        seen.add(worker)
        alts.append(worker)

    for w in priority_candidates:
        if w != me:
            _try_add(w)
    for w in installed_list:
        if w != me:
            _try_add(w)
    if me and me in installed_list:
        _try_add(me)
    return alts


def _format_cooldown_error(
    worker: str,
    remaining_secs: int,
    reason: str | None,
    alternatives: list[str],
) -> str:
    reason_part = t("cast.error.cooldown_reason", reason=reason) if reason else ""
    parts = [
        t(
            "cast.error.cooldown_blocked",
            worker=worker,
            remaining_secs=remaining_secs,
            reason_part=reason_part,
        )
    ]
    if alternatives:
        alt_list = ", ".join(alternatives)
        parts.append(t("cast.error.alternatives_available", alternatives=alt_list))
    else:
        parts.append(t("cast.error.alternatives_none"))
    parts.append(t("cast.error.cooldown_force_hint"))
    return " ".join(parts)


def resolve_cast_worker(
    scene: SceneSpec,
    track_name: str,
    *,
    me: str | None = None,
    to_worker: str | None = None,
    force: bool = False,
    config: dict[str, Any],
    quota: QuotaSnapshot,
    home_override: Path | str | None = None,
    installed_workers: Sequence[str] | set[str] | None = None,
) -> tuple[str, bool, str | None]:
    """Resolve `(worker, track_override, notice)` for a cast scene.

    Enforces D3 (isolated track boundary with explicit `--to` override) and
    D6 (cooldown blocks immediately without silent fallback unless `force=True`).
    """
    registry = load_agents_registry(home_override=home_override)
    installed_list = _get_installed_workers(
        installed_workers,
        home_override=home_override,
        config=config,
        quota=quota,
    )
    installed_set = set(installed_list)

    tracks = config.get("tracks") or {}
    default_track = str(config.get("default_track", "default"))
    track_cfg = tracks.get(track_name) or tracks.get(default_track) or {}
    track_preferred = [
        str(w).strip() for w in (track_cfg.get("preferred_workers") or []) if str(w).strip()
    ]
    allowed = _parse_allowed_workers(config)
    norm_me = str(me).strip().lower() if me and str(me).strip() else None
    if norm_me == "unknown":
        norm_me = None

    now = time.time()

    # 1. Explicit `--to <worker>`: use directly (with track_override flag if outside track).
    if to_worker is not None and str(to_worker).strip():
        target = str(to_worker).strip()
        if target not in registry:
            known = ", ".join(sorted(registry.keys()))
            raise CastError(
                t("cast.error.unknown_worker", target=target, known=known),
                exit_code=2,
            )
        if target not in installed_set:
            entry = registry[target]
            alts = _collect_non_cooling_alternatives(
                target, track_preferred, installed_list, quota, now, me=norm_me
            )
            login_hint = t("cast.error.worker_login_hint", login=entry.login) if entry.login else ""
            alt_hint = t("cast.error.worker_alt_hint", alternatives=", ".join(alts)) if alts else ""
            raise CastError(
                t(
                    "cast.error.worker_not_installed",
                    target=target,
                    login_hint=login_hint,
                    alt_hint=alt_hint,
                ).strip(),
                exit_code=1,
                alternatives=alts,
            )

        track_override = target not in track_preferred
        notice = _self_explicit_notice() if (norm_me and target == norm_me) else None

        cd_secs, cd_reason = _resolve_cooldown_for_agent(target, quota, now)
        if cd_secs > 0 and not force:
            alts = _collect_non_cooling_alternatives(
                target,
                [w for w in scene.prefer if w in installed_set] + track_preferred,
                installed_list,
                quota,
                now,
                me=norm_me,
            )
            raise CastError(
                _format_cooldown_error(target, cd_secs, cd_reason, alts),
                exit_code=1,
                alternatives=alts,
            )
        return target, track_override, notice

    # 2. Automatic resolution within the track pool.
    is_isolated = is_isolated_track(track_cfg)
    if not is_isolated:
        ordered_pool: list[str] = []
        seen_pool: set[str] = set()
        for w in [*track_preferred, *installed_list]:
            if w in seen_pool or w not in installed_set:
                continue
            if _is_isolated_only(w, registry, config):
                continue
            if allowed is not None and w not in allowed:
                continue
            seen_pool.add(w)
            ordered_pool.append(w)
    else:
        ordered_pool = [
            w
            for w in track_preferred
            if w in installed_set and (allowed is None or w in allowed)
        ]

    pool_set = set(ordered_pool)

    # Prefer intersection with scene.prefer first, then remaining track-eligible members, excluding `me`.
    prefer_hits = [w for w in scene.prefer if w in pool_set and w != norm_me]
    rest_hits = [w for w in ordered_pool if w not in prefer_hits and w != norm_me]
    candidates = prefer_hits + rest_hits

    if candidates:
        chosen = candidates[0]
        cd_secs, cd_reason = _resolve_cooldown_for_agent(chosen, quota, now)
        if cd_secs > 0 and not force:
            alt_base = installed_list if is_isolated else ordered_pool
            alts = _collect_non_cooling_alternatives(
                chosen,
                candidates[1:],
                alt_base,
                quota,
                now,
                me=norm_me,
            )
            raise CastError(
                _format_cooldown_error(chosen, cd_secs, cd_reason, alts),
                exit_code=1,
                alternatives=alts,
            )
        return chosen, False, None

    # Intersection excluding `me` is empty: check if `me` itself is the sole member in track.
    if norm_me and norm_me in pool_set:
        cd_secs, cd_reason = _resolve_cooldown_for_agent(norm_me, quota, now)
        if cd_secs > 0 and not force:
            alts = _collect_non_cooling_alternatives(
                norm_me,
                installed_list,
                installed_list,
                quota,
                now,
                me=None,
            )
            raise CastError(
                _format_cooldown_error(norm_me, cd_secs, cd_reason, alts),
                exit_code=1,
                alternatives=alts,
            )
        return norm_me, False, _self_fallback_notice()

    # Track has zero installed workers.
    alts = _collect_non_cooling_alternatives(
        "", installed_list, installed_list, quota, now, me=norm_me
    )
    need_str = ", ".join(track_preferred) if track_preferred else t("cli.common.none")
    alt_hint = t("cast.error.track_no_worker_alts", alternatives=", ".join(alts)) if alts else ""
    raise CastError(
        t(
            "cast.error.track_no_worker",
            track=track_name,
            allowed=need_str,
            alt_hint=alt_hint,
        ),
        exit_code=1,
        alternatives=alts,
    )


def format_cast_show(
    me: str | None = None,
    *,
    home_override: Path | str | None = None,
    cwd: Path | str | None = None,
) -> str:
    """Format installed agents and available cast scenes with default routing info."""
    effective_me = detect_me(me)
    origin_for_cfg = effective_me if effective_me != "unknown" else None
    config = load_config(home_override=home_override, origin=origin_for_cfg)
    quota = get_quota_snapshot(config, fetch=False, home_override=home_override)
    agents = discover_agents(home_override=home_override, config=config, quota=quota)
    installed = [a for a in agents if a.get("installed")]
    installed_ids = [str(a["id"]) for a in installed]

    track_name = str(config.get("default_track", "default"))
    track_reason = t("cast.show.default_track")
    if cwd is not None and str(cwd).strip():
        try:
            ws_info = resolve_target(str(cwd), config)
            probe = TaskSpec(id="cast-show", prompt="", workspace=str(cwd), read_only=True)
            track_name, track_reason = resolve_track(probe, ws_info, list(ws_info.repos), config)
        except Exception:
            pass

    lines: list[str] = [
        t("cast.show.title", me=effective_me, track=track_name, reason=track_reason),
        "",
        t("cast.show.installed_heading"),
    ]
    if installed:
        for row in installed:
            cd_secs = int(row.get("cooldown_remaining_seconds") or 0)
            if cd_secs > 0:
                cd_reason = row.get("cooldown_reason") or ""
                cd_note = (
                    t("cast.show.cooldown_note_reason", seconds=cd_secs, reason=cd_reason)
                    if cd_reason
                    else t("cast.show.cooldown_note", seconds=cd_secs)
                )
            else:
                cd_note = ""
            tracks_str = ", ".join(row.get("tracks") or []) or "-"
            lines.append(
                f"- `{row['id']}` ({row['name']}, {row['transport']}, tracks={tracks_str}){cd_note}"
            )
    else:
        lines.append(t("cast.show.no_installed"))

    scenes = load_scenes(home_override=home_override)
    now = time.time()
    lines.extend(
        [
            "",
            t("cast.show.scenes_heading"),
            t("cast.show.scenes_table_header"),
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for spec in scenes.values():
        no_str = str(spec.no) if spec.no > 0 else "-"
        scene_name = localized_scene_field(spec, "name")
        usage = localized_scene_field(spec, "gist") or localized_scene_field(spec, "say") or "-"
        prefer_str = ", ".join(spec.prefer) if spec.prefer else "-"
        default_member = "-"
        try:
            chosen, _, note = resolve_cast_worker(
                spec,
                track_name,
                me=effective_me,
                to_worker=None,
                force=True,
                config=config,
                quota=quota,
                home_override=home_override,
                installed_workers=installed_ids,
            )
            cd_secs, _ = _resolve_cooldown_for_agent(chosen, quota, now)
            default_member = f"`{chosen}`"
            if cd_secs > 0:
                default_member += t("cast.show.member_cooling", seconds=cd_secs)
            elif note:
                default_member += t("cast.show.member_fresh_session")
        except CastError:
            default_member = t("cast.show.member_unavailable")

        diff_label = t("cast.show.diff_on") if spec.diff else t("cast.show.diff_off")
        meta_str = t(
            "cast.show.scene_meta",
            effort=spec.effort,
            rounds=spec.max_rounds,
            diff=diff_label,
        )
        if spec.models:
            models_brief = ", ".join(f"{k}:{v}" for k, v in spec.models.items())
            prefer_str = f"{prefer_str} (models: {models_brief})"
        lines.append(
            f"| {no_str} | `{spec.id}` | {scene_name} | {usage} | {default_member} | {prefer_str} | {meta_str} |"
        )

    return "\n".join(lines)


def _load_task_text(task_text_or_file: str | Path | None) -> str:
    if task_text_or_file is None:
        return ""
    raw = str(task_text_or_file)
    if not raw.strip():
        return ""
    if "\n" not in raw and len(raw) <= 4096:
        try:
            candidate = Path(raw).expanduser()
            if candidate.is_symlink() or candidate.exists():
                safe_candidate = security.assert_safe_path(candidate)
                if safe_candidate.is_file():
                    return safe_candidate.read_text(encoding="utf-8").strip()
        except security.UnsafePathError:
            raise
        except OSError:
            pass
    return raw.strip()


def _parse_resume_ref(resume_ref: str) -> tuple[str, str | None]:
    raw = str(resume_ref or "").strip()
    if not raw:
        raise CastError(t("cast.error.resume_empty"), exit_code=2)
    if ":" in raw:
        run_id, task_id = raw.split(":", 1)
        run_id = run_id.strip()
        task_id = task_id.strip() or None
        if not run_id:
            raise CastError(t("cast.error.resume_invalid", ref=repr(resume_ref)), exit_code=2)
        return run_id, task_id
    return raw, None


def _collect_workspace_diff(
    repo_dirs: Sequence[str],
    *,
    base_ref: str | None,
) -> CollectedDiff:
    if len(repo_dirs) == 1:
        try:
            return collect_uncommitted_diff(repo_dirs[0], base_ref=base_ref)
        except (RuntimeError, ValueError, FileNotFoundError) as exc:
            raise CastError(t("cast.error.collect_diff_failed", error=exc), exit_code=1) from exc

    stat_parts: list[str] = []
    content_parts: list[str] = []
    changed_files: list[str] = []
    untracked_files: list[str] = []
    skipped_binary: list[str] = []
    truncated = False
    total_bytes = 0
    git_repo_count = 0

    for raw_dir in repo_dirs:
        repo_path = Path(raw_dir)
        try:
            collected = collect_uncommitted_diff(repo_path, base_ref=base_ref)
            git_repo_count += 1
        except RuntimeError:
            continue
        except (ValueError, FileNotFoundError) as exc:
            raise CastError(t("cast.error.collect_diff_failed", error=exc), exit_code=1) from exc

        prefix = repo_path.name
        if collected.stat:
            stat_parts.append(f"### Repo: {prefix}\n{collected.stat}")
        if collected.content:
            content_parts.append(f"### Repo: {prefix}\n{collected.content}")
        changed_files.extend(f"{prefix}/{p}" for p in collected.changed_files)
        untracked_files.extend(f"{prefix}/{p}" for p in collected.untracked_files)
        skipped_binary.extend(f"{prefix}/{p}" for p in collected.skipped_binary)
        truncated = truncated or collected.truncated
        total_bytes += collected.total_bytes

    if git_repo_count == 0:
        raise CastError(t("cast.error.no_git_repo_for_diff"), exit_code=1)

    return CollectedDiff(
        stat="\n\n".join(stat_parts),
        content="\n\n".join(content_parts),
        changed_files=changed_files,
        untracked_files=untracked_files,
        skipped_binary=skipped_binary,
        truncated=truncated,
        total_bytes=total_bytes,
    )


def _compose_cast_prompt(
    *,
    scene_body: str,
    task_text: str,
    context_files: Sequence[str] | None,
    collected_diff: CollectedDiff | None,
) -> str:
    sections: list[str] = []
    if scene_body.strip():
        sections.append(scene_body.strip())

    if task_text.strip():
        sections.append(f"## 任务\n{task_text.strip()}")

    cleaned_ctx = [str(f).strip() for f in (context_files or []) if str(f).strip()]
    if cleaned_ctx:
        ctx_lines = "\n".join(f"- `{p}`" for p in cleaned_ctx)
        sections.append(f"## 参考文件\n{ctx_lines}")

    if collected_diff is not None:
        diff_blocks: list[str] = []
        if collected_diff.stat.strip():
            diff_blocks.append(f"### 变更统计\n```\n{collected_diff.stat.strip()}\n```")
        if collected_diff.content.strip():
            diff_blocks.append(f"### Diff 内容\n```diff\n{collected_diff.content.strip()}\n```")
        if diff_blocks:
            sections.append("## 未提交改动 (Diff)\n\n" + "\n\n".join(diff_blocks))

    if get_runtime_lang() == "en":
        sections.append("Please respond in English.")

    return "\n\n".join(sections).strip() + "\n"


def _capture_snapshots(dirs: Sequence[str]) -> list[DirSnapshot]:
    snaps: list[DirSnapshot] = []
    seen: set[str] = set()
    for d in dirs:
        if not d:
            continue
        resolved = str(Path(d).expanduser().resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        snaps.append(capture_snapshot(resolved))
    return snaps


def _diff_snapshots(snaps: Sequence[DirSnapshot]) -> list[str]:
    touched: set[str] = set()
    for snap in snaps:
        touched.update(diff_snapshot(snap))
    return sorted(touched)


def run_cast(
    scene_id: str,
    target: str,
    task_text_or_file: str | Path | None = None,
    *,
    to_worker: str | None = None,
    me: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    diff_ref: str | bool | None = None,
    resume_ref: str | None = None,
    context_files: Sequence[str] | None = None,
    allow_dirty: bool = False,
    allow_ask: bool = False,
    force: bool = False,
    timeout_seconds: int = 600,
    origin: str | None = None,
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Execute a lightweight read-only cognitive collaboration scene."""
    del allow_dirty  # Accepted for CLI/API forward-compatibility; fs_guard tracks delta cleanly.

    try:
        scene = get_scene(scene_id, home_override=home_override)
    except KeyError as exc:
        available = ", ".join(load_scenes(home_override=home_override).keys()) or t("cli.common.none")
        raise CastError(
            t("cast.error.unknown_scene", scene=scene_id, available=available),
            exit_code=2,
        ) from exc

    # D2: Cast is strictly read-only. Any write/mutating scene must go through plan.json + preview.
    if scene.access != "read":
        raise CastError(
            t("cast.error.read_only_scene_required", scene=scene.id, access=repr(scene.access)),
            exit_code=2,
        )

    effective_origin = resolve_origin(origin)
    effective_me = detect_me(me) if (me is not None and str(me).strip()) else effective_origin
    config = load_config(home_override=home_override, origin=effective_origin)
    store = RunStore(home_override=home_override, origin=effective_origin)

    ws_info = resolve_target(target, config)
    if not ws_info.repos:
        raise CastError(t("cast.error.empty_workspace", target=target), exit_code=2)

    primary_dir = ws_info.repos[0].path
    read_dirs = [r.path for r in ws_info.repos if r.path != primary_dir]
    probe_task = TaskSpec(id=scene.id, prompt="", workspace=target, read_only=True)
    track_name, track_reason = resolve_track(probe_task, ws_info, list(ws_info.repos), config)

    task_text = _load_task_text(task_text_or_file)
    if not task_text and scene.task_hint:
        task_text = scene.task_hint

    quota = get_quota_snapshot(config, fetch=False, home_override=home_override)

    # Handle `--resume <run_id[:task_id]>`
    current_round = 1
    resume_session_id: str | None = None
    prev_res: TaskResult | None = None
    prev_worker: str | None = None
    prev_track_override: bool | None = None
    explicit_to = to_worker

    if resume_ref is not None and str(resume_ref).strip():
        prev_run_id, prev_task_id = _parse_resume_ref(resume_ref)
        try:
            prev_manifest = store.load_manifest(prev_run_id)
        except FileNotFoundError as exc:
            raise CastError(t("cast.error.resume_run_not_found", run_id=prev_run_id), exit_code=1) from exc

        current_round = int(prev_manifest.round or 1) + 1
        if current_round > scene.max_rounds and not force:
            raise CastError(
                t(
                    "cast.error.max_rounds_exceeded",
                    scene=scene.id,
                    max_rounds=scene.max_rounds,
                    round=current_round,
                ),
                exit_code=1,
            )

        if prev_task_id:
            prev_res = prev_manifest.results.get(prev_task_id)
            if prev_res is None:
                raise CastError(
                    t("cast.error.resume_task_not_found", run_id=prev_run_id, task_id=prev_task_id),
                    exit_code=1,
                )
        else:
            prev_res = prev_manifest.results.get(scene.id)
            if prev_res is None and prev_manifest.results:
                prev_res = next(iter(prev_manifest.results.values()))

        if prev_res is not None:
            prev_worker = prev_res.worker
            resume_session_id = prev_res.session_id
        elif prev_manifest.routes:
            prev_worker = prev_manifest.routes[0].worker

        if explicit_to is None and prev_worker:
            explicit_to = prev_worker
            prev_track_override = bool(prev_manifest.track_override)

    selected_worker, track_override, notice = resolve_cast_worker(
        scene,
        track_name,
        me=effective_me,
        to_worker=explicit_to,
        force=force,
        config=config,
        quota=quota,
        home_override=home_override,
    )
    if prev_track_override is not None and to_worker is None and selected_worker == prev_worker:
        track_override = prev_track_override

    if resume_ref and prev_worker and selected_worker == prev_worker and notice == _self_explicit_notice():
        notice = None

    if effort is not None and str(effort).strip():
        raw_effort = str(effort).strip().lower()
    elif resume_ref and prev_res and selected_worker == prev_res.worker and prev_res.effort:
        raw_effort = str(prev_res.effort).strip().lower()
    else:
        raw_effort = str(scene.effort or "medium").strip().lower()

    if model and str(model).strip():
        effective_model = str(model).strip()
    elif resume_ref and prev_res and selected_worker == prev_res.worker and prev_res.model:
        effective_model = prev_res.model
    elif scene.models.get(selected_worker):
        effective_model = scene.models[selected_worker]
    else:
        effective_model = resolve_model_for_worker(
            selected_worker,
            _effort_to_profile(raw_effort),
            None,
            config,
        )

    clamped_effort, _clamp_reason = clamp_effort_for_model(raw_effort, effective_model, config)
    effective_effort = clamped_effort or raw_effort

    if resume_ref:
        prev_eff_norm = (
            str(prev_res.effort).strip().lower()
            if (prev_res is not None and prev_res.effort)
            else None
        )
        if (
            (prev_worker and selected_worker != prev_worker)
            or (prev_res is not None and prev_res.model and effective_model != prev_res.model)
            or (prev_eff_norm and effective_effort != prev_eff_norm)
        ):
            resume_session_id = None

    # Diff collection if scene requires diff or --diff was specified.
    want_diff = bool(scene.diff) or (diff_ref is not None and diff_ref is not False)
    collected_diff: CollectedDiff | None = None
    if want_diff:
        base_ref = diff_ref.strip() if isinstance(diff_ref, str) and diff_ref.strip() else None
        collected_diff = _collect_workspace_diff(
            [r.path for r in ws_info.repos],
            base_ref=base_ref,
        )
        if (
            not collected_diff.changed_files
            and not collected_diff.untracked_files
            and not collected_diff.skipped_binary
        ):
            raise CastError(t("cast.error.no_changes_to_review"), exit_code=1)

    if current_round >= 2 and scene.followup_prompt:
        scene_body = scene.followup_prompt
    else:
        scene_body = scene.first_prompt

    ctx_files = [str(f) for f in (context_files or []) if str(f).strip()]
    full_prompt = _compose_cast_prompt(
        scene_body=scene_body,
        task_text=task_text,
        context_files=ctx_files,
        collected_diff=collected_diff,
    )

    run_id = make_cast_run_id(scene.id)
    task_id = scene.id
    role_name = scene.id if scene.id in (config.get("roles") or {}) else None
    effective_allow_ask = bool(allow_ask)
    prev_ask_count = int(prev_res.ask_count) if prev_res is not None else 0
    prev_ask_history = list(prev_res.ask_history) if prev_res is not None else []
    task_spec = TaskSpec(
        id=task_id,
        prompt=task_text,
        workspace=target,
        write_repos=[],
        read_repos=[r.name for r in ws_info.repos],
        worker=selected_worker,
        model=effective_model,
        track=track_name,
        role=role_name,
        isolation="direct",
        context_files=ctx_files,
        timeout_seconds=timeout_seconds,
        read_only=True,
        allow_fallback=False,
        effort=effective_effort,
        allow_ask=effective_allow_ask,
    )
    if effective_allow_ask and task_spec.max_asks > 0 and prev_ask_count < task_spec.max_asks:
        ask_section = build_ask_prompt_section(
            max_asks=task_spec.max_asks,
            ask_count=prev_ask_count,
        )
        if ask_section:
            full_prompt = f"{full_prompt.rstrip()}\n\n{ask_section}\n"
    plan = PlanSpec(run_name=f"cast-{scene.id}-{ws_info.alias}", tasks=[task_spec])
    route_reason_parts = [track_reason, f"cast:{scene.id} r{current_round}"]
    if track_override:
        route_reason_parts.append(t("cast.route.track_override"))
    route = RouteDecision(
        task_id=task_id,
        track=track_name,
        worker=selected_worker,
        model=effective_model,
        agy_pool=classify_agy_pool(effective_model) if selected_worker == "antigravity" else None,
        isolation="direct",
        reason=t("cast.route.reason_sep").join(route_reason_parts),
        workspace_path=ws_info.workspace_file or primary_dir,
        primary_repo=primary_dir,
        write_repos=[],
        read_repos=[r.name for r in ws_info.repos],
        role=role_name,
    )

    localized_scene_name = localized_scene_field(scene, "name")
    localized_after = localized_scene_field(scene, "after") or None

    manifest = store.init_run(run_id, plan, [route], status="running", origin=effective_origin)
    manifest.mode = "cast"
    manifest.scene = scene.id
    manifest.round = current_round
    manifest.track_override = track_override
    manifest.after_guidance = localized_after
    store.save_manifest(manifest)

    tdir = store.task_dir(run_id, task_id)
    store.save_task_prompt(run_id, task_id, full_prompt)
    store.save_task_status(
        run_id,
        task_id,
        {
            "status": "running",
            "worker": selected_worker,
            "model": effective_model,
            "started_at": time.time(),
        },
    )

    add_dirs = list(read_dirs)
    for ext_dir in _collect_external_context_dirs(ctx_files, [primary_dir, *add_dirs]):
        if ext_dir not in add_dirs:
            add_dirs.append(ext_dir)

    runner = get_runner(selected_worker, home_override=home_override)
    first_to, idle_to = _watchdog_for(selected_worker, config)
    first_task_line = ""
    for _line in (task_text or "").splitlines():
        _cleaned = re.sub(r"^[#>*`\-\s]+", "", _line).strip()
        if _cleaned:
            first_task_line = " ".join(_cleaned.split())
            break
    cast_title = f"{scene.id}: {first_task_line}" if first_task_line else scene.id
    ctx = RunContext(
        task_id=task_id,
        prompt=full_prompt,
        primary_dir=primary_dir,
        add_dirs=add_dirs,
        model=effective_model,
        timeout_seconds=max(10, int(timeout_seconds)),
        read_only=True,
        enable_mcp=False,
        effort=effective_effort,
        first_activity_timeout=first_to,
        idle_timeout=idle_to,
        system_prefix="",
        title=cast_title,
    )

    snapshots = _capture_snapshots([primary_dir, *read_dirs])

    proc_res: ProcessResult | None = None
    exec_exc: Exception | None = None
    try:
        proc_res = asyncio.run(
            execute_process(
                runner,
                ctx,
                tdir / "events.jsonl",
                tdir / "stderr.log",
                resume_session_id=resume_session_id,
            )
        )
    except Exception as exc:
        exec_exc = exc

    touched_files = _diff_snapshots(snapshots)
    read_only_violation = bool(touched_files)

    parsed_question: TaskQuestion | None = None
    if exec_exc is not None or proc_res is None:
        err_msg = str(exec_exc) if exec_exc is not None else "Worker execution failed"
        result = TaskResult(
            task_id=task_id,
            status="failed",
            worker=selected_worker,
            model=effective_model,
            session_id=resume_session_id,
            exit_code=-1,
            duration_seconds=0.0,
            error=err_msg,
            touched_files=touched_files,
            read_only_violation=read_only_violation,
            ask_history=prev_ask_history,
            ask_count=prev_ask_count,
            effort=clamped_effort,
        )
    else:
        if (
            effective_allow_ask
            and prev_ask_count < task_spec.max_asks
            and not proc_res.is_error
            and proc_res.exit_code == 0
        ):
            parsed_question = parse_castrun_ask(
                proc_res.response_text or "",
                ask_round=prev_ask_count + 1,
            )
        if parsed_question is not None:
            result = TaskResult(
                task_id=task_id,
                status="needs_input",
                worker=selected_worker,
                model=effective_model,
                session_id=proc_res.session_id or resume_session_id,
                exit_code=proc_res.exit_code,
                duration_seconds=proc_res.duration_seconds,
                response_summary=proc_res.response_text[:16000],
                rate_limited=proc_res.rate_limited,
                error=None,
                usage=dict(proc_res.usage or {}),
                touched_files=touched_files,
                read_only_violation=read_only_violation,
                pending_question=parsed_question,
                ask_history=prev_ask_history,
                ask_count=prev_ask_count + 1,
                effort=clamped_effort,
            )
        else:
            status = "failed" if proc_res.is_error else "completed"
            result = TaskResult(
                task_id=task_id,
                status=status,
                worker=selected_worker,
                model=effective_model,
                session_id=proc_res.session_id or resume_session_id,
                exit_code=proc_res.exit_code,
                duration_seconds=proc_res.duration_seconds,
                response_summary=proc_res.response_text[:16000],
                rate_limited=proc_res.rate_limited,
                error=proc_res.error_message,
                usage=dict(proc_res.usage or {}),
                touched_files=touched_files,
                read_only_violation=read_only_violation,
                ask_history=prev_ask_history,
                ask_count=prev_ask_count,
                effort=clamped_effort,
            )

    manifest.results[task_id] = result
    manifest.status = result.status
    store.save_task_summary(run_id, result)
    status_payload: dict[str, Any] = {
        "status": result.status,
        "worker": selected_worker,
        "model": effective_model,
        "duration_seconds": result.duration_seconds,
    }
    if parsed_question is not None:
        status_payload["pending_question"] = parsed_question.to_dict()
        status_payload["ask_count"] = result.ask_count
        store.append_task_event(
            run_id,
            task_id,
            {
                "type": "needs_input",
                "task_id": task_id,
                **parsed_question.to_dict(),
                "__timestamp": parsed_question.asked_at or utc_now_iso(),
            },
        )
    store.save_task_status(run_id, task_id, status_payload)
    store.save_task_diff(run_id, task_id, "")
    store.save_manifest(manifest)
    if parsed_question is not None:
        with contextlib.suppress(Exception):
            notify_run_needs_input(manifest, task_id, parsed_question, config)

    if result.status not in ("completed", "needs_input"):
        reason = (
            result.error
            or (proc_res.stall_reason if proc_res else None)
            or f"{selected_worker} exited with {result.exit_code}"
        )
        skip_cooldown = bool(proc_res is not None and proc_res.skip_cooldown)
        if skip_cooldown:
            updated_quota = quota
        else:
            cooldown_minutes = int((config.get("quota_policy") or {}).get("cooldown_minutes", 30))
            updated_quota = record_cooldown(
                selected_worker,
                None,
                cooldown_minutes,
                reason[:200],
                home_override=home_override,
            )
        installed_now = _get_installed_workers(
            None,
            home_override=home_override,
            config=config,
            quota=updated_quota,
        )
        alts = _collect_non_cooling_alternatives(
            selected_worker,
            scene.prefer,
            installed_now,
            updated_quota,
            time.time(),
            me=effective_me if effective_me != "unknown" else None,
        )
        alt_part = t("cast.error.exec_alternatives", alternatives=", ".join(alts)) if alts else ""
        if skip_cooldown:
            raise CastError(
                t(
                    "cast.error.exec_failed_precondition",
                    run_id=run_id,
                    worker=selected_worker,
                    reason=reason,
                    alt_part=alt_part,
                ),
                exit_code=1,
                alternatives=alts,
            )
        raise CastError(
            t(
                "cast.error.exec_failed_cooldown",
                run_id=run_id,
                worker=selected_worker,
                reason=reason,
                cooldown_minutes=cooldown_minutes,
                alt_part=alt_part,
            ),
            exit_code=1,
            alternatives=alts,
        )

    response_text = proc_res.response_text if proc_res is not None else ""
    payload_out: dict[str, Any] = {
        "run_id": run_id,
        "mode": "cast",
        "scene": scene.id,
        "scene_name": localized_scene_name,
        "task_id": task_id,
        "round": current_round,
        "max_rounds": scene.max_rounds,
        "status": result.status,
        "worker": selected_worker,
        "model": effective_model,
        "effort": effective_effort,
        "track": track_name,
        "track_override": track_override,
        "session_id": result.session_id,
        "duration_seconds": result.duration_seconds,
        "response": response_text,
        "response_summary": result.response_summary,
        "usage": result.usage,
        "touched_files": touched_files,
        "read_only_violation": read_only_violation,
        "notice": notice,
        "after_guidance": localized_after,
        "origin": effective_origin,
    }
    if result.pending_question is not None:
        payload_out["pending_question"] = result.pending_question.to_dict()
        payload_out["ask_count"] = result.ask_count
    return payload_out
