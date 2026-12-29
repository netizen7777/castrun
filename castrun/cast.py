"""Lightweight read-only and disposable-sandbox multi-agent collaboration engine (`cast`)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import platform_utils, security
from .ask_protocol import build_ask_prompt_section, parse_castrun_ask
from .config import clamp_effort_for_model, is_isolated_track, load_config
from .diff_collector import CollectedDiff, _truncate_with_notice, collect_uncommitted_diff
from .engine import _collect_external_context_dirs, _watchdog_for
from .fs_guard import DirSnapshot, capture_snapshot, diff_snapshot
from .i18n import get_runtime_lang, t
from .models import PlanSpec, QuotaSnapshot, RouteDecision, TaskQuestion, TaskResult, TaskSpec
from .notify import notify_run_needs_input
from .origin import detect_me, resolve_origin
from .quota import (
    _agy_pool_ready,
    _find_alt_agy_model,
    classify_agy_pool,
    get_quota_snapshot,
    is_in_cooldown,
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
from .worktree import WorktreeManager, collect_diff_and_audit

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

SANDBOX_MIRROR_MAX_FILE_BYTES = 10 * 1024 * 1024
SANDBOX_PATCH_MAX_BYTES = 256_000
_SANDBOX_PATCH_REDACT_CAP_BYTES = 2_000_000
_ALLOWED_CAST_ACCESS: frozenset[str] = frozenset({"read", "sandbox"})

PANEL_MIN_MEMBERS = 2
PANEL_MAX_MEMBERS = 4
PANEL_INLINE_MEMBER_CHAR_LIMIT = 4000
PANEL_INLINE_TOTAL_CHAR_LIMIT = 10000

BUILTIN_CAST_LENSES: dict[str, dict[str, str]] = {
    "skeptic": {
        "name_key": "cast.lens.skeptic.name",
        "prompt_key": "cast.lens.skeptic.prompt",
    },
    "invariant": {
        "name_key": "cast.lens.invariant.name",
        "prompt_key": "cast.lens.invariant.prompt",
    },
    "pragmatic": {
        "name_key": "cast.lens.pragmatic.name",
        "prompt_key": "cast.lens.pragmatic.prompt",
    },
    "challenger": {
        "name_key": "cast.lens.challenger.name",
        "prompt_key": "cast.lens.challenger.prompt",
    },
}

DEFAULT_LENS_PAIR: tuple[str, str] = ("pragmatic", "skeptic")

SCENE_DEFAULT_LENS_PAIRS: dict[str, tuple[str, str]] = {
    "review": ("skeptic", "invariant"),
    "blast-radius": ("skeptic", "invariant"),
    "plan": ("pragmatic", "challenger"),
    "check": ("pragmatic", "challenger"),
}

_WORKER_DEFAULT_FAMILY: dict[str, str] = {
    "antigravity": "gemini",
    "geminidock": "gemini",
    "gemini-cli": "gemini",
    "claude": "claude",
    "codex": "openai",
    "grok": "grok",
    "qwen": "qwen",
    "kimi": "kimi",
    "minimax": "minimax",
}


@dataclass
class CastPanelMember:
    """Resolved seat in a multi-agent cast panel."""

    slot: str
    worker: str
    model: str
    effort: str
    lens: str | None = None
    track_override: bool = False
    agy_pool: str | None = None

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

        is_sandbox_scene = spec.access == "sandbox"
        if is_sandbox_scene and not spec.diff:
            diff_label = t("cast.show.sandbox_diff_auto")
        else:
            diff_label = t("cast.show.diff_on") if spec.diff else t("cast.show.diff_off")
        meta_str = t(
            "cast.show.scene_meta",
            effort=spec.effort,
            rounds=spec.max_rounds,
            diff=diff_label,
        )
        if is_sandbox_scene:
            meta_str = f"{meta_str} / {t('cast.show.sandbox')}"
        if spec.models:
            models_brief = ", ".join(f"{k}:{v}" for k, v in spec.models.items())
            prefer_str = f"{prefer_str} (models: {models_brief})"
        lines.append(
            f"| {no_str} | `{spec.id}` | {scene_name} | {usage} | {default_member} | {prefer_str} | {meta_str} |"
        )

    lines.extend(["", t("cast.show.panel_hint"), t("cast.show.sandbox_hint")])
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
    lens: str | None = None,
) -> str:
    sections: list[str] = []
    if scene_body.strip():
        sections.append(scene_body.strip())

    if lens:
        lens_id = str(lens).strip().lower()
        lens_spec = BUILTIN_CAST_LENSES.get(lens_id)
        if lens_spec is not None:
            lens_name = t(lens_spec["name_key"])
            lens_prompt = t(lens_spec["prompt_key"])
            lens_heading = t("cast.panel.lens_heading", lens_name=lens_name, lens_id=lens_id)
            sections.append(f"{lens_heading}\n{lens_prompt}")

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


def _run_sandbox_git(
    repo_path: Path | str,
    args: Sequence[str],
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(repo_path), *args],
        capture_output=True,
        check=False,
    )


def _decode_git_bytes(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _is_secret_env_filename(name: str) -> bool:
    low = name.lower()
    return low.startswith(".env") and not low.endswith((".example", ".sample", ".template"))


def _prune_empty_parents(start_dir: Path, stop_root: Path) -> None:
    cur = start_dir
    while cur != stop_root and cur.is_relative_to(stop_root):
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _resolve_sandbox_git_root(primary_dir: Path | str) -> Path:
    """Validate that *primary_dir* lies in a Git work tree with a valid HEAD commit."""
    raw_display = str(primary_dir)
    try:
        repo_dir = Path(primary_dir).expanduser().resolve()
    except OSError as exc:
        raise CastError(
            t("cast.error.sandbox_requires_git", target=raw_display),
            exit_code=2,
        ) from exc

    if not repo_dir.is_dir():
        raise CastError(
            t("cast.error.sandbox_requires_git", target=raw_display),
            exit_code=2,
        )

    inside = _run_sandbox_git(repo_dir, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or _decode_git_bytes(inside.stdout).strip().lower() != "true":
        raise CastError(
            t("cast.error.sandbox_requires_git", target=raw_display),
            exit_code=2,
        )

    top_res = _run_sandbox_git(repo_dir, ["rev-parse", "--show-toplevel"])
    top_raw = _decode_git_bytes(top_res.stdout).strip()
    if top_res.returncode != 0 or not top_raw:
        raise CastError(
            t("cast.error.sandbox_requires_git", target=raw_display),
            exit_code=2,
        )

    head_res = _run_sandbox_git(repo_dir, ["rev-parse", "--verify", "HEAD^{commit}"])
    if head_res.returncode != 0:
        raise CastError(
            t("cast.error.sandbox_requires_git", target=raw_display),
            exit_code=2,
        )

    return security.assert_safe_path(Path(top_raw).resolve())


def _mirror_working_tree_to_sandbox(
    src_repo: Path | str,
    dst_worktree: Path | str,
    *,
    max_file_bytes: int = SANDBOX_MIRROR_MAX_FILE_BYTES,
) -> tuple[list[str], list[str]]:
    """Safely mirror uncommitted working-tree changes from *src_repo* into *dst_worktree*.

    Skips `.git`, path traversal, symlinks/directory links, non-example `.env*` files,
    sensitive path escapes, non-regular files, and files exceeding *max_file_bytes*.
    Returns `(mirrored_files, mirrored_skipped)`.
    """
    src_root = security.assert_safe_path(Path(src_repo).expanduser().resolve())
    dst_root = security.assert_safe_path(Path(dst_worktree).expanduser().resolve())

    status_res = _run_sandbox_git(src_root, ["status", "--porcelain=v1", "-z", "-uall"])
    if status_res.returncode != 0:
        err = _decode_git_bytes(status_res.stderr).strip() or "git status failed"
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)

    tokens = status_res.stdout.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens = tokens[:-1]

    mirrored: list[str] = []
    mirrored_seen: set[str] = set()
    skipped: list[str] = []
    skipped_seen: set[str] = set()

    def _record_mirrored(rel: str) -> None:
        if rel and rel not in mirrored_seen:
            mirrored_seen.add(rel)
            mirrored.append(rel)

    def _record_skipped(rel: str) -> None:
        if rel and rel not in skipped_seen:
            skipped_seen.add(rel)
            skipped.append(rel)

    # Parse porcelain=v1 -z tokens: `XY SP <path>` (or `XY SP <new_path>\0<orig_path>` for R/C).
    raw_ops: list[tuple[str, str, str | None]] = []
    i = 0
    n = len(tokens)
    while i < n:
        raw_tok = tokens[i]
        i += 1
        try:
            rec = raw_tok.decode("utf-8")
        except UnicodeDecodeError:
            _record_skipped(raw_tok[3:].decode("utf-8", errors="replace") or "<non-utf8>")
            if (
                len(raw_tok) >= 3
                and raw_tok[2:3] == b" "
                and (b"R" in raw_tok[:2] or b"C" in raw_tok[:2])
                and i < n
            ):
                orig_tok = tokens[i]
                i += 1
                _record_skipped(orig_tok.decode("utf-8", errors="replace") or "<non-utf8>")
            continue
        if len(rec) < 4 or rec[2] != " ":
            continue
        xy = rec[:2]
        path1 = rec[3:]
        if ("R" in xy or "C" in xy) and i < n:
            orig_tok = tokens[i]
            i += 1
            try:
                orig_path = orig_tok.decode("utf-8")
            except UnicodeDecodeError:
                _record_skipped(orig_tok.decode("utf-8", errors="replace") or "<non-utf8>")
                orig_path = ""
            if orig_path and "R" in xy:
                raw_ops.append(("rename_src", orig_path, path1))
        raw_ops.append(("sync", path1, None))

    def _validate_rel_pair(raw_rel: str) -> tuple[str, Path, Path] | None:
        if (
            not raw_rel
            or "\x00" in raw_rel
            or raw_rel.startswith(("/", "\\"))
        ):
            _record_skipped(raw_rel or "<empty>")
            return None
        norm_rel = raw_rel.rstrip("/")
        if not norm_rel or Path(norm_rel).is_absolute():
            _record_skipped(raw_rel)
            return None
        rel_parts = Path(norm_rel).parts
        if not rel_parts or any(part in ("", ".", "..", ".git") for part in rel_parts):
            _record_skipped(norm_rel)
            return None
        if _is_secret_env_filename(rel_parts[-1]):
            _record_skipped(norm_rel)
            return None

        cur_src = src_root
        cur_dst = dst_root
        last_idx = len(rel_parts) - 1
        for idx, part in enumerate(rel_parts):
            cur_src = cur_src / part
            cur_dst = cur_dst / part
            try:
                if cur_src.is_symlink() or platform_utils.is_dir_link(cur_src):
                    _record_skipped(norm_rel)
                    return None
                if idx < last_idx and (
                    cur_dst.is_symlink() or platform_utils.is_dir_link(cur_dst)
                ):
                    _record_skipped(norm_rel)
                    return None
            except OSError:
                _record_skipped(norm_rel)
                return None

        try:
            safe_src = security.assert_safe_path(
                security.ensure_within_dir(src_root, cur_src, label="sandbox_mirror_src")
            )
            safe_dst_parent = security.assert_safe_path(
                security.ensure_within_dir(
                    dst_root,
                    cur_dst.parent,
                    label="sandbox_mirror_dst",
                    allow_same=True,
                )
            )
            safe_dst = safe_dst_parent / rel_parts[-1]
        except (security.UnsafePathError, OSError):
            _record_skipped(norm_rel)
            return None

        return Path(*rel_parts).as_posix(), safe_src, safe_dst

    for op, raw_rel, rename_dst in raw_ops:
        validated = _validate_rel_pair(raw_rel)
        if validated is None:
            continue
        norm_rel, safe_src, safe_dst = validated

        if op == "rename_src":
            case_only_rename = bool(
                rename_dst
                and rename_dst != raw_rel
                and rename_dst.casefold() == raw_rel.casefold()
            )
            if not os.path.lexists(safe_src) or case_only_rename:
                if safe_dst.is_symlink() or safe_dst.is_file():
                    if not safe_dst.is_symlink():
                        with contextlib.suppress(OSError):
                            os.chmod(safe_dst, 0o600)
                    safe_dst.unlink(missing_ok=True)
                    _prune_empty_parents(safe_dst.parent, dst_root)
                    _record_mirrored(norm_rel)
            continue

        if not os.path.lexists(safe_src):
            if safe_dst.is_symlink() or safe_dst.is_file():
                if not safe_dst.is_symlink():
                    with contextlib.suppress(OSError):
                        os.chmod(safe_dst, 0o600)
                safe_dst.unlink(missing_ok=True)
                _prune_empty_parents(safe_dst.parent, dst_root)
                _record_mirrored(norm_rel)
            elif safe_dst.is_dir() and not platform_utils.is_dir_link(safe_dst):
                shutil.rmtree(safe_dst)
                _prune_empty_parents(safe_dst.parent, dst_root)
                _record_mirrored(norm_rel)
            continue

        try:
            st = safe_src.stat(follow_symlinks=False)
        except OSError:
            _record_skipped(norm_rel)
            continue

        if not stat.S_ISREG(st.st_mode):
            _record_skipped(norm_rel)
            continue

        if st.st_size > max_file_bytes:
            _record_skipped(norm_rel)
            continue

        if safe_dst.is_symlink():
            safe_dst.unlink(missing_ok=True)
        elif platform_utils.is_dir_link(safe_dst):
            os.rmdir(safe_dst)
        elif safe_dst.exists() and safe_dst.is_dir():
            shutil.rmtree(safe_dst)
        elif os.path.lexists(safe_dst):
            with contextlib.suppress(OSError):
                os.chmod(safe_dst, 0o600)
            safe_dst.unlink(missing_ok=True)

        anc = safe_dst.parent
        anc_chain: list[Path] = []
        while anc != dst_root and anc.is_relative_to(dst_root):
            anc_chain.append(anc)
            anc = anc.parent
        for parent_node in reversed(anc_chain):
            if parent_node.is_symlink() or parent_node.is_file():
                if not parent_node.is_symlink():
                    with contextlib.suppress(OSError):
                        os.chmod(parent_node, 0o600)
                parent_node.unlink(missing_ok=True)

        safe_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(safe_src, safe_dst, follow_symlinks=False)
        _record_mirrored(norm_rel)

    return mirrored, skipped


def _commit_sandbox_baseline(worktree_path: Path | str) -> str:
    """Stage mirrored changes in *worktree_path* and create an isolated baseline commit."""
    wt = security.assert_safe_path(Path(worktree_path).expanduser().resolve())
    add_res = _run_sandbox_git(wt, ["add", "-A"])
    if add_res.returncode != 0:
        err = _decode_git_bytes(add_res.stderr).strip() or "git add -A failed"
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)

    commit_res = _run_sandbox_git(
        wt,
        [
            "-c",
            "user.name=castrun-sandbox",
            "-c",
            "user.email=sandbox@castrun.local",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--no-verify",
            "--allow-empty",
            "-m",
            "castrun-sandbox-baseline",
        ],
    )
    if commit_res.returncode != 0:
        err = (
            _decode_git_bytes(commit_res.stderr).strip()
            or _decode_git_bytes(commit_res.stdout).strip()
            or "git commit baseline failed"
        )
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)

    head_res = _run_sandbox_git(wt, ["rev-parse", "HEAD"])
    base_head = _decode_git_bytes(head_res.stdout).strip()
    if head_res.returncode != 0 or not base_head:
        err = _decode_git_bytes(head_res.stderr).strip() or "git rev-parse HEAD failed"
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)
    return base_head


def _commit_post_bootstrap_tracked_changes(
    worktree_path: Path | str,
    current_base_head: str,
) -> str:
    """Stage tracked modifications introduced by bootstrap (`git add -u`) and advance baseline."""
    wt = security.assert_safe_path(Path(worktree_path).expanduser().resolve())
    add_res = _run_sandbox_git(wt, ["add", "-u"])
    if add_res.returncode != 0:
        err = _decode_git_bytes(add_res.stderr).strip() or "git add -u failed"
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)

    cached_diff = _run_sandbox_git(wt, ["diff", "--cached", "--quiet"])
    if cached_diff.returncode == 0:
        return current_base_head
    if cached_diff.returncode != 1:
        err = _decode_git_bytes(cached_diff.stderr).strip() or "git diff --cached failed"
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)

    commit_res = _run_sandbox_git(
        wt,
        [
            "-c",
            "user.name=castrun-sandbox",
            "-c",
            "user.email=sandbox@castrun.local",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--no-verify",
            "-m",
            "castrun-sandbox-post-bootstrap",
        ],
    )
    if commit_res.returncode != 0:
        err = (
            _decode_git_bytes(commit_res.stderr).strip()
            or _decode_git_bytes(commit_res.stdout).strip()
            or "git commit post-bootstrap baseline failed"
        )
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)

    head_res = _run_sandbox_git(wt, ["rev-parse", "HEAD"])
    new_head = _decode_git_bytes(head_res.stdout).strip()
    if head_res.returncode != 0 or not new_head:
        err = _decode_git_bytes(head_res.stderr).strip() or "git rev-parse HEAD failed"
        raise CastError(t("cast.error.sandbox_init_failed", error=err), exit_code=1)
    return new_head


def _hash_worktree_untracked_entry(worktree_root: Path, rel_path: str) -> str | None:
    cand = worktree_root / rel_path
    try:
        st = cand.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.readlink(cand)
        except OSError:
            return None
        digest = hashlib.sha256(b"symlink\x00" + os.fsencode(target)).hexdigest()
        return f"symlink:{digest}"
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        with cand.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        return f"file:{digest}"
    except OSError:
        return None


def _snapshot_untracked_hashes(worktree_path: Path) -> dict[str, str]:
    ls_res = _run_sandbox_git(
        worktree_path,
        ["ls-files", "--others", "--exclude-standard", "-z"],
    )
    if ls_res.returncode != 0:
        return {}
    hashes: dict[str, str] = {}
    for raw_tok in ls_res.stdout.split(b"\x00"):
        if not raw_tok:
            continue
        try:
            rel = raw_tok.decode("utf-8")
        except UnicodeDecodeError:
            continue
        digest = _hash_worktree_untracked_entry(worktree_path, rel)
        if digest is not None:
            hashes[rel] = digest
    return hashes


def _sanitize_and_truncate_sandbox_patch(
    raw_patch: str,
    *,
    max_bytes: int = SANDBOX_PATCH_MAX_BYTES,
) -> str:
    """Redact secrets from sandbox diff and enforce UTF-8-safe byte cap."""
    if not raw_patch or not raw_patch.strip():
        return ""
    pre_cap = max(_SANDBOX_PATCH_REDACT_CAP_BYTES, max_bytes * 4)
    raw_bytes = raw_patch.encode("utf-8")
    capped_input = (
        raw_bytes[:pre_cap].decode("utf-8", errors="ignore")
        if len(raw_bytes) > pre_cap
        else raw_patch
    )
    redacted = security.redact_secrets(capped_input)
    notice = f"\n... [truncated sandbox.patch: exceeded {max_bytes} bytes]\n"
    return _truncate_with_notice(redacted, max_bytes, notice)


def format_cast_sandbox_summary(sandbox: Mapping[str, Any]) -> str:
    """Format a localized human-readable summary block for a sandbox cast run."""
    if not sandbox or not sandbox.get("enabled"):
        return ""
    mirrored_files = list(sandbox.get("mirrored_files") or [])
    mirrored_skipped = list(sandbox.get("mirrored_skipped") or [])
    changed_files = list(sandbox.get("sandbox_changed_files") or [])
    cleanup_errors = [str(e) for e in (sandbox.get("cleanup_errors") or []) if str(e).strip()]
    diff_error = str(sandbox.get("diff_error") or "").strip()

    skipped_note = ""
    if mirrored_skipped:
        skipped_note = t(
            "cli.cast.sandbox.mirrored_skipped_note",
            skipped=len(mirrored_skipped),
            files=", ".join(mirrored_skipped),
        )

    lines: list[str] = [
        t("cli.cast.sandbox.header"),
        t(
            "cli.cast.sandbox.mirrored",
            count=len(mirrored_files),
            skipped_note=skipped_note,
        ),
    ]
    if changed_files:
        lines.append(
            t(
                "cli.cast.sandbox.changed_files",
                count=len(changed_files),
                files=", ".join(changed_files),
            )
        )
    else:
        lines.append(t("cli.cast.sandbox.changed_none"))

    if diff_error:
        lines.append(t("cli.cast.sandbox.diff_error_warning", error=diff_error))

    if sandbox.get("sandbox_patch_path"):
        lines.append(t("cli.cast.sandbox.patch_path", path=sandbox["sandbox_patch_path"]))
    if sandbox.get("reply_path"):
        lines.append(t("cli.cast.sandbox.reply_path", path=sandbox["reply_path"]))

    if sandbox.get("cleaned_up") and not cleanup_errors:
        lines.append(t("cli.cast.sandbox.cleaned_up"))
    else:
        err_text = "; ".join(cleanup_errors) if cleanup_errors else t("cli.common.none")
        lines.append(t("cli.cast.sandbox.cleanup_warning", errors=err_text))
    return "\n".join(lines)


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
    """Execute a lightweight read-only or disposable-sandbox collaboration scene."""
    del allow_dirty  # Accepted for CLI/API forward-compatibility; fs_guard tracks delta cleanly.

    try:
        scene = get_scene(scene_id, home_override=home_override)
    except KeyError as exc:
        available = ", ".join(load_scenes(home_override=home_override).keys()) or t("cli.common.none")
        raise CastError(
            t("cast.error.unknown_scene", scene=scene_id, available=available),
            exit_code=2,
        ) from exc

    # D2: Cast allows strictly read-only or disposable worktree sandbox scenes; mutating scenes use plan.json + preview.
    if scene.access not in _ALLOWED_CAST_ACCESS:
        raise CastError(
            t("cast.error.read_only_scene_required", scene=scene.id, access=repr(scene.access)),
            exit_code=2,
        )
    is_sandbox = scene.access == "sandbox"

    if is_sandbox and resume_ref is not None:
        raise CastError(
            t("cast.error.sandbox_no_resume", scene=scene.id),
            exit_code=2,
        )

    effective_origin = resolve_origin(origin)
    effective_me = detect_me(me) if (me is not None and str(me).strip()) else effective_origin
    config = load_config(home_override=home_override, origin=effective_origin)
    store = RunStore(home_override=home_override, origin=effective_origin)

    ws_info = resolve_target(target, config)
    if not ws_info.repos:
        raise CastError(t("cast.error.empty_workspace", target=target), exit_code=2)
    if is_sandbox and len(ws_info.repos) > 1:
        raise CastError(
            t("cast.error.sandbox_single_repo_only", scene=scene.id, count=len(ws_info.repos)),
            exit_code=2,
        )

    primary_dir = ws_info.repos[0].path
    read_dirs = [r.path for r in ws_info.repos if r.path != primary_dir]
    sandbox_git_root: Path | None = None
    if is_sandbox:
        sandbox_git_root = _resolve_sandbox_git_root(primary_dir)

    probe_task = TaskSpec(id=scene.id, prompt="", workspace=target, read_only=not is_sandbox)
    track_name, track_reason = resolve_track(probe_task, ws_info, list(ws_info.repos), config)

    explicit_task_text = _load_task_text(task_text_or_file)
    explicit_diff = diff_ref is not None and diff_ref is not False
    probed_sandbox_diff: CollectedDiff | None = None
    if is_sandbox and not explicit_diff and not scene.diff:
        probed_sandbox_diff = _collect_workspace_diff(
            [primary_dir],
            base_ref=None,
        )
        has_probed_changes = bool(
            probed_sandbox_diff.changed_files
            or probed_sandbox_diff.untracked_files
            or probed_sandbox_diff.skipped_binary
        )
        if not has_probed_changes:
            if not explicit_task_text:
                raise CastError(
                    t("cast.error.sandbox_needs_changes_or_task", scene=scene.id),
                    exit_code=2,
                )
            probed_sandbox_diff = None

    task_text = explicit_task_text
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

    # Diff collection: explicit --diff / scene.diff=true forces collection; sandbox auto-attaches dirty diff.
    want_diff = bool(scene.diff) or explicit_diff
    collected_diff: CollectedDiff | None = probed_sandbox_diff
    if want_diff:
        base_ref = diff_ref.strip() if isinstance(diff_ref, str) and diff_ref.strip() else None
        diff_repo_dirs = [primary_dir] if is_sandbox else [r.path for r in ws_info.repos]
        collected_diff = _collect_workspace_diff(
            diff_repo_dirs,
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

    primary_resolved = Path(primary_dir).expanduser().resolve()
    sandbox_exec_base: Path | None = None
    if is_sandbox and sandbox_git_root is not None:
        if (
            primary_resolved.is_dir()
            and (
                primary_resolved == sandbox_git_root
                or primary_resolved.is_relative_to(sandbox_git_root)
            )
        ):
            sandbox_exec_base = primary_resolved
        else:
            sandbox_exec_base = sandbox_git_root

    raw_ctx_files = [str(f) for f in (context_files or []) if str(f).strip()]
    ctx_files: list[str] = []
    for raw_cf in raw_ctx_files:
        if is_sandbox and sandbox_git_root is not None and sandbox_exec_base is not None:
            cand = Path(raw_cf).expanduser()
            if cand.is_absolute():
                resolved_cf = security.assert_safe_path(cand)
                if resolved_cf == sandbox_exec_base:
                    ctx_files.append(".")
                    continue
                if resolved_cf.is_relative_to(sandbox_exec_base):
                    ctx_files.append(resolved_cf.relative_to(sandbox_exec_base).as_posix())
                    continue
                if (
                    resolved_cf == sandbox_git_root
                    or resolved_cf.is_relative_to(sandbox_git_root)
                ):
                    ctx_files.append(
                        Path(os.path.relpath(resolved_cf, sandbox_exec_base)).as_posix()
                    )
                    continue
        ctx_files.append(raw_cf)

    full_prompt = _compose_cast_prompt(
        scene_body=scene_body,
        task_text=task_text,
        context_files=ctx_files,
        collected_diff=collected_diff,
    )

    run_id = make_cast_run_id(scene.id)
    task_id = scene.id
    role_name = scene.id if scene.id in (config.get("roles") or {}) else None
    effective_allow_ask = bool(allow_ask) and not is_sandbox
    prev_ask_count = int(prev_res.ask_count) if prev_res is not None else 0
    prev_ask_history = list(prev_res.ask_history) if prev_res is not None else []
    isolation_mode = "worktree" if is_sandbox else "direct"
    write_repo_names = [ws_info.repos[0].name] if is_sandbox else []
    read_repo_names = (
        [r.name for r in ws_info.repos[1:]] if is_sandbox else [r.name for r in ws_info.repos]
    )
    task_spec = TaskSpec(
        id=task_id,
        prompt=task_text,
        workspace=target,
        write_repos=write_repo_names,
        read_repos=read_repo_names,
        worker=selected_worker,
        model=effective_model,
        track=track_name,
        role=role_name,
        isolation=isolation_mode,
        context_files=ctx_files,
        timeout_seconds=timeout_seconds,
        read_only=not is_sandbox,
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
        isolation=isolation_mode,
        reason=t("cast.route.reason_sep").join(route_reason_parts),
        workspace_path=ws_info.workspace_file or primary_dir,
        primary_repo=primary_dir,
        write_repos=write_repo_names,
        read_repos=read_repo_names,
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

    runner = get_runner(selected_worker, home_override=home_override)
    first_to, idle_to = _watchdog_for(selected_worker, config)
    first_task_line = ""
    for _line in (task_text or "").splitlines():
        _cleaned = re.sub(r"^[#>*`\-\s]+", "", _line).strip()
        if _cleaned:
            first_task_line = " ".join(_cleaned.split())
            break
    cast_title = f"{scene.id}: {first_task_line}" if first_task_line else scene.id

    guard_dirs = (
        [str(sandbox_git_root), primary_dir, *read_dirs]
        if (is_sandbox and sandbox_git_root is not None)
        else [primary_dir, *read_dirs]
    )
    snapshots = _capture_snapshots(guard_dirs)

    proc_res: ProcessResult | None = None
    exec_exc: Exception | None = None
    mirrored_files: list[str] = []
    mirrored_skipped: list[str] = []
    sandbox_changed_files: list[str] = []
    sandbox_patch = ""
    sandbox_patch_path: Path | None = None
    reply_path: Path | None = None
    cleanup_errors: list[str] = []
    sandbox_cleaned_up = False
    sandbox_diff_error: str | None = None

    def _build_sandbox_info() -> dict[str, Any]:
        return {
            "enabled": True,
            "cleaned_up": sandbox_cleaned_up,
            "cleanup_errors": cleanup_errors,
            "mirrored_files": mirrored_files,
            "mirrored_skipped": mirrored_skipped,
            "sandbox_changed_files": sandbox_changed_files,
            "sandbox_patch_path": str(sandbox_patch_path) if sandbox_patch_path is not None else None,
            "reply_path": str(reply_path) if reply_path is not None else None,
            "diff_error": sandbox_diff_error,
        }

    if is_sandbox:
        assert sandbox_git_root is not None
        wt_mgr = WorktreeManager(home_override=home_override, origin=effective_origin)
        raw_slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", ws_info.repos[0].name)
        repo_slug = re.sub(r"\.{2,}", "-", raw_slug)[:128].strip(".-") or "repo"
        wt_path: Path | None = None
        wt_branch: str | None = None
        sandbox_base_head: str | None = None
        post_bootstrap_untracked_hashes: dict[str, str] = {}
        init_exc: BaseException | None = None

        try:
            try:
                wt_path = wt_mgr.worktree_path(run_id, task_id, repo_slug)
                wt_branch = wt_mgr.branch_name(run_id, task_id, repo_slug)
                wt_path, wt_branch, _ = wt_mgr.create_worktree(
                    sandbox_git_root,
                    run_id,
                    task_id,
                    repo_slug,
                )
                mirrored_files, mirrored_skipped = _mirror_working_tree_to_sandbox(
                    sandbox_git_root,
                    wt_path,
                )
                sandbox_base_head = _commit_sandbox_baseline(wt_path)
                extra_env = wt_mgr.bootstrap_worktree(
                    sandbox_git_root,
                    wt_path,
                    strategy="auto",
                    copy_env_files=False,
                    trust_repo_hooks=False,
                    sandbox_strict=True,
                )
                sandbox_base_head = _commit_post_bootstrap_tracked_changes(
                    wt_path,
                    sandbox_base_head,
                )
                post_bootstrap_untracked_hashes = _snapshot_untracked_hashes(wt_path)
            except CastError as exc:
                init_exc = exc
            except Exception as exc:
                init_exc = CastError(
                    t("cast.error.sandbox_init_failed", error=exc),
                    exit_code=1,
                )

            if init_exc is None:
                assert wt_path is not None
                exec_primary_dir = str(wt_path)
                if primary_resolved != sandbox_git_root and primary_resolved.is_relative_to(
                    sandbox_git_root
                ):
                    sub_cand = wt_path / primary_resolved.relative_to(sandbox_git_root)
                    if not sub_cand.exists() and primary_resolved.is_dir():
                        sub_cand.mkdir(parents=True, exist_ok=True)
                    if sub_cand.is_dir():
                        exec_primary_dir = str(sub_cand)

                forbidden_roots = [
                    sandbox_git_root,
                    primary_resolved,
                    *(Path(rd).expanduser().resolve() for rd in read_dirs if rd),
                ]
                add_dirs: list[str] = []
                for ext_dir in _collect_external_context_dirs(
                    ctx_files,
                    [exec_primary_dir, str(wt_path)],
                ):
                    ext_resolved = Path(ext_dir).expanduser().resolve()
                    if any(
                        ext_resolved == root or ext_resolved.is_relative_to(root)
                        for root in forbidden_roots
                    ):
                        continue
                    if ext_dir not in add_dirs:
                        add_dirs.append(ext_dir)

                ctx = RunContext(
                    task_id=task_id,
                    prompt=full_prompt,
                    primary_dir=exec_primary_dir,
                    add_dirs=add_dirs,
                    model=effective_model,
                    timeout_seconds=max(10, int(timeout_seconds)),
                    read_only=False,
                    enable_mcp=False,
                    extra_env=extra_env,
                    effort=effective_effort,
                    first_activity_timeout=first_to,
                    idle_timeout=idle_to,
                    system_prefix="",
                    title=cast_title,
                )

                try:
                    proc_res = asyncio.run(
                        execute_process(
                            runner,
                            ctx,
                            tdir / "events.jsonl",
                            tdir / "stderr.log",
                            resume_session_id=None,
                        )
                    )
                except Exception as exc:
                    exec_exc = exc

                if wt_path.is_dir() and sandbox_base_head:
                    try:
                        unchanged_bootstrap_dirty = {
                            rel
                            for rel, before_hash in post_bootstrap_untracked_hashes.items()
                            if _hash_worktree_untracked_entry(wt_path, rel) == before_hash
                        }
                        c_files, _oob, raw_patch = collect_diff_and_audit(
                            work_path=wt_path,
                            base_head=sandbox_base_head,
                            owned_paths=[],
                            initial_dirty=unchanged_bootstrap_dirty,
                        )
                        sandbox_changed_files = c_files
                        sandbox_patch = _sanitize_and_truncate_sandbox_patch(raw_patch)
                    except Exception as diff_exc:
                        sandbox_diff_error = str(diff_exc)

                tdir.mkdir(parents=True, exist_ok=True)
                sandbox_patch_path = tdir / "sandbox.patch"
                sandbox_patch_path.write_text(sandbox_patch, encoding="utf-8")
                reply_path = tdir / "reply.md"
                reply_path.write_text(
                    (proc_res.response_text if proc_res is not None else "") or "",
                    encoding="utf-8",
                )
        finally:
            if wt_path is not None and wt_branch is not None:
                branch_exists = (
                    _run_sandbox_git(
                        sandbox_git_root,
                        ["show-ref", "--verify", "--quiet", f"refs/heads/{wt_branch}"],
                    ).returncode
                    == 0
                )
                try:
                    cleanup_errors = wt_mgr.remove_worktree(
                        sandbox_git_root,
                        wt_path,
                        branch_name=wt_branch,
                        delete_branch=branch_exists,
                    )
                except Exception as clean_exc:
                    cleanup_errors = [str(clean_exc)]
                _prune_empty_parents(wt_path.parent, store.run_dir(run_id))
                branch_after = (
                    _run_sandbox_git(
                        sandbox_git_root,
                        ["show-ref", "--verify", "--quiet", f"refs/heads/{wt_branch}"],
                    ).returncode
                    != 0
                )
                sandbox_cleaned_up = (not wt_path.exists()) and branch_after and not cleanup_errors
            else:
                sandbox_cleaned_up = not cleanup_errors

        if init_exc is not None:
            touched_files = _diff_snapshots(snapshots)
            read_only_violation = bool(touched_files)
            sandbox_info = _build_sandbox_info()
            init_result = TaskResult(
                task_id=task_id,
                status="failed",
                worker=selected_worker,
                model=effective_model,
                exit_code=-1,
                duration_seconds=0.0,
                error=str(init_exc),
                touched_files=touched_files,
                read_only_violation=read_only_violation,
                ask_history=prev_ask_history,
                ask_count=prev_ask_count,
                effort=clamped_effort,
            )
            manifest.results[task_id] = init_result
            manifest.status = "failed"
            store.save_task_summary(run_id, init_result)
            store.save_task_status(
                run_id,
                task_id,
                {
                    "status": "failed",
                    "worker": selected_worker,
                    "model": effective_model,
                    "error": str(init_exc),
                    "touched_files": touched_files,
                    "read_only_violation": read_only_violation,
                    "sandbox": sandbox_info,
                },
            )
            store.save_manifest(manifest)
            raise init_exc
    else:
        add_dirs = list(read_dirs)
        for ext_dir in _collect_external_context_dirs(ctx_files, [primary_dir, *add_dirs]):
            if ext_dir not in add_dirs:
                add_dirs.append(ext_dir)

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
    sandbox_info: dict[str, Any] | None = None
    if is_sandbox:
        sandbox_info = _build_sandbox_info()
        status_payload["sandbox"] = sandbox_info

    store.save_task_status(run_id, task_id, status_payload)
    store.save_task_diff(run_id, task_id, sandbox_patch if is_sandbox else "")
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
    if sandbox_info is not None:
        payload_out["sandbox"] = sandbox_info
    if result.pending_question is not None:
        payload_out["pending_question"] = result.pending_question.to_dict()
        payload_out["ask_count"] = result.ask_count
    return payload_out


def parse_panel_spec(raw: str) -> list[tuple[str, str | None, str | None]]:
    """Parse comma-separated `worker[:model][#lens]` specs with strict validation."""
    if not isinstance(raw, str) or not raw.strip():
        raise CastError(t("cast.panel.error.empty_spec"), exit_code=2)

    parts = raw.split(",")
    parsed: list[tuple[str, str | None, str | None]] = []
    available_lenses = ", ".join(BUILTIN_CAST_LENSES.keys())

    for raw_part in parts:
        item = raw_part.strip()
        if not item or item.count("#") > 1:
            raise CastError(t("cast.panel.error.invalid_format", item=raw_part), exit_code=2)

        lens: str | None = None
        lhs = item
        if "#" in item:
            lhs, raw_lens = item.split("#", 1)
            lens = raw_lens.strip().lower()
            if not lens:
                raise CastError(t("cast.panel.error.invalid_format", item=item), exit_code=2)
            if lens not in BUILTIN_CAST_LENSES:
                raise CastError(
                    t("cast.panel.error.unknown_lens", lens=lens, available=available_lenses),
                    exit_code=2,
                )

        model_id: str | None = None
        if ":" in lhs:
            worker_raw, model_raw = lhs.split(":", 1)
            worker = worker_raw.strip()
            model_id = model_raw.strip()
            if not worker or not model_id or any(ch.isspace() for ch in worker):
                raise CastError(t("cast.panel.error.invalid_format", item=item), exit_code=2)
        else:
            worker = lhs.strip()
            if not worker or any(ch.isspace() for ch in worker):
                raise CastError(t("cast.panel.error.invalid_format", item=item), exit_code=2)

        parsed.append((worker, model_id, lens))

    if len(parsed) < PANEL_MIN_MEMBERS or len(parsed) > PANEL_MAX_MEMBERS:
        raise CastError(
            t(
                "cast.panel.error.member_count",
                min_members=PANEL_MIN_MEMBERS,
                max_members=PANEL_MAX_MEMBERS,
                actual=len(parsed),
            ),
            exit_code=2,
        )

    return parsed


def _infer_model_family(worker: str, model: str) -> str:
    """Infer broad model family for heterogeneity routing."""
    lower = (model or "").strip().lower()
    if lower and lower not in ("default", "auto"):
        if "gemini" in lower:
            return "gemini"
        if "claude" in lower:
            return "claude"
        if "gpt" in lower or "codex" in lower or re.match(r"^o[134](?:[-_.]|$)", lower):
            return "openai"
        if "grok" in lower:
            return "grok"
        if "qwen" in lower:
            return "qwen"
        if "kimi" in lower or "moonshot" in lower:
            return "kimi"
        if "minimax" in lower or "abab" in lower:
            return "minimax"
        if "deepseek" in lower:
            return "deepseek"
        if "glm" in lower:
            return "glm"
    return _WORKER_DEFAULT_FAMILY.get(worker.strip().lower(), worker.strip().lower())


def _is_panel_worker_ready(
    worker: str,
    model_id: str,
    quota: QuotaSnapshot,
    now: float,
    force: bool,
) -> bool:
    if force:
        return True
    if worker == "antigravity":
        return not is_in_cooldown(quota, "antigravity", classify_agy_pool(model_id), now=now)
    cd_secs, _ = _resolve_cooldown_for_agent(worker, quota, now)
    return cd_secs == 0


def _assign_unique_panel_slots(members: list[CastPanelMember]) -> list[CastPanelMember]:
    worker_counts: dict[str, int] = {}
    for m in members:
        worker_counts[m.worker] = worker_counts.get(m.worker, 0) + 1

    base_slots: list[str] = []
    for m in members:
        if m.lens:
            base = f"{m.worker}#{m.lens}"
        elif worker_counts.get(m.worker, 0) > 1:
            base = f"{m.worker}:{m.model}"
        else:
            base = m.worker
        base_slots.append(base)

    slot_totals: dict[str, int] = {}
    for s in base_slots:
        slot_totals[s] = slot_totals.get(s, 0) + 1

    seen_counts: dict[str, int] = {}
    for m, base in zip(members, base_slots):
        if slot_totals[base] > 1:
            seen_counts[base] = seen_counts.get(base, 0) + 1
            m.slot = f"{base}-{seen_counts[base]}"
        else:
            m.slot = base
    return members


def _lookup_cast_panel_preset(
    config: dict[str, Any],
    track_name: str,
    scene_id: str,
    *,
    is_isolated: bool = False,
) -> tuple[str, Any] | None:
    presets = config.get("cast_panels")
    if not isinstance(presets, dict):
        return None
    keys = (
        (f"{track_name}:{scene_id}", track_name)
        if is_isolated
        else (f"{track_name}:{scene_id}", track_name, scene_id, "default")
    )
    for key in keys:
        val = presets.get(key)
        if val is not None and val != "" and val != []:
            return key, val
    return None


def resolve_cast_panel(
    scene: SceneSpec,
    track_name: str,
    *,
    panel_spec: str | None = "auto",
    me: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    force: bool = False,
    config: dict[str, Any],
    quota: QuotaSnapshot,
    home_override: Path | str | None = None,
    installed_workers: Sequence[str] | set[str] | None = None,
) -> tuple[list[CastPanelMember], str, str | None]:
    """Resolve `(members, strategy, degrade_reason)` for a concurrent cast panel."""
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
    is_isolated = is_isolated_track(track_cfg)
    allowed = _parse_allowed_workers(config)
    norm_me = str(me).strip().lower() if me and str(me).strip() else None
    if norm_me == "unknown":
        norm_me = None

    raw_effort = (
        str(effort).strip().lower()
        if (effort is not None and str(effort).strip())
        else str(scene.effort or "medium").strip().lower()
    )
    profile = _effort_to_profile(raw_effort)
    global_model = str(model).strip() if (model and str(model).strip()) else None
    agy_low_threshold = float((config.get("quota_policy") or {}).get("agy_low_threshold", 0.15))
    lens_pair = SCENE_DEFAULT_LENS_PAIRS.get(scene.id, DEFAULT_LENS_PAIR)
    now = time.time()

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
    prefer_hits = [w for w in scene.prefer if w in pool_set]
    rest_hits = [w for w in ordered_pool if w not in prefer_hits]
    scene_ordered_pool = prefer_hits + rest_hits

    def _default_model_for_worker(worker: str) -> str:
        if scene.models.get(worker):
            return scene.models[worker]
        return resolve_model_for_worker(worker, profile, None, config)

    def _resolve_member_cfg(
        worker: str,
        explicit_model: str | None = None,
        *,
        use_global_model: bool = True,
    ) -> tuple[str, str, str | None]:
        if explicit_model and str(explicit_model).strip():
            eff_model = str(explicit_model).strip()
        elif use_global_model and global_model:
            eff_model = global_model
        else:
            eff_model = _default_model_for_worker(worker)
        clamped_effort, _ = clamp_effort_for_model(raw_effort, eff_model, config)
        eff_effort = clamped_effort or raw_effort
        agy_pool = classify_agy_pool(eff_model) if worker == "antigravity" else None
        return eff_model, eff_effort, agy_pool

    def _make_member(
        worker: str,
        *,
        explicit_model: str | None = None,
        lens: str | None = None,
        track_override: bool = False,
        use_global_model: bool = True,
    ) -> CastPanelMember:
        eff_model, eff_effort, agy_pool = _resolve_member_cfg(
            worker, explicit_model, use_global_model=use_global_model
        )
        return CastPanelMember(
            slot="",
            worker=worker,
            model=eff_model,
            effort=eff_effort,
            lens=lens,
            track_override=track_override,
            agy_pool=agy_pool,
        )

    def _pick_ready_model_for_auto(worker: str, *, allow_global: bool) -> str | None:
        base_model = _default_model_for_worker(worker)
        candidate = base_model
        if allow_global and global_model:
            if _infer_model_family(worker, base_model) == _infer_model_family(worker, global_model):
                candidate = global_model
        if _is_panel_worker_ready(worker, candidate, quota, now, force):
            return candidate
        if worker == "antigravity":
            alt_candidate = _find_alt_agy_model(profile, classify_agy_pool(candidate), config)
            if alt_candidate and _is_panel_worker_ready(worker, alt_candidate, quota, now, force):
                return alt_candidate
        return None

    def _raise_no_worker_or_cooling() -> None:
        if scene_ordered_pool:
            first_w = scene_ordered_pool[0]
            cd_secs, cd_reason = _resolve_cooldown_for_agent(first_w, quota, now)
            alt_base = installed_list if is_isolated else ordered_pool
            alts = _collect_non_cooling_alternatives(
                first_w, scene_ordered_pool[1:], alt_base, quota, now, me=norm_me
            )
            raise CastError(
                _format_cooldown_error(first_w, max(1, cd_secs), cd_reason, alts),
                exit_code=1,
                alternatives=alts,
            )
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

    def _resolve_lenses_mode() -> tuple[list[CastPanelMember], str, str | None]:
        chosen: str | None = None
        chosen_model: str | None = None

        def _try_pick_lenses_worker(worker: str) -> str | None:
            cand_model, _, _ = _resolve_member_cfg(worker, None, use_global_model=True)
            if _is_panel_worker_ready(worker, cand_model, quota, now, force):
                return cand_model
            if worker == "antigravity" and not global_model:
                alt_cand = _find_alt_agy_model(profile, classify_agy_pool(cand_model), config)
                if alt_cand and _is_panel_worker_ready(worker, alt_cand, quota, now, force):
                    return alt_cand
            return None

        if norm_me and norm_me in pool_set:
            picked = _try_pick_lenses_worker(norm_me)
            if picked is not None:
                chosen = norm_me
                chosen_model = picked
        if chosen is None:
            for candidate in scene_ordered_pool:
                picked = _try_pick_lenses_worker(candidate)
                if picked is not None:
                    chosen = candidate
                    chosen_model = picked
                    break
        if chosen is None:
            _raise_no_worker_or_cooling()
            assert False  # unreachable
        members = [
            _make_member(chosen, explicit_model=chosen_model, lens=lens_pair[0]),
            _make_member(chosen, explicit_model=chosen_model, lens=lens_pair[1]),
        ]
        return _assign_unique_panel_slots(members), "lenses", None

    def _resolve_explicit_specs(
        specs: list[tuple[str, str | None, str | None]],
        strategy_name: str,
        *,
        preset_key: str | None = None,
    ) -> tuple[list[CastPanelMember], str, str | None]:
        distinct_workers: list[str] = []
        for w, _, _ in specs:
            if w not in distinct_workers:
                distinct_workers.append(w)
        if global_model and len(distinct_workers) > 1:
            raise CastError(
                t(
                    "cast.panel.error.global_model_heterogeneous",
                    workers=", ".join(distinct_workers),
                ),
                exit_code=2,
            )

        members: list[CastPanelMember] = []
        for worker, spec_model, spec_lens in specs:
            if worker not in registry:
                known = ", ".join(sorted(registry.keys()))
                raise CastError(
                    t("cast.error.unknown_worker", target=worker, known=known),
                    exit_code=2,
                )
            if strategy_name == "preset":
                violates_allowed = allowed is not None and worker not in allowed
                violates_isolated = is_isolated and worker not in track_preferred
                violates_isolated_only = (not is_isolated) and _is_isolated_only(
                    worker, registry, config
                )
                if violates_allowed or violates_isolated or violates_isolated_only:
                    raise CastError(
                        t(
                            "cast.panel.error.preset_worker_forbidden",
                            preset=preset_key or "",
                            worker=worker,
                            track=track_name,
                        ),
                        exit_code=2,
                    )
            if worker not in installed_set:
                entry = registry[worker]
                alts = _collect_non_cooling_alternatives(
                    worker, track_preferred, installed_list, quota, now, me=norm_me
                )
                login_hint = (
                    t("cast.error.worker_login_hint", login=entry.login) if entry.login else ""
                )
                alt_hint = (
                    t("cast.error.worker_alt_hint", alternatives=", ".join(alts)) if alts else ""
                )
                raise CastError(
                    t(
                        "cast.error.worker_not_installed",
                        target=worker,
                        login_hint=login_hint,
                        alt_hint=alt_hint,
                    ).strip(),
                    exit_code=1,
                    alternatives=alts,
                )
            eff_model, eff_effort, agy_pool = _resolve_member_cfg(worker, spec_model)
            if not _is_panel_worker_ready(worker, eff_model, quota, now, force):
                cd_secs, cd_reason = _resolve_cooldown_for_agent(worker, quota, now)
                alts = _collect_non_cooling_alternatives(
                    worker,
                    [w for w in scene.prefer if w in installed_set] + track_preferred,
                    installed_list,
                    quota,
                    now,
                    me=norm_me,
                )
                raise CastError(
                    _format_cooldown_error(worker, max(1, cd_secs), cd_reason, alts),
                    exit_code=1,
                    alternatives=alts,
                )
            track_override = (
                (worker not in track_preferred) if strategy_name == "explicit" else False
            )
            members.append(
                CastPanelMember(
                    slot="",
                    worker=worker,
                    model=eff_model,
                    effort=eff_effort,
                    lens=spec_lens,
                    track_override=track_override,
                    agy_pool=agy_pool,
                )
            )

        if (
            len(members) == 2
            and members[0].worker == members[1].worker
            and members[0].model == members[1].model
            and members[0].lens is None
            and members[1].lens is None
        ):
            members[0].lens = lens_pair[0]
            members[1].lens = lens_pair[1]

        return _assign_unique_panel_slots(members), strategy_name, None

    if panel_spec is None:
        raw_spec = "auto"
    else:
        raw_spec = str(panel_spec).strip()
        if not raw_spec:
            parse_panel_spec("")
    lower_spec = raw_spec.lower()

    if lower_spec == "lenses":
        return _resolve_lenses_mode()

    if lower_spec != "auto":
        return _resolve_explicit_specs(parse_panel_spec(raw_spec), "explicit")

    # `"auto"`: check configured `cast_panels` presets first.
    preset_hit = _lookup_cast_panel_preset(
        config, track_name, scene.id, is_isolated=is_isolated
    )
    if preset_hit is not None:
        preset_key, preset_val = preset_hit
        if isinstance(preset_val, str):
            trimmed = preset_val.strip()
            if trimmed.lower() == "lenses":
                return _resolve_lenses_mode()
            return _resolve_explicit_specs(
                parse_panel_spec(trimmed), "preset", preset_key=preset_key
            )
        if isinstance(preset_val, (list, tuple)):
            joined = ",".join(str(item).strip() for item in preset_val)
            return _resolve_explicit_specs(
                parse_panel_spec(joined), "preset", preset_key=preset_key
            )
        raise CastError(t("cast.panel.error.invalid_preset", preset=preset_key), exit_code=2)

    # Unmatched `"auto"`: three-tier automatic heterogeneity ladder.
    ready_workers: list[str] = []
    ready_models: dict[str, str] = {}
    for w in scene_ordered_pool:
        w_model = _pick_ready_model_for_auto(w, allow_global=True)
        if w_model is not None:
            ready_workers.append(w)
            ready_models[w] = w_model

    ordered_ready = [w for w in ready_workers if w != norm_me] + [
        w for w in ready_workers if w == norm_me
    ]
    if not ordered_ready:
        _raise_no_worker_or_cooling()

    # L1-a: Cross-model-family workers (>=2 different model families in track).
    first_w = ordered_ready[0]
    first_family = _infer_model_family(first_w, ready_models[first_w])
    for second_w in ordered_ready[1:]:
        second_family = _infer_model_family(second_w, ready_models[second_w])
        if second_family != first_family:
            members = [
                _make_member(first_w, explicit_model=ready_models[first_w]),
                _make_member(second_w, explicit_model=ready_models[second_w]),
            ]
            return _assign_unique_panel_slots(members), "cross_worker_family", None

    def _check_agy_pool_for_panel(pool: str) -> Any:
        if not force:
            return _agy_pool_ready(quota, pool, agy_low_threshold)
        group = quota.get_agy_group(pool)
        if group is None or group.min_remaining < agy_low_threshold:
            return None
        return group

    def _agy_pool_fail_reason(pool: str) -> str:
        if not force and is_in_cooldown(quota, "antigravity", pool, now=now):
            return t("cast.panel.degrade.alt_pool_cooling", pool=pool)
        if quota.get_agy_group(pool) is None:
            return t("cast.panel.degrade.alt_pool_unsampled", pool=pool)
        return t(
            "cast.panel.degrade.alt_pool_low",
            pool=pool,
            threshold=f"{agy_low_threshold:.0%}",
        )

    # L1-b: Same-tool Antigravity cross-quota-pool split.
    agy_degrade_reason: str | None = None
    if "antigravity" in ordered_ready:
        agy_primary_model = global_model if global_model else ready_models["antigravity"]
        agy_primary_pool = classify_agy_pool(agy_primary_model)
        alt_model = _find_alt_agy_model(profile, agy_primary_pool, config)
        if alt_model:
            alt_pool = classify_agy_pool(alt_model)
            primary_ready = _check_agy_pool_for_panel(agy_primary_pool)
            alt_ready = _check_agy_pool_for_panel(alt_pool)
            if primary_ready is not None and alt_ready is not None:
                members = [
                    _make_member("antigravity", explicit_model=agy_primary_model),
                    _make_member("antigravity", explicit_model=alt_model),
                ]
                return _assign_unique_panel_slots(members), "cross_model_pool", None
            failed_pool = alt_pool if alt_ready is None else agy_primary_pool
            agy_degrade_reason = _agy_pool_fail_reason(failed_pool)
        else:
            agy_degrade_reason = t("cast.panel.degrade.no_alt_pool_model")

    # L2: Cross-channel workers (>=2 different installed non-cooling workers in track).
    if len(ordered_ready) >= 2:
        w1, w2 = ordered_ready[0], ordered_ready[1]
        degrade_reason = agy_degrade_reason or t(
            "cast.panel.degrade.same_family_workers", w1=w1, w2=w2
        )
        members = [
            _make_member(w1, explicit_model=ready_models[w1]),
            _make_member(w2, explicit_model=ready_models[w2]),
        ]
        return _assign_unique_panel_slots(members), "cross_worker", degrade_reason

    # L3: Single-worker dual-lens blind run fallback.
    only_w = ordered_ready[0]
    only_model = (
        global_model
        if (global_model and _is_panel_worker_ready(only_w, global_model, quota, now, force))
        else ready_models[only_w]
    )
    degrade_reason = agy_degrade_reason or t(
        "cast.panel.degrade.single_worker", worker=only_w, track=track_name
    )
    members = [
        _make_member(only_w, explicit_model=only_model, lens=lens_pair[0]),
        _make_member(only_w, explicit_model=only_model, lens=lens_pair[1]),
    ]
    return _assign_unique_panel_slots(members), "dual_lens", degrade_reason


def run_cast_panel(
    scene_id: str,
    target: str,
    task_text_or_file: str | Path | None = None,
    *,
    panel_spec: str | None = "auto",
    me: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    diff_ref: str | bool | None = None,
    context_files: Sequence[str] | None = None,
    allow_dirty: bool = False,
    force: bool = False,
    timeout_seconds: int = 600,
    origin: str | None = None,
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Execute a concurrent read-only multi-seat cast panel."""
    del allow_dirty

    try:
        scene = get_scene(scene_id, home_override=home_override)
    except KeyError as exc:
        available = ", ".join(load_scenes(home_override=home_override).keys()) or t("cli.common.none")
        raise CastError(
            t("cast.error.unknown_scene", scene=scene_id, available=available),
            exit_code=2,
        ) from exc

    if scene.access == "sandbox":
        raise CastError(
            t("cast.error.sandbox_no_panel", scene=scene.id),
            exit_code=2,
        )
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
    members, strategy, degrade_reason = resolve_cast_panel(
        scene,
        track_name,
        panel_spec=panel_spec,
        me=effective_me,
        model=model,
        effort=effort,
        force=force,
        config=config,
        quota=quota,
        home_override=home_override,
    )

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

    ctx_files = [str(f) for f in (context_files or []) if str(f).strip()]
    add_dirs = list(read_dirs)
    for ext_dir in _collect_external_context_dirs(ctx_files, [primary_dir, *add_dirs]):
        if ext_dir not in add_dirs:
            add_dirs.append(ext_dir)

    first_task_line = ""
    for _line in (task_text or "").splitlines():
        _cleaned = re.sub(r"^[#>*`\-\s]+", "", _line).strip()
        if _cleaned:
            first_task_line = " ".join(_cleaned.split())
            break

    run_id = make_cast_run_id(scene.id)
    role_name = scene.id if scene.id in (config.get("roles") or {}) else None
    localized_scene_name = localized_scene_field(scene, "name")
    localized_after = localized_scene_field(scene, "after") or None

    task_specs: list[TaskSpec] = []
    routes: list[RouteDecision] = []
    seat_plans: list[tuple[CastPanelMember, str, str, RunContext]] = []

    for idx, member in enumerate(members, start=1):
        slot_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", member.slot).strip("-").lower()[:32] or f"s{idx}"
        task_id = f"{scene.id}-p{idx}-{slot_slug}"
        full_prompt = _compose_cast_prompt(
            scene_body=scene.first_prompt,
            task_text=task_text,
            context_files=ctx_files,
            collected_diff=collected_diff,
            lens=member.lens,
        )
        task_specs.append(
            TaskSpec(
                id=task_id,
                prompt=task_text,
                workspace=target,
                write_repos=[],
                read_repos=[r.name for r in ws_info.repos],
                worker=member.worker,
                model=member.model,
                track=track_name,
                role=role_name,
                isolation="direct",
                context_files=ctx_files,
                timeout_seconds=timeout_seconds,
                read_only=True,
                allow_fallback=False,
                effort=member.effort,
                allow_ask=False,
            )
        )
        reason_parts = [track_reason, f"cast-panel:{scene.id} ({strategy})"]
        if member.lens:
            reason_parts.append(f"lens:{member.lens}")
        if member.track_override:
            reason_parts.append(t("cast.route.track_override"))
        routes.append(
            RouteDecision(
                task_id=task_id,
                track=track_name,
                worker=member.worker,
                model=member.model,
                agy_pool=member.agy_pool,
                isolation="direct",
                reason=t("cast.route.reason_sep").join(reason_parts),
                workspace_path=ws_info.workspace_file or primary_dir,
                primary_repo=primary_dir,
                write_repos=[],
                read_repos=[r.name for r in ws_info.repos],
                role=role_name,
            )
        )
        first_to, idle_to = _watchdog_for(member.worker, config)
        seat_title = (
            f"{scene.id} [{member.slot}]: {first_task_line}"
            if first_task_line
            else f"{scene.id} [{member.slot}]"
        )
        run_ctx = RunContext(
            task_id=task_id,
            prompt=full_prompt,
            primary_dir=primary_dir,
            add_dirs=add_dirs,
            model=member.model,
            timeout_seconds=max(10, int(timeout_seconds)),
            read_only=True,
            enable_mcp=False,
            effort=member.effort,
            first_activity_timeout=first_to,
            idle_timeout=idle_to,
            system_prefix="",
            title=seat_title,
        )
        seat_plans.append((member, task_id, full_prompt, run_ctx))

    plan = PlanSpec(run_name=f"cast-panel-{scene.id}-{ws_info.alias}", tasks=task_specs)
    manifest = store.init_run(run_id, plan, routes, status="running", origin=effective_origin)
    manifest.mode = "cast"
    manifest.scene = scene.id
    manifest.round = 1
    manifest.track_override = any(m.track_override for m in members)
    manifest.after_guidance = localized_after
    store.save_manifest(manifest)

    started_ts = time.time()
    for member, task_id, full_prompt, _ in seat_plans:
        store.save_task_prompt(run_id, task_id, full_prompt)
        store.save_task_status(
            run_id,
            task_id,
            {
                "status": "running",
                "worker": member.worker,
                "model": member.model,
                "lens": member.lens,
                "slot": member.slot,
                "started_at": started_ts,
            },
        )

    snapshots = _capture_snapshots([primary_dir, *read_dirs])

    async def _run_seat(
        member: CastPanelMember,
        task_id: str,
        run_ctx: RunContext,
    ) -> tuple[ProcessResult | None, Exception | None]:
        tdir = store.task_dir(run_id, task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        try:
            runner = get_runner(member.worker, home_override=home_override)
            proc_res = await execute_process(
                runner,
                run_ctx,
                tdir / "events.jsonl",
                tdir / "stderr.log",
            )
            return proc_res, None
        except Exception as exc:
            return None, exc

    async def _exec_panel() -> list[tuple[ProcessResult | None, Exception | None]]:
        return list(
            await asyncio.gather(
                *[_run_seat(member, task_id, run_ctx) for member, task_id, _, run_ctx in seat_plans]
            )
        )

    t0 = time.monotonic()
    seat_outcomes = asyncio.run(_exec_panel())
    panel_duration = round(time.monotonic() - t0, 3)

    touched_files = _diff_snapshots(snapshots)
    read_only_violation = bool(touched_files)
    cooldown_minutes = int((config.get("quota_policy") or {}).get("cooldown_minutes", 30))

    member_outputs: list[dict[str, Any]] = []
    succeeded_count = 0
    failure_details: list[str] = []

    for (member, task_id, _, _), (proc_res, exec_exc) in zip(seat_plans, seat_outcomes):
        tdir = store.task_dir(run_id, task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        reply_path = tdir / "reply.md"

        if exec_exc is not None or proc_res is None:
            err_msg = str(exec_exc) if exec_exc is not None else "Worker execution failed"
            response_text = ""
            result = TaskResult(
                task_id=task_id,
                status="failed",
                worker=member.worker,
                model=member.model,
                exit_code=-1,
                duration_seconds=0.0,
                error=err_msg,
                touched_files=touched_files,
                read_only_violation=read_only_violation,
                effort=member.effort,
            )
        else:
            response_text = proc_res.response_text or ""
            seat_status = "failed" if proc_res.is_error else "completed"
            err_msg = (
                proc_res.error_message
                or proc_res.stall_reason
                or (f"{member.worker} exited with {proc_res.exit_code}" if seat_status == "failed" else None)
            )
            result = TaskResult(
                task_id=task_id,
                status=seat_status,
                worker=member.worker,
                model=member.model,
                session_id=proc_res.session_id,
                exit_code=proc_res.exit_code,
                duration_seconds=proc_res.duration_seconds,
                response_summary=response_text[:16000],
                rate_limited=proc_res.rate_limited,
                error=err_msg if seat_status == "failed" else None,
                usage=dict(proc_res.usage or {}),
                touched_files=touched_files,
                read_only_violation=read_only_violation,
                effort=member.effort,
            )

        reply_path.write_text(response_text, encoding="utf-8")
        manifest.results[task_id] = result
        store.save_task_summary(run_id, result)
        store.save_task_status(
            run_id,
            task_id,
            {
                "status": result.status,
                "worker": member.worker,
                "model": member.model,
                "lens": member.lens,
                "slot": member.slot,
                "duration_seconds": result.duration_seconds,
            },
        )
        store.save_task_diff(run_id, task_id, "")

        if result.status == "completed":
            succeeded_count += 1
        else:
            reason = result.error or f"{member.worker} exited with {result.exit_code}"
            failure_details.append(f"{member.slot}: {reason}")
            skip_cooldown = bool(proc_res is not None and proc_res.skip_cooldown)
            if not skip_cooldown:
                record_cooldown(
                    member.worker,
                    member.agy_pool,
                    cooldown_minutes,
                    reason[:200],
                    home_override=home_override,
                )

        member_outputs.append(
            {
                "slot": member.slot,
                "task_id": task_id,
                "worker": member.worker,
                "model": member.model,
                "effort": member.effort,
                "lens": member.lens,
                "track_override": member.track_override,
                "status": result.status,
                "duration_seconds": result.duration_seconds,
                "response": response_text,
                "response_summary": result.response_summary,
                "reply_path": str(reply_path),
                "error": result.error,
                "usage": result.usage,
            }
        )

    if succeeded_count == 0:
        manifest.status = "failed"
        store.save_manifest(manifest)
        raise CastError(
            t(
                "cast.panel.error.all_failed",
                run_id=run_id,
                details="; ".join(failure_details),
            ),
            exit_code=1,
        )

    panel_status = "completed" if succeeded_count == len(members) else "partial"
    manifest.status = panel_status
    store.save_manifest(manifest)

    return {
        "run_id": run_id,
        "mode": "cast",
        "panel": True,
        "scene": scene.id,
        "scene_name": localized_scene_name,
        "track": track_name,
        "strategy": strategy,
        "degrade_reason": degrade_reason,
        "status": panel_status,
        "duration_seconds": panel_duration,
        "members": member_outputs,
        "touched_files": touched_files,
        "read_only_violation": read_only_violation,
        "after_guidance": localized_after,
        "origin": effective_origin,
    }
