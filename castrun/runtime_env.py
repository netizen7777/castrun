"""Runtime release detection, source-checkout warnings, and home backups."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from . import platform_utils
from .config import get_backups_dir, get_home_dir
from .i18n import t

_LIVE_STATUSES = frozenset({"running", "queued", "pending"})


def is_runtime_release_path(package_dir: Path | None = None) -> bool:
    """True when the package directory sits under a `runtime/releases/` segment."""
    path = Path(__file__).resolve().parent if package_dir is None else Path(package_dir).expanduser().resolve()
    parts = tuple(part.lower() for part in path.parts)
    return any(parts[i] == "runtime" and parts[i + 1] == "releases" for i in range(len(parts) - 1))


def is_installed_package_path(package_dir: Path | None = None) -> bool:
    """True when the package directory sits under `site-packages` or `dist-packages`."""
    path = Path(__file__).resolve().parent if package_dir is None else Path(package_dir).expanduser().resolve()
    return any(part.lower() in {"site-packages", "dist-packages"} for part in path.parts)


def sanitize_child_python_env(
    env: Mapping[str, str],
    *,
    package_root: Path | None = None,
) -> dict[str, str]:
    """Strip dispatcher-injected PYTHONSAFEPATH and runtime PYTHONPATH entries from child envs."""
    cleaned = dict(env)
    cleaned.pop("PYTHONSAFEPATH", None)

    raw_pp = cleaned.get("PYTHONPATH")
    if not raw_pp:
        return cleaned

    root = (
        Path(__file__).resolve().parent.parent
        if package_root is None
        else Path(package_root).expanduser().resolve()
    )
    kept: list[str] = []
    for entry in raw_pp.split(os.pathsep):
        if not entry:
            continue
        try:
            resolved_entry = Path(entry).expanduser().resolve()
        except OSError:
            kept.append(entry)
            continue
        if resolved_entry == root or is_runtime_release_path(resolved_entry / "castrun"):
            continue
        kept.append(entry)

    if kept:
        cleaned["PYTHONPATH"] = os.pathsep.join(kept)
    else:
        cleaned.pop("PYTHONPATH", None)
    return cleaned


def augment_toolchain_path(
    raw_path: str | None,
    *,
    home: Path | str | None = None,
) -> str:
    """Append existing common developer toolchain bin dirs missing from *raw_path*."""
    resolved_home = Path(home).expanduser() if home is not None else Path.home()
    win = platform_utils.is_windows()
    if win:
        userprofile = os.environ.get("USERPROFILE")
        win_home = Path(userprofile).expanduser() if (home is None and userprofile) else resolved_home
        local_appdata = os.environ.get("LOCALAPPDATA")
        appdata = os.environ.get("APPDATA")
        candidates: tuple[Path, ...] = (
            (Path(local_appdata) if local_appdata else win_home / "AppData" / "Local") / "castrun" / "bin",
            win_home / ".local" / "bin",
            (Path(appdata) if appdata else win_home / "AppData" / "Roaming") / "npm",
            win_home / ".cargo" / "bin",
        )
    else:
        candidates = (
            resolved_home / ".local" / "bin",
            resolved_home / "sdk" / "go" / "bin",
            resolved_home / "go" / "bin",
            resolved_home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin",
            resolved_home / "Library" / "Application Support" / "fnm" / "aliases" / "default" / "bin",
            resolved_home / "Library" / "pnpm",
            resolved_home / ".cargo" / "bin",
            resolved_home / ".npm_prefix" / "bin",
            Path("/opt/homebrew/bin"),
            Path("/opt/homebrew/sbin"),
            Path("/usr/local/go/bin"),
            Path("/usr/local/bin"),
        )
    entries = [p for p in (raw_path or "").split(os.pathsep) if p]

    def _norm(entry: str) -> str:
        cleaned = entry.rstrip("/\\")
        return cleaned.lower() if win else cleaned

    seen_norm = {_norm(entry) for entry in entries}
    for cand in candidates:
        cand_str = str(cand)
        norm = _norm(cand_str)
        if norm in seen_norm:
            continue
        try:
            if cand.is_dir():
                entries.append(cand_str)
                seen_norm.add(norm)
        except OSError:
            continue
    return os.pathsep.join(entries)


def should_warn_source_prod_home(
    home_override: Path | str | None = None,
    *,
    package_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """True when a source checkout would read or write the default production home."""
    if home_override is not None:
        return False
    current = os.environ if env is None else env
    if current.get("CASTRUN_HOME"):
        return False
    if current.get("PYTEST_CURRENT_TEST"):
        return False
    if current.get("CASTRUN_SILENCE_DEV_WARN") == "1":
        return False
    if current.get("CASTRUN_WORKER") == "1" or current.get("CASTRUN_SUBAGENT") == "1":
        return False
    if is_runtime_release_path(package_dir) or is_installed_package_path(package_dir):
        return False
    return True


def maybe_warn_source_prod_home(
    home_override: Path | str | None = None,
    *,
    stream: Any = None,
    package_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Print a non-blocking localized warning. Returns True when a warning was printed."""
    if not should_warn_source_prod_home(home_override, package_dir=package_dir, env=env):
        return False
    print(t("runtime_env.source_prod_home_warning"), file=sys.stderr if stream is None else stream)
    return True


def _coerce_pid(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
    return None


def _pid_alive(pid: int) -> bool:
    return platform_utils.pid_alive(pid, kill_fn=os.kill)


def find_live_run_pids(home_override: Path | str | None = None) -> list[dict[str, Any]]:
    """Return live running/queued/pending runs under `<home>/runs`."""
    runs = get_home_dir(home_override) / "runs"
    if not runs.is_dir():
        return []
    found: list[dict[str, Any]] = []
    runs_resolved = runs.resolve()
    for manifest_path in sorted(runs.rglob("manifest.json")):
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or str(data.get("status") or "") not in _LIVE_STATUSES:
            continue
        pid = _coerce_pid(data.get("pid"))
        if pid is None or not _pid_alive(pid):
            continue
        try:
            rel = manifest_path.resolve().relative_to(runs_resolved)
        except ValueError:
            continue
        if len(rel.parts) < 2:
            continue
        bucket = rel.parts[:-2]
        manifest_origin = str(data.get("origin") or "").strip()
        if manifest_origin:
            origin = manifest_origin
        elif bucket:
            origin = bucket[0]
        else:
            origin = ""
        found.append(
            {
                "run_id": str(data.get("run_id") or rel.parts[-2]),
                "origin": origin,
                "pid": pid,
                "manifest_path": str(manifest_path.resolve()),
            }
        )
    return found


def _safe_reason(reason: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", reason.strip())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    return (cleaned or "manual")[:64]


def _relative_files(home: Path, include_runs_manifests: bool) -> list[Path]:
    home_resolved = home.resolve()
    selected: list[Path] = []
    config_path = home / "config.json"
    if config_path.is_file():
        selected.append(config_path)
    configs = home / "configs"
    if configs.is_dir():
        selected.extend(sorted(path for path in configs.glob("*.json") if path.is_file()))
    if include_runs_manifests:
        runs = home / "runs"
        if runs.is_dir():
            selected.extend(sorted(path for path in runs.rglob("manifest.json") if path.is_file()))
    relative: list[Path] = []
    for path in selected:
        try:
            rel = path.resolve().relative_to(home_resolved)
        except ValueError:
            continue
        if ".." in rel.parts:
            continue
        relative.append(rel)
    return relative


def _atomic_copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(src.read_bytes())
        os.replace(tmp, dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def create_home_backup(
    home_override: Path | str | None = None,
    *,
    reason: str = "manual",
    include_runs_manifests: bool = True,
) -> Path:
    """Snapshot config and run manifests into `<home>/backups/<stamp>-<reason>/`."""
    home = get_home_dir(home_override)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    safe = _safe_reason(reason)
    backups = get_backups_dir(home)
    backups.mkdir(parents=True, exist_ok=True)
    backup_dir = backups / f"{stamp}-{safe}"
    suffix = 2
    while backup_dir.exists():
        backup_dir = backups / f"{stamp}-{safe}-{suffix}"
        suffix += 1
    backup_dir.mkdir(parents=True, exist_ok=False)
    files = [rel.as_posix() for rel in _relative_files(home, include_runs_manifests)]
    for rel in files:
        _atomic_copy(home / rel, backup_dir / rel)
    payload = {
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reason": reason,
        "home_dir": str(home),
        "files": files,
    }
    (backup_dir / "backup.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return backup_dir


def _backup_relative(raw: str) -> Path:
    if not isinstance(raw, str) or not raw or raw.startswith(("/", "\\")):
        raise ValueError(f"unsafe backup path: {raw!r}")
    rel = Path(raw)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"unsafe backup path: {raw}")
    return rel


def restore_home_backup(
    backup_dir: Path | str,
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Restore files listed in backup.json into the target home."""
    backup = Path(backup_dir).expanduser().resolve()
    meta_path = backup / "backup.json"
    if not meta_path.is_file():
        raise ValueError(f"backup.json missing in {backup}")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid backup.json in {backup}") from exc
    if not isinstance(meta, dict):
        raise ValueError(f"backup.json must be an object in {backup}")
    files = meta.get("files")
    if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
        raise ValueError(f"backup.json files must be a list of relative paths in {backup}")

    home = get_home_dir(home_override)
    planned: list[tuple[Path, Path, str]] = []
    for raw in files:
        rel = _backup_relative(raw)
        src = (backup / rel).resolve()
        dest = (home / rel).resolve()
        if backup not in src.parents or not src.is_file():
            raise ValueError(f"backup file missing: {raw}")
        if home not in dest.parents and dest != home:
            raise ValueError(f"unsafe restore path: {raw}")
        planned.append((src, dest, rel.as_posix()))

    restored: list[str] = []
    for src, dest, rel_text in planned:
        _atomic_copy(src, dest)
        restored.append(rel_text)
    return {
        "restored_files": restored,
        "backup_dir": str(backup),
        "home_dir": str(home),
    }
