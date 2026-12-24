"""One-shot idempotent migration of legacy flat runs/ and plans/ into per-origin buckets."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .config import atomic_write_json, get_home_dir, get_plans_dir, get_runs_dir
from .i18n import t
from .origin import KNOWN_ORIGINS, normalize_origin
from .runtime_env import create_home_backup

_RUN_TOP_LEVEL_JSON_FILES = (
    "manifest.json",
    "plan.json",
    "routes.json",
    "notifications.json",
)
_PLAN_MARKER_FILES = ("plan-analyze.json", "plan-exec.json", "overview.md")


def _is_pid_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _read_json_file(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _read_runner_pid(run_dir: Path) -> int | None:
    path = run_dir / "runner.pid"
    if not path.is_file():
        return None
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _infer_run_origin(run_dir: Path, default_bucket: str) -> tuple[str, str]:
    """Infer target origin bucket for a legacy run directory.

    Precedence: manifest.json["origin"] -> notifications.json["origin"] -> default_bucket.
    """
    manifest = _read_json_file(run_dir / "manifest.json")
    if isinstance(manifest, dict):
        raw = manifest.get("origin")
        if raw is not None and str(raw).strip():
            return normalize_origin(str(raw), strict=False), "manifest"

    notif = _read_json_file(run_dir / "notifications.json")
    if isinstance(notif, dict):
        raw = notif.get("origin")
        if raw is not None and str(raw).strip():
            return normalize_origin(str(raw), strict=False), "notifications"

    return default_bucket, "default"


def _is_existing_plan_bucket(
    plan_child: Path,
    known_bucket_names: set[str],
) -> bool:
    """Return True if a direct child of plans/ is an origin bucket rather than a legacy ws_key."""
    name = plan_child.name
    if name in known_bucket_names:
        return True

    # Detect custom origin buckets created by prior migrations (plans/<origin>/<ws_key>/<slug>/plan-*.json)
    # when the bucket name is a valid origin slug and contains no direct plan markers at depth 1.
    if normalize_origin(name, strict=False) != name:
        return False

    try:
        children = [c for c in plan_child.iterdir() if c.is_dir()]
    except OSError:
        return False
    if not children:
        return False

    # Legacy <ws_key>/<YYYYMMDD>-<slug>/ has plan markers directly inside depth-1 children.
    for child in children:
        if any((child / marker).is_file() for marker in _PLAN_MARKER_FILES):
            return False

    # Bucket <origin>/<ws_key>/<YYYYMMDD>-<slug>/ has plan markers at depth 2.
    for ws_dir in children:
        try:
            for slug_dir in ws_dir.iterdir():
                if slug_dir.is_dir() and any(
                    (slug_dir / marker).is_file() for marker in _PLAN_MARKER_FILES
                ):
                    return True
        except OSError:
            continue
    return False


def _collect_run_reference_texts(run_dir: Path) -> str:
    """Collect text from plan.json, manifest.json, and optional notes files inside a run directory."""
    chunks: list[str] = []
    for name in ("plan.json", "manifest.json", "notes", "notes.md", "notes.txt", "notes.json"):
        path = run_dir / name
        if path.is_file():
            try:
                chunks.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return "\n".join(chunks)


def _text_references_prefix(text: str, prefix: str) -> bool:
    if not text or prefix not in text:
        return False
    pattern = re.compile(
        r"(?<![A-Za-z0-9_./-])" + re.escape(prefix) + r"(?=/|$|[^A-Za-z0-9_.-])"
    )
    return pattern.search(text) is not None


def _build_prefix_patterns(
    replacements: list[tuple[str, str]],
) -> list[tuple[str, re.Pattern[str], str]]:
    """Compile boundary-aware prefix replacement regexes ordered longest-prefix first."""
    dedup: dict[str, str] = {}
    for old_prefix, new_prefix in replacements:
        old_clean = old_prefix.rstrip("/")
        new_clean = new_prefix.rstrip("/")
        if old_clean and old_clean != new_clean:
            dedup[old_clean] = new_clean
    ordered = sorted(dedup.items(), key=lambda kv: len(kv[0]), reverse=True)
    compiled: list[tuple[str, re.Pattern[str], str]] = []
    for old_p, new_p in ordered:
        pat = re.compile(
            r"(?<![A-Za-z0-9_./-])" + re.escape(old_p) + r"(?=/|$|[^A-Za-z0-9_.-])"
        )
        compiled.append((old_p, pat, new_p))
    return compiled


def _rewrite_string_prefixes(
    text: str,
    compiled_patterns: list[tuple[str, re.Pattern[str], str]],
) -> tuple[str, bool]:
    updated = text
    changed = False
    for old_p, pat, new_p in compiled_patterns:
        if old_p not in updated:
            continue
        new_text, count = pat.subn(lambda _m, repl=new_p: repl, updated)
        if count > 0 and new_text != updated:
            updated = new_text
            changed = True
    return updated, changed


def _rewrite_json_strings(
    obj: Any,
    compiled_patterns: list[tuple[str, re.Pattern[str], str]],
) -> tuple[Any, bool]:
    """Recursively rewrite matching path prefixes inside JSON string values only."""
    if isinstance(obj, str):
        return _rewrite_string_prefixes(obj, compiled_patterns)
    if isinstance(obj, list):
        changed = False
        new_list: list[Any] = []
        for item in obj:
            new_item, item_changed = _rewrite_json_strings(item, compiled_patterns)
            if item_changed:
                changed = True
            new_list.append(new_item)
        return (new_list if changed else obj), changed
    if isinstance(obj, dict):
        changed = False
        new_dict: dict[Any, Any] = {}
        for k, v in obj.items():
            new_v, v_changed = _rewrite_json_strings(v, compiled_patterns)
            if v_changed:
                changed = True
            new_dict[k] = new_v
        return (new_dict if changed else obj), changed
    return obj, False


def _collect_run_json_targets(run_dir: Path) -> list[Path]:
    """Return JSON files inside a run directory eligible for path prefix rewriting."""
    targets: list[Path] = []
    for name in _RUN_TOP_LEVEL_JSON_FILES:
        p = run_dir / name
        if p.is_file():
            targets.append(p)
    tasks_dir = run_dir / "tasks"
    if tasks_dir.is_dir():
        for task_sub in sorted(tasks_dir.iterdir(), key=lambda p: p.name):
            if not task_sub.is_dir():
                continue
            for fname in ("summary.json", "status.json"):
                p = task_sub / fname
                if p.is_file():
                    targets.append(p)
    return targets


def _collect_plan_json_targets(plan_dir: Path) -> list[Path]:
    """Return JSON files inside a migrated plan directory eligible for path prefix rewriting."""
    if not plan_dir.is_dir():
        return []
    return sorted(p for p in plan_dir.rglob("*.json") if p.is_file())


def _process_json_files(
    json_files: list[Path],
    compiled_patterns: list[tuple[str, re.Pattern[str], str]],
    *,
    dry_run: bool,
    manifest_target_origin: str | None = None,
) -> tuple[list[str], bool]:
    """Rewrite matching JSON files atomically (or count changes when dry_run=True)."""
    rewritten: list[str] = []
    manifest_origin_filled = False

    for path in json_files:
        data = _read_json_file(path)
        if data is None:
            continue

        new_data, changed = _rewrite_json_strings(data, compiled_patterns)
        if (
            manifest_target_origin is not None
            and path.name == "manifest.json"
            and isinstance(new_data, dict)
            and not str(new_data.get("origin") or "").strip()
        ):
            new_data = dict(new_data)
            new_data["origin"] = manifest_target_origin
            changed = True
            manifest_origin_filled = True

        if changed:
            rewritten.append(str(path))
            if not dry_run:
                atomic_write_json(path, new_data)

    return rewritten, manifest_origin_filled


def _has_non_empty_worktrees(run_dir: Path) -> bool:
    wt_dir = run_dir / "worktrees"
    if not wt_dir.is_dir():
        return False
    try:
        return any(wt_dir.iterdir())
    except OSError:
        return False


def migrate_origins(
    home_override: Path | str | None = None,
    *,
    dry_run: bool = False,
    default_origin: str = "unknown",
    create_backup: bool = True,
) -> dict[str, Any]:
    """Migrate legacy flat runs/<run_id> and plans/<ws_key> into origin-scoped buckets."""
    home_dir = get_home_dir(home_override)
    default_bucket = normalize_origin(default_origin, strict=True)
    runs_root = get_runs_dir(home_override, origin=None)
    plans_root = get_plans_dir(home_override, origin=None)

    skipped: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    # 1. Discover existing buckets and legacy runs under <home>/runs/
    known_bucket_names: set[str] = set(KNOWN_ORIGINS)
    known_bucket_names.add(default_bucket)
    configs_dir = home_dir / "configs"
    if configs_dir.is_dir():
        for cfg_file in configs_dir.glob("*.json"):
            if cfg_file.is_file():
                stem = cfg_file.stem
                if normalize_origin(stem, strict=False) == stem:
                    known_bucket_names.add(stem)

    legacy_run_dirs: list[Path] = []
    existing_bucket_runs: list[tuple[str, Path]] = []

    if runs_root.is_dir():
        for entry in sorted(runs_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            if (entry / "manifest.json").is_file():
                legacy_run_dirs.append(entry)
            else:
                if normalize_origin(entry.name, strict=False) == entry.name:
                    known_bucket_names.add(entry.name)
                for sub in sorted(entry.iterdir(), key=lambda p: p.name):
                    if sub.is_dir() and (sub / "manifest.json").is_file():
                        existing_bucket_runs.append((normalize_origin(entry.name, strict=False), sub))

    # 2. Plan run migrations, checking live PIDs and target collisions
    planned_runs: list[dict[str, Any]] = []
    # Keep track of all runs (existing + legacy) for plan origin reverse-lookup
    run_ref_index: list[dict[str, Any]] = []
    for bucket_origin, rdir in existing_bucket_runs:
        try:
            mtime = (rdir / "manifest.json").stat().st_mtime
        except OSError:
            mtime = 0.0
        run_ref_index.append(
            {
                "run_id": rdir.name,
                "origin": bucket_origin,
                "text": _collect_run_reference_texts(rdir),
                "active": False,
                "mtime": mtime,
            }
        )

    for rdir in legacy_run_dirs:
        run_id = rdir.name
        target_origin, origin_source = _infer_run_origin(rdir, default_bucket)
        known_bucket_names.add(target_origin)
        dst = get_runs_dir(home_override, origin=target_origin) / run_id
        pid = _read_runner_pid(rdir)
        pid_alive = _is_pid_alive(pid)

        try:
            mtime = (rdir / "manifest.json").stat().st_mtime
        except OSError:
            mtime = 0.0
        run_ref_index.append(
            {
                "run_id": run_id,
                "origin": target_origin,
                "text": _collect_run_reference_texts(rdir),
                "active": pid_alive,
                "pid": pid,
                "mtime": mtime,
            }
        )

        if pid_alive:
            skipped.append(
                {
                    "kind": "run",
                    "id": run_id,
                    "src": str(rdir),
                    "dst": str(dst),
                    "target_origin": target_origin,
                    "reason": "active_runner_pid",
                    "pid": pid,
                    "message": t("migrate.skip.active_run", run_id=run_id, pid=pid),
                }
            )
            continue

        if dst.exists():
            msg = t("migrate.error.run_target_exists", dst=dst)
            skipped.append(
                {
                    "kind": "run",
                    "id": run_id,
                    "src": str(rdir),
                    "dst": str(dst),
                    "target_origin": target_origin,
                    "reason": "target_exists",
                    "message": msg,
                }
            )
            errors.append(
                {
                    "kind": "run",
                    "id": run_id,
                    "src": str(rdir),
                    "dst": str(dst),
                    "code": "target_exists",
                    "message": msg,
                }
            )
            continue

        planned_runs.append(
            {
                "run_id": run_id,
                "src": rdir,
                "dst": dst,
                "target_origin": target_origin,
                "origin_source": origin_source,
            }
        )

    # 3. Discover legacy plans under <home>/plans/ and infer target buckets via run cross-references
    legacy_plan_dirs: list[Path] = []
    if plans_root.is_dir():
        for entry in sorted(plans_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                # Keep regular files like PLANNER_RULES.md untouched
                continue
            if _is_existing_plan_bucket(entry, known_bucket_names):
                continue
            legacy_plan_dirs.append(entry)

    planned_plans: list[dict[str, Any]] = []
    default_home = (Path.home() / ".castrun").resolve()

    for pdir in legacy_plan_dirs:
        ws_key = pdir.name
        old_prefix = str(pdir)
        alt_prefixes = [old_prefix]
        if home_dir == default_home:
            alt_prefixes.append(f"~/.castrun/plans/{ws_key}")

        matched_refs: list[dict[str, Any]] = []
        active_refs: list[dict[str, Any]] = []
        for ref in run_ref_index:
            if any(_text_references_prefix(ref["text"], pref) for pref in alt_prefixes):
                matched_refs.append(ref)
                if ref.get("active"):
                    active_refs.append(ref)

        if matched_refs:
            non_unknown = [r for r in matched_refs if r["origin"] != "unknown"]
            candidates = non_unknown if non_unknown else matched_refs
            distinct_origins = sorted({r["origin"] for r in candidates})
            if len(distinct_origins) == 1:
                target_origin = distinct_origins[0]
            else:
                # Pick the origin with the most references, breaking ties by most recent mtime.
                scored: list[tuple[int, float, str]] = []
                for orig in distinct_origins:
                    orig_refs = [r for r in candidates if r["origin"] == orig]
                    scored.append((len(orig_refs), max(r["mtime"] for r in orig_refs), orig))
                scored.sort(reverse=True)
                target_origin = scored[0][2]
                warnings.append(
                    {
                        "kind": "multi_origin_plan_ref",
                        "id": ws_key,
                        "path": str(pdir),
                        "message": t(
                            "migrate.warning.multi_origin_plan",
                            ws_key=ws_key,
                            origins=", ".join(distinct_origins),
                            target_origin=target_origin,
                        ),
                    }
                )
            origin_source = "run_ref"
        else:
            target_origin = default_bucket
            origin_source = "default"

        dst = get_plans_dir(home_override, origin=target_origin) / ws_key

        if active_refs:
            act = active_refs[0]
            skipped.append(
                {
                    "kind": "plan",
                    "id": ws_key,
                    "src": str(pdir),
                    "dst": str(dst),
                    "target_origin": target_origin,
                    "reason": "active_runner_pid",
                    "pid": act.get("pid"),
                    "message": t(
                        "migrate.skip.active_plan_ref",
                        ws_key=ws_key,
                        run_id=act["run_id"],
                        pid=act.get("pid"),
                    ),
                }
            )
            continue

        if dst.exists():
            msg = t("migrate.error.plan_target_exists", dst=dst)
            skipped.append(
                {
                    "kind": "plan",
                    "id": ws_key,
                    "src": str(pdir),
                    "dst": str(dst),
                    "target_origin": target_origin,
                    "reason": "target_exists",
                    "message": msg,
                }
            )
            errors.append(
                {
                    "kind": "plan",
                    "id": ws_key,
                    "src": str(pdir),
                    "dst": str(dst),
                    "code": "target_exists",
                    "message": msg,
                }
            )
            continue

        planned_plans.append(
            {
                "ws_key": ws_key,
                "src": pdir,
                "dst": dst,
                "target_origin": target_origin,
                "origin_source": origin_source,
                "matched_runs": [r["run_id"] for r in matched_refs],
            }
        )

    # 4. Build path replacement map for migrating plans (only non-skipped plans)
    plan_replacements: list[tuple[str, str]] = [
        (str(item["src"]), str(item["dst"])) for item in planned_plans
    ]

    # Snapshot before any non-dry-run move so restore can put config and manifests back.
    backup_dir: Path | None = None
    if not dry_run and create_backup and home_dir.is_dir() and (planned_runs or planned_plans):
        backup_dir = create_home_backup(
            home_override,
            reason="migrate-origins",
            include_runs_manifests=True,
        )

    # 5. Execute (or simulate) run migrations
    run_reports: list[dict[str, Any]] = []
    total_json_to_rewrite = 0
    total_json_rewritten = 0

    for item in planned_runs:
        src: Path = item["src"]
        dst: Path = item["dst"]
        run_id: str = item["run_id"]
        target_origin: str = item["target_origin"]
        replacements = [(str(src), str(dst))] + plan_replacements
        compiled = _build_prefix_patterns(replacements)

        if dry_run:
            json_targets = _collect_run_json_targets(src)
            rewritten_files, origin_filled = _process_json_files(
                json_targets,
                compiled,
                dry_run=True,
                manifest_target_origin=target_origin,
            )
            total_json_to_rewrite += len(rewritten_files)
            if _has_non_empty_worktrees(src):
                warnings.append(
                    {
                        "kind": "worktrees_remaining",
                        "id": run_id,
                        "path": str(dst / "worktrees"),
                        "message": t("migrate.warning.worktrees_dry_run", run_id=run_id),
                    }
                )
            run_reports.append(
                {
                    "run_id": run_id,
                    "src": str(src),
                    "dst": str(dst),
                    "target_origin": target_origin,
                    "origin_source": item["origin_source"],
                    "json_files_to_rewrite": len(rewritten_files),
                    "rewritten_json_files": rewritten_files,
                    "manifest_origin_filled": origin_filled,
                    "moved": False,
                }
            )
            continue

        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))

        json_targets = _collect_run_json_targets(dst)
        rewritten_files, origin_filled = _process_json_files(
            json_targets,
            compiled,
            dry_run=False,
            manifest_target_origin=target_origin,
        )
        total_json_to_rewrite += len(rewritten_files)
        total_json_rewritten += len(rewritten_files)

        if _has_non_empty_worktrees(dst):
            warnings.append(
                {
                    "kind": "worktrees_remaining",
                    "id": run_id,
                    "path": str(dst / "worktrees"),
                    "message": t("migrate.warning.worktrees_moved", run_id=run_id),
                }
            )

        run_reports.append(
            {
                "run_id": run_id,
                "src": str(src),
                "dst": str(dst),
                "target_origin": target_origin,
                "origin_source": item["origin_source"],
                "json_files_to_rewrite": len(rewritten_files),
                "rewritten_json_files": rewritten_files,
                "manifest_origin_filled": origin_filled,
                "moved": True,
            }
        )

    # 6. Execute (or simulate) plan migrations
    plan_reports: list[dict[str, Any]] = []
    plan_compiled = _build_prefix_patterns(plan_replacements)

    for item in planned_plans:
        src = item["src"]
        dst = item["dst"]
        ws_key = item["ws_key"]
        target_origin = item["target_origin"]

        if dry_run:
            json_targets = _collect_plan_json_targets(src)
            rewritten_files, _ = _process_json_files(
                json_targets,
                plan_compiled,
                dry_run=True,
            )
            total_json_to_rewrite += len(rewritten_files)
            plan_reports.append(
                {
                    "ws_key": ws_key,
                    "src": str(src),
                    "dst": str(dst),
                    "target_origin": target_origin,
                    "origin_source": item["origin_source"],
                    "matched_runs": item["matched_runs"],
                    "json_files_to_rewrite": len(rewritten_files),
                    "rewritten_json_files": rewritten_files,
                    "moved": False,
                }
            )
            continue

        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))

        json_targets = _collect_plan_json_targets(dst)
        rewritten_files, _ = _process_json_files(
            json_targets,
            plan_compiled,
            dry_run=False,
        )
        total_json_to_rewrite += len(rewritten_files)
        total_json_rewritten += len(rewritten_files)

        plan_reports.append(
            {
                "ws_key": ws_key,
                "src": str(src),
                "dst": str(dst),
                "target_origin": target_origin,
                "origin_source": item["origin_source"],
                "matched_runs": item["matched_runs"],
                "json_files_to_rewrite": len(rewritten_files),
                "rewritten_json_files": rewritten_files,
                "moved": True,
            }
        )

    runs_migrated = sum(1 for r in run_reports if r["moved"])
    plans_migrated = sum(1 for p in plan_reports if p["moved"])

    return {
        "home_dir": str(home_dir),
        "dry_run": bool(dry_run),
        "default_origin": default_bucket,
        "backup_path": str(backup_dir) if backup_dir else None,
        "restore_hint": f"castrun restore-backup {backup_dir}" if backup_dir else None,
        "runs": run_reports,
        "plans": plan_reports,
        "skipped": skipped,
        "warnings": warnings,
        "errors": errors,
        "summary": {
            "runs_total": len(run_reports),
            "plans_total": len(plan_reports),
            "runs_migrated": runs_migrated,
            "plans_migrated": plans_migrated,
            "skipped": len(skipped),
            "warnings": len(warnings),
            "errors": len(errors),
            "json_files_to_rewrite": total_json_to_rewrite,
            "json_files_rewritten": total_json_rewritten,
        },
    }


def format_migration_report(report: dict[str, Any]) -> str:
    """Format a migrate_origins() report dict into a human-readable summary."""
    dry_run = bool(report.get("dry_run"))
    summary = report.get("summary") or {}
    mode_label = (
        t("migrate.report.mode_dry_run") if dry_run else t("migrate.report.mode_executed")
    )

    lines: list[str] = [
        t("migrate.report.title", mode=mode_label),
        t("migrate.report.home_dir", home_dir=report.get("home_dir", "")),
        t("migrate.report.default_origin", default_origin=report.get("default_origin", "unknown")),
    ]

    runs_total = int(summary.get("runs_total", 0))
    plans_total = int(summary.get("plans_total", 0))
    skipped_cnt = int(summary.get("skipped", 0))
    err_cnt = int(summary.get("errors", 0))
    warn_cnt = int(summary.get("warnings", 0))

    if dry_run:
        lines.append(
            t(
                "migrate.report.summary_dry_run",
                runs_total=runs_total,
                plans_total=plans_total,
                json_files=summary.get("json_files_to_rewrite", 0),
                skipped=skipped_cnt,
                warnings=warn_cnt,
                errors=err_cnt,
            )
        )
    else:
        lines.append(
            t(
                "migrate.report.summary_executed",
                runs_migrated=summary.get("runs_migrated", 0),
                plans_migrated=summary.get("plans_migrated", 0),
                json_files=summary.get("json_files_rewritten", 0),
                skipped=skipped_cnt,
                warnings=warn_cnt,
                errors=err_cnt,
            )
        )

    runs = report.get("runs") or []
    plans = report.get("plans") or []
    skipped = report.get("skipped") or []
    warnings = report.get("warnings") or []
    errors = report.get("errors") or []

    if not runs and not plans and not skipped and not errors:
        lines.append(t("migrate.report.nothing_to_migrate"))
        return "\n".join(lines)

    if runs:
        lines.append("\n#### Runs")
        for r in runs:
            verb = (
                t("migrate.report.verb_dry_run") if dry_run else t("migrate.report.verb_migrated")
            )
            lines.append(
                t(
                    "migrate.report.run_item",
                    verb=verb,
                    run_id=r["run_id"],
                    target_origin=r["target_origin"],
                    origin_source=r["origin_source"],
                    json_count=r["json_files_to_rewrite"],
                )
            )

    if plans:
        lines.append("\n#### Plans")
        for p in plans:
            verb = (
                t("migrate.report.verb_dry_run") if dry_run else t("migrate.report.verb_migrated")
            )
            lines.append(
                t(
                    "migrate.report.plan_item",
                    verb=verb,
                    ws_key=p["ws_key"],
                    target_origin=p["target_origin"],
                    origin_source=p["origin_source"],
                    json_count=p["json_files_to_rewrite"],
                )
            )

    if skipped:
        lines.append(t("migrate.report.heading_skipped"))
        for s in skipped:
            lines.append(f"- [{s.get('kind')}] `{s.get('id')}` ({s.get('reason')}): {s.get('message')}")

    if warnings:
        lines.append(t("migrate.report.heading_warnings"))
        for w in warnings:
            lines.append(f"- ⚠️ [{w.get('kind')}] `{w.get('id')}`: {w.get('message')}")

    if errors:
        lines.append(t("migrate.report.heading_errors"))
        for e in errors:
            lines.append(f"- ❌ [{e.get('kind')}] `{e.get('id')}` ({e.get('code')}): {e.get('message')}")

    return "\n".join(lines)
