"""One-stop read-only environment diagnostics (`castrun doctor`)."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__, platform_utils
from .config import (
    DEFAULT_CONFIG,
    get_config_path,
    get_home_dir,
    get_origin_config_path,
    get_runs_dir,
    load_config,
    load_repo_override,
    parse_jsonc,
)
from .i18n import t
from .installer import list_releases
from .models import WorkspaceInfo
from .monitor_config import get_monitor_config_path
from .overlay_hosts import get_overlay_diagnostics
from .platform_utils import probe_cow_support
from .quota import get_quota_snapshot, resolve_proxy_env
from .registry import discover_agents
from .security import get_writes_paused_state, is_repo_hooks_trusted, is_writes_paused
from .toolchain_probe import probe_repo_toolchains
from .workspace import resolve_target

SCHEMA_VERSION = 1
_GROUP_ORDER: tuple[str, ...] = (
    "runtime",
    "cow",
    "network",
    "config",
    "agents",
    "stack",
    "workspace",
)
_OPTIONAL_PACKAGES: tuple[str, ...] = ("mcp", "starlette", "uvicorn")
_PROXY_ENV_KEYS: tuple[str, ...] = (
    "ALL_PROXY",
    "all_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
)
_STATUS_BADGES: dict[str, str] = {
    "ok": "[OK]",
    "warn": "[WARN]",
    "fail": "[FAIL]",
}
_COMPONENT_MANIFESTS: tuple[str, ...] = (
    "ui/package.json",
    "ide-extension/package.json",
    "overlay/package.json",
    "codebuddy-plugin/.codebuddy-plugin/plugin.json",
)
_VERSION_NORM_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:[-.]?(?P<pre_label>alpha|a|beta|b|rc)(?:\.?(?P<pre_num>\d+))?)?$",
    re.IGNORECASE,
)
_PRE_LABEL_MAP: dict[str, str] = {
    "alpha": "a",
    "a": "a",
    "beta": "b",
    "b": "b",
    "rc": "rc",
}


def _normalize_version(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    match = _VERSION_NORM_RE.fullmatch(cleaned)
    if not match:
        return cleaned.lower()
    base = f"{match.group('major')}.{match.group('minor')}.{match.group('patch')}"
    pre_label = match.group("pre_label")
    if not pre_label:
        return base
    pep_label = _PRE_LABEL_MAP[pre_label.lower()]
    pre_num = match.group("pre_num")
    return f"{base}{pep_label}{int(pre_num) if pre_num is not None else 0}"


def _check_runtime_castrun() -> dict[str, Any]:
    install_dir = Path(__file__).resolve().parent
    repo_root = install_dir.parent
    mismatches: list[dict[str, str]] = []

    if (repo_root / "pyproject.toml").is_file():
        expected_norm = _normalize_version(__version__)
        for rel_path in _COMPONENT_MANIFESTS:
            manifest_path = repo_root / rel_path
            if not manifest_path.is_file():
                continue
            try:
                raw_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw_data, dict):
                continue
            raw_ver = raw_data.get("version")
            if not isinstance(raw_ver, str) or not raw_ver.strip():
                continue
            found_ver = raw_ver.strip()
            if _normalize_version(found_ver) != expected_norm:
                mismatches.append(
                    {
                        "component": rel_path,
                        "version": found_ver,
                        "expected": __version__,
                    }
                )

    details: dict[str, Any] = {
        "version": __version__,
        "install_dir": str(install_dir),
        "mismatches": mismatches,
    }
    if mismatches:
        detail_text = ", ".join(f"{m['component']}={m['version']}" for m in mismatches)
        return _make_check(
            "runtime.castrun",
            "runtime",
            "warn",
            t("doctor.runtime.castrun_mismatch", version=__version__, detail=detail_text),
            details=details,
        )
    return _make_check(
        "runtime.castrun",
        "runtime",
        "ok",
        t("doctor.runtime.castrun_ok", version=__version__),
        details=details,
    )


def _make_check(
    check_id: str,
    group: str,
    status: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    fix_hint: str | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "group": group,
        "status": status,
        "message": message,
        "details": details if details is not None else {},
        "fix_hint": fix_hint,
    }


def _existing_ancestor(path: Path) -> Path | None:
    cur = path
    while True:
        try:
            if cur.exists() and cur.is_dir():
                return cur
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent


def _redact_proxy_url(raw_url: str) -> str:
    text = raw_url.strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return "<configured>"
    if not parsed.scheme:
        return "<configured>"
    host = parsed.hostname or ""
    if not host:
        return f"{parsed.scheme}://<configured>"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{host}{port}"


def _check_runtime_python() -> dict[str, Any]:
    vi = sys.version_info
    version = f"{vi.major}.{vi.minor}.{vi.micro}"
    ok = (vi.major, vi.minor) >= (3, 11)
    details = {
        "version": version,
        "executable": sys.executable,
        "required": ">=3.11",
    }
    if ok:
        return _make_check(
            "runtime.python",
            "runtime",
            "ok",
            t("doctor.runtime.python_ok", version=version),
            details=details,
        )
    return _make_check(
        "runtime.python",
        "runtime",
        "fail",
        t("doctor.runtime.python_too_old", version=version),
        details=details,
        fix_hint=t("doctor.fix.python_upgrade"),
    )


def _check_runtime_git() -> dict[str, Any]:
    git_bin = shutil.which("git")
    if not git_bin:
        return _make_check(
            "runtime.git",
            "runtime",
            "fail",
            t("doctor.runtime.git_missing"),
            details={"available": False, "version": None, "path": None},
            fix_hint=t("doctor.fix.git_install"),
        )
    try:
        res = subprocess.run(
            [git_bin, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        res = None

    if res is None or res.returncode != 0:
        return _make_check(
            "runtime.git",
            "runtime",
            "fail",
            t("doctor.runtime.git_missing"),
            details={"available": False, "version": None, "path": git_bin},
            fix_hint=t("doctor.fix.git_install"),
        )

    version = (res.stdout or res.stderr or "").strip() or "git"
    return _make_check(
        "runtime.git",
        "runtime",
        "ok",
        t("doctor.runtime.git_ok", version=version),
        details={"available": True, "version": version, "path": git_bin},
    )


def _check_runtime_home(home_dir: Path) -> dict[str, Any]:
    exists = os.path.lexists(home_dir)
    if exists:
        if not home_dir.is_dir():
            return _make_check(
                "runtime.home",
                "runtime",
                "fail",
                t("doctor.runtime.home_not_dir", path=str(home_dir)),
                details={"path": str(home_dir), "exists": True, "readable": False, "writable": False},
                fix_hint=t("doctor.fix.home_permissions", path=str(home_dir)),
            )
        readable = os.access(home_dir, os.R_OK)
        writable = os.access(home_dir, os.W_OK)
        if readable:
            try:
                os.listdir(home_dir)
            except OSError:
                readable = False
        details = {
            "path": str(home_dir),
            "exists": True,
            "readable": readable,
            "writable": writable,
        }
        if readable and writable:
            return _make_check(
                "runtime.home",
                "runtime",
                "ok",
                t("doctor.runtime.home_ok", path=str(home_dir)),
                details=details,
            )
        return _make_check(
            "runtime.home",
            "runtime",
            "fail",
            t("doctor.runtime.home_unwritable", path=str(home_dir)),
            details=details,
            fix_hint=t("doctor.fix.home_permissions", path=str(home_dir)),
        )

    ancestor = _existing_ancestor(home_dir)
    ancestor_writable = bool(ancestor is not None and os.access(ancestor, os.W_OK))
    details = {
        "path": str(home_dir),
        "exists": False,
        "readable": False,
        "writable": ancestor_writable,
        "ancestor": str(ancestor) if ancestor is not None else None,
    }
    if ancestor_writable:
        return _make_check(
            "runtime.home",
            "runtime",
            "warn",
            t("doctor.runtime.home_missing_writable", path=str(home_dir)),
            details=details,
            fix_hint=t("doctor.fix.config_init"),
        )
    return _make_check(
        "runtime.home",
        "runtime",
        "fail",
        t(
            "doctor.runtime.home_missing_unwritable",
            path=str(home_dir),
            ancestor=str(ancestor) if ancestor is not None else str(home_dir.parent),
        ),
        details=details,
        fix_hint=t("doctor.fix.home_permissions", path=str(home_dir)),
    )


def _check_runtime_releases(home_dir: Path) -> dict[str, Any]:
    try:
        info = list_releases(home=home_dir)
    except Exception as exc:
        return _make_check(
            "runtime.releases",
            "runtime",
            "warn",
            str(exc),
            details={"current": None, "count": 0, "error": str(exc)},
        )

    releases = list(info.get("releases") or [])
    current = info.get("current")
    release_ids = [str(item.get("release_id") or "") for item in releases]
    details = {
        "current": current,
        "count": len(releases),
        "releases": release_ids,
    }
    if not releases:
        return _make_check(
            "runtime.releases",
            "runtime",
            "ok",
            t("doctor.runtime.releases_source_mode"),
            details={**details, "mode": "source_or_direct"},
        )
    if current and current in release_ids:
        return _make_check(
            "runtime.releases",
            "runtime",
            "ok",
            t("doctor.runtime.releases_active", current=current, count=len(releases)),
            details={**details, "mode": "immutable_runtime"},
        )
    return _make_check(
        "runtime.releases",
        "runtime",
        "warn",
        t("doctor.runtime.releases_missing_current", count=len(releases)),
        details={**details, "mode": "immutable_runtime"},
        fix_hint=t("doctor.fix.releases_rollback"),
    )


def _check_cow(
    src_dir: Path,
    runs_dir: Path,
) -> dict[str, Any]:
    probed_dst = _existing_ancestor(runs_dir) or runs_dir
    res = probe_cow_support(src_dir, probed_dst)
    details = {
        "supported": res.supported,
        "backend": res.backend,
        "same_device": res.same_device,
        "reason": res.reason,
        "src_dir": str(src_dir),
        "runs_dir": str(runs_dir),
        "probed_dst_dir": str(probed_dst),
    }
    if res.supported:
        return _make_check(
            "cow.support",
            "cow",
            "ok",
            t(
                "doctor.cow.supported",
                backend=res.backend,
                src=str(src_dir),
                runs=str(probed_dst),
            ),
            details=details,
        )
    if res.reason == "cross_volume":
        return _make_check(
            "cow.support",
            "cow",
            "warn",
            t("doctor.cow.cross_volume", src=str(src_dir), runs=str(probed_dst)),
            details=details,
            fix_hint=t("doctor.fix.cow_same_volume"),
        )
    return _make_check(
        "cow.support",
        "cow",
        "warn",
        t(
            "doctor.cow.unsupported",
            reason=res.reason or "unsupported",
            src=str(src_dir),
            runs=str(probed_dst),
        ),
        details=details,
        fix_hint=None,
    )


def _check_network() -> dict[str, Any]:
    env, pac_note = resolve_proxy_env()
    configured_vars: list[str] = []
    redacted_proxies: dict[str, str] = {}
    seen_upper: set[str] = set()
    for key in _PROXY_ENV_KEYS:
        val = (env.get(key) or "").strip()
        if not val:
            continue
        upper = key.upper()
        if upper not in seen_upper:
            seen_upper.add(upper)
            configured_vars.append(upper)
            redacted_proxies[upper] = _redact_proxy_url(val)

    no_proxy = str(env.get("NO_PROXY") or env.get("no_proxy") or "")
    if pac_note:
        return _make_check(
            "network.proxy",
            "network",
            "warn",
            t("doctor.network.pac_only", note=pac_note),
            details={
                "mode": "pac_only",
                "configured_vars": configured_vars,
                "proxies": redacted_proxies,
                "no_proxy": no_proxy,
                "pac_note": pac_note,
            },
            fix_hint=t("doctor.fix.pac_proxy"),
        )
    if configured_vars:
        return _make_check(
            "network.proxy",
            "network",
            "ok",
            t("doctor.network.proxy_configured", vars=", ".join(configured_vars)),
            details={
                "mode": "proxy",
                "configured_vars": configured_vars,
                "proxies": redacted_proxies,
                "no_proxy": no_proxy,
                "pac_note": None,
            },
        )
    return _make_check(
        "network.proxy",
        "network",
        "ok",
        t("doctor.network.direct"),
        details={
            "mode": "direct",
            "configured_vars": [],
            "proxies": {},
            "no_proxy": no_proxy,
            "pac_note": None,
        },
    )


def _check_configs(
    *,
    home_override: Path | str | None,
    origin: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    effective_config: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)

    cfg_path = get_config_path(home_override)
    if not cfg_path.exists():
        checks.append(
            _make_check(
                "config.main",
                "config",
                "warn",
                t("doctor.config.main_missing", path=str(cfg_path)),
                details={"path": str(cfg_path), "exists": False, "valid": None},
                fix_hint=t("doctor.fix.config_init"),
            )
        )
    else:
        main_valid = False
        try:
            raw_main = parse_jsonc(cfg_path.read_text(encoding="utf-8"))
            if not isinstance(raw_main, dict):
                raise ValueError("Top-level JSON must be an object")
            main_valid = True
        except Exception as exc:
            checks.append(
                _make_check(
                    "config.main",
                    "config",
                    "fail",
                    t("doctor.config.main_corrupt", path=str(cfg_path), error=str(exc)),
                    details={"path": str(cfg_path), "exists": True, "valid": False, "error": str(exc)},
                    fix_hint=t("doctor.fix.config_repair", path=str(cfg_path)),
                )
            )

        if main_valid:
            origin_err: tuple[Path, str] | None = None
            origin_clean = str(origin or "").strip()
            if origin_clean and origin_clean != "unknown":
                try:
                    origin_path = get_origin_config_path(origin_clean, home_override)
                    if origin_path.exists():
                        raw_origin = parse_jsonc(origin_path.read_text(encoding="utf-8"))
                        if not isinstance(raw_origin, dict):
                            raise ValueError("Top-level JSON must be an object")
                except Exception as exc:
                    origin_err = (
                        get_origin_config_path(origin_clean, home_override)
                        if "origin_path" not in locals()
                        else origin_path,
                        str(exc),
                    )

            if origin_err is not None:
                err_path, err_msg = origin_err
                checks.append(
                    _make_check(
                        "config.main",
                        "config",
                        "fail",
                        t("doctor.config.main_origin_corrupt", path=str(err_path), error=err_msg),
                        details={
                            "path": str(cfg_path),
                            "origin_path": str(err_path),
                            "exists": True,
                            "valid": False,
                            "error": err_msg,
                        },
                        fix_hint=t("doctor.fix.config_repair", path=str(err_path)),
                    )
                )
            else:
                try:
                    effective_config = load_config(
                        home_override=home_override,
                        origin=origin_clean if (origin_clean and origin_clean != "unknown") else None,
                    )
                except Exception:
                    effective_config = copy.deepcopy(DEFAULT_CONFIG)
                checks.append(
                    _make_check(
                        "config.main",
                        "config",
                        "ok",
                        t("doctor.config.main_ok", path=str(cfg_path)),
                        details={"path": str(cfg_path), "exists": True, "valid": True},
                    )
                )

    monitor_path = get_monitor_config_path(home_override)
    if not monitor_path.exists():
        checks.append(
            _make_check(
                "config.monitor",
                "config",
                "ok",
                t("doctor.config.monitor_default", path=str(monitor_path)),
                details={"path": str(monitor_path), "exists": False, "valid": None},
            )
        )
    else:
        try:
            raw_mon = parse_jsonc(monitor_path.read_text(encoding="utf-8"))
            if not isinstance(raw_mon, dict):
                raise ValueError("Top-level JSON must be an object")
            checks.append(
                _make_check(
                    "config.monitor",
                    "config",
                    "ok",
                    t("doctor.config.monitor_ok", path=str(monitor_path)),
                    details={"path": str(monitor_path), "exists": True, "valid": True},
                )
            )
        except Exception as exc:
            checks.append(
                _make_check(
                    "config.monitor",
                    "config",
                    "fail",
                    t("doctor.config.monitor_corrupt", path=str(monitor_path), error=str(exc)),
                    details={"path": str(monitor_path), "exists": True, "valid": False, "error": str(exc)},
                    fix_hint=t("doctor.fix.config_monitor_repair", path=str(monitor_path)),
                )
            )

    paused_state = get_writes_paused_state(home_override)
    paused = is_writes_paused(home_override)
    if paused:
        reason = str(paused_state.get("reason") or "").strip()
        msg = (
            t("doctor.config.pause_active_reason", reason=reason)
            if reason
            else t("doctor.config.pause_active")
        )
        checks.append(
            _make_check(
                "config.pause_writes",
                "config",
                "warn",
                msg,
                details={"paused": True, "reason": reason, "updated_at": paused_state.get("updated_at")},
                fix_hint=t("doctor.fix.unpause"),
            )
        )
    else:
        checks.append(
            _make_check(
                "config.pause_writes",
                "config",
                "ok",
                t("doctor.config.pause_inactive"),
                details={"paused": False, "reason": "", "updated_at": paused_state.get("updated_at")},
            )
        )

    return checks, effective_config


def _format_agy_groups_brief(groups: list[Any]) -> str:
    parts: list[str] = []
    for grp in groups:
        pct = f"{grp.min_remaining:.0%}"
        parts.append(f"{grp.name}: {pct}")
    return ", ".join(parts)


def _check_agents(
    *,
    config: dict[str, Any],
    home_override: Path | str | None,
    live: bool,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    if live:
        quota_snap = get_quota_snapshot(
            config,
            force_refresh=True,
            home_override=home_override,
            fetch=True,
        )
    else:
        quota_snap = get_quota_snapshot(
            config,
            home_override=home_override,
            fetch=False,
        )

    agents = discover_agents(
        home_override=home_override,
        config=config,
        quota=quota_snap,
    )
    installed = [a for a in agents if a.get("installed")]
    installed_ids = [str(a["id"]) for a in installed]
    missing_ids = [str(a["id"]) for a in agents if not a.get("installed")]

    if not installed:
        checks.append(
            _make_check(
                "agents.installed",
                "agents",
                "fail",
                t("doctor.agents.installed_none", total=len(agents)),
                details={"installed": [], "missing": missing_ids, "total": len(agents)},
                fix_hint=t("doctor.fix.install_agent"),
            )
        )
    else:
        checks.append(
            _make_check(
                "agents.installed",
                "agents",
                "ok",
                t(
                    "doctor.agents.installed_ok",
                    count=len(installed),
                    total=len(agents),
                    agents=", ".join(installed_ids),
                ),
                details={"installed": installed_ids, "missing": missing_ids, "total": len(agents)},
            )
        )

    cooling = [a for a in agents if int(a.get("cooldown_remaining_seconds") or 0) > 0]
    if cooling:
        cooling_items: list[str] = []
        cooling_details: list[dict[str, Any]] = []
        for item in cooling:
            wid = str(item["id"])
            secs = int(item.get("cooldown_remaining_seconds") or 0)
            reason = item.get("cooldown_reason")
            cooling_items.append(f"{wid} ({secs}s)" if not reason else f"{wid} ({secs}s: {reason})")
            cooling_details.append({"id": wid, "remaining_seconds": secs, "reason": reason})
        checks.append(
            _make_check(
                "agents.cooldowns",
                "agents",
                "warn",
                t("doctor.agents.cooldowns_active", items=", ".join(cooling_items)),
                details={"cooling": cooling_details},
                fix_hint=t("doctor.fix.quota_clear"),
            )
        )
    else:
        checks.append(
            _make_check(
                "agents.cooldowns",
                "agents",
                "ok",
                t("doctor.agents.cooldowns_none"),
                details={"cooling": []},
            )
        )

    quota_details: dict[str, Any] = {
        "live": live,
        "cursor_level": quota_snap.cursor_level,
        "fetched_at": quota_snap.fetched_at,
        "agy_error": quota_snap.agy_error,
        "agy_groups": [
            {"name": g.name, "min_remaining": g.min_remaining}
            for g in (quota_snap.agy_groups or [])
        ],
    }
    if live:
        if quota_snap.agy_error:
            err_lower = quota_snap.agy_error.lower()
            hint_key = (
                "doctor.fix.quota_login"
                if ("not logged in" in err_lower or "未登录" in quota_snap.agy_error or "login" in err_lower)
                else "doctor.fix.quota_refresh"
            )
            checks.append(
                _make_check(
                    "agents.quota",
                    "agents",
                    "warn",
                    t("doctor.agents.quota_live_error", error=quota_snap.agy_error),
                    details=quota_details,
                    fix_hint=t(hint_key),
                )
            )
        elif quota_snap.agy_groups:
            summary = _format_agy_groups_brief(quota_snap.agy_groups)
            checks.append(
                _make_check(
                    "agents.quota",
                    "agents",
                    "ok",
                    t("doctor.agents.quota_live_ok", summary=summary),
                    details=quota_details,
                )
            )
        else:
            checks.append(
                _make_check(
                    "agents.quota",
                    "agents",
                    "warn",
                    t("doctor.agents.quota_live_empty"),
                    details=quota_details,
                    fix_hint=t("doctor.fix.quota_refresh"),
                )
            )
    else:
        if quota_snap.agy_groups:
            summary = _format_agy_groups_brief(quota_snap.agy_groups)
            checks.append(
                _make_check(
                    "agents.quota",
                    "agents",
                    "ok",
                    t("doctor.agents.quota_cached_ok", summary=summary),
                    details=quota_details,
                )
            )
        elif quota_snap.agy_error:
            checks.append(
                _make_check(
                    "agents.quota",
                    "agents",
                    "ok",
                    t("doctor.agents.quota_cached_error", error=quota_snap.agy_error),
                    details=quota_details,
                )
            )
        else:
            checks.append(
                _make_check(
                    "agents.quota",
                    "agents",
                    "ok",
                    t("doctor.agents.quota_unsampled"),
                    details=quota_details,
                )
            )

    return checks


def _check_stack(home_override: Path | str | None) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    # 1. Optional dependencies
    pkg_status: dict[str, bool] = {}
    for pkg in _OPTIONAL_PACKAGES:
        try:
            pkg_status[pkg] = importlib.util.find_spec(pkg) is not None
        except (ImportError, ValueError):
            pkg_status[pkg] = False
    missing_pkgs = [pkg for pkg, present in pkg_status.items() if not present]
    if missing_pkgs:
        checks.append(
            _make_check(
                "stack.optional_deps",
                "stack",
                "warn",
                t("doctor.stack.optional_deps_missing", missing=", ".join(missing_pkgs)),
                details={"packages": pkg_status, "missing": missing_pkgs},
                fix_hint=t("doctor.fix.optional_deps"),
            )
        )
    else:
        checks.append(
            _make_check(
                "stack.optional_deps",
                "stack",
                "ok",
                t("doctor.stack.optional_deps_ok", packages=", ".join(_OPTIONAL_PACKAGES)),
                details={"packages": pkg_status, "missing": []},
            )
        )

    # 2. Skills sync health (~/.agents/skills/castrun and existing client links)
    user_home = Path.home()
    canonical_dir = user_home / ".agents" / "skills" / "castrun"
    canonical_lexists = os.path.lexists(canonical_dir)
    canonical_exists = canonical_dir.exists() and canonical_dir.is_dir()
    has_skill_md = canonical_exists and (canonical_dir / "SKILL.md").is_file()

    client_skill_paths = (
        user_home / ".cursor" / "skills" / "castrun",
        user_home / ".claude" / "skills" / "castrun",
        user_home / ".codex" / "skills" / "castrun",
        user_home / ".codebuddy" / "skills" / "castrun",
        user_home / ".gemini" / "config" / "plugins" / "castrun" / "skills" / "castrun",
    )
    broken_links: list[str] = []
    if canonical_lexists and not canonical_exists:
        broken_links.append(str(canonical_dir))
    for target in client_skill_paths:
        if os.path.lexists(target) and not target.exists():
            broken_links.append(str(target))

    skills_details = {
        "canonical_path": str(canonical_dir),
        "exists": canonical_exists,
        "has_skill_md": has_skill_md,
        "broken_links": broken_links,
    }
    if not canonical_lexists:
        checks.append(
            _make_check(
                "stack.skills",
                "stack",
                "warn",
                t("doctor.stack.skills_missing", path=str(canonical_dir)),
                details=skills_details,
                fix_hint=t("doctor.fix.sync_skills"),
            )
        )
    elif broken_links or not has_skill_md:
        broken_str = ", ".join(broken_links) if broken_links else str(canonical_dir / "SKILL.md")
        checks.append(
            _make_check(
                "stack.skills",
                "stack",
                "warn",
                t("doctor.stack.skills_broken", path=str(canonical_dir), broken=broken_str),
                details=skills_details,
                fix_hint=t("doctor.fix.sync_skills"),
            )
        )
    else:
        checks.append(
            _make_check(
                "stack.skills",
                "stack",
                "ok",
                t("doctor.stack.skills_ok", path=str(canonical_dir)),
                details=skills_details,
            )
        )

    # 3. Overlay daemon status (optional component; never fails doctor)
    try:
        overlay = get_overlay_diagnostics(home_override=home_override)
    except Exception as exc:
        checks.append(
            _make_check(
                "stack.overlay",
                "stack",
                "warn",
                str(exc),
                details={"error": str(exc)},
            )
        )
        return checks

    daemon = overlay.get("daemon") or {}
    running = bool(daemon.get("running"))
    capsule_enabled = bool(overlay.get("capsule_enabled", True))
    admin_port = overlay.get("admin_port", 28891)
    mounted = list(daemon.get("mounted_hosts") or [])
    hosts = list(overlay.get("hosts") or [])
    stale_hosts = [str(h.get("host")) for h in hosts if h.get("status") == "stale_port"]
    ready_hosts = [str(h.get("host")) for h in hosts if h.get("status") == "connected"]

    overlay_details = {
        "capsule_enabled": capsule_enabled,
        "admin_port": admin_port,
        "running": running,
        "pid": daemon.get("pid"),
        "mounted_hosts": mounted,
        "stale_hosts": stale_hosts,
        "ready_hosts": ready_hosts,
    }
    if running:
        mounted_str = ", ".join(mounted) if mounted else "-"
        checks.append(
            _make_check(
                "stack.overlay",
                "stack",
                "ok",
                t(
                    "doctor.stack.overlay_running",
                    pid=daemon.get("pid"),
                    port=admin_port,
                    mounted=mounted_str,
                ),
                details=overlay_details,
            )
        )
    elif not capsule_enabled:
        checks.append(
            _make_check(
                "stack.overlay",
                "stack",
                "ok",
                t("doctor.stack.overlay_disabled"),
                details=overlay_details,
            )
        )
    elif stale_hosts:
        checks.append(
            _make_check(
                "stack.overlay",
                "stack",
                "warn",
                t("doctor.stack.overlay_stale", hosts=", ".join(stale_hosts)),
                details=overlay_details,
                fix_hint=t("doctor.fix.overlay_start"),
            )
        )
    elif ready_hosts:
        checks.append(
            _make_check(
                "stack.overlay",
                "stack",
                "warn",
                t("doctor.stack.overlay_waiting", hosts=", ".join(ready_hosts)),
                details=overlay_details,
                fix_hint=t("doctor.fix.overlay_start"),
            )
        )
    else:
        checks.append(
            _make_check(
                "stack.overlay",
                "stack",
                "ok",
                t("doctor.stack.overlay_idle", port=admin_port),
                details=overlay_details,
            )
        )

    return checks


def _summarize_repo_toolchain(probe: dict[str, Any]) -> tuple[str, bool]:
    """Return (short_summary, has_warning) for a single probe_repo_toolchains() output."""
    pkgs = [p for p in (probe.get("packages") or []) if isinstance(p, dict)]
    if not pkgs:
        return "", False
    has_warn = False
    tags: list[str] = []
    for pkg in pkgs:
        py = pkg.get("python")
        if isinstance(py, dict):
            if py.get("has_venv"):
                py_tag = "python(venv)"
            elif py.get("recommended_python"):
                py_tag = f"python({py['recommended_python']})"
            else:
                py_tag = "python(missing)"
                has_warn = True
            if not py.get("pytest_available"):
                has_warn = True
                py_tag += "[no-pytest]"
            tags.append(py_tag)
        node = pkg.get("node")
        if isinstance(node, dict):
            pm = str(node.get("package_manager") or "npm")
            tags.append(f"node({pm})")
        go = pkg.get("go")
        if isinstance(go, dict):
            if go.get("available"):
                tags.append("go")
            else:
                tags.append("go(missing)")
                has_warn = True
        rust = pkg.get("rust")
        if isinstance(rust, dict):
            if rust.get("available"):
                tags.append("rust")
            else:
                tags.append("rust(missing)")
                has_warn = True

    dedup_tags = list(dict.fromkeys(tags))
    repo_name = str(probe.get("repo_name") or "repo")
    return f"{repo_name}: {', '.join(dedup_tags)}", has_warn


def _check_workspace(
    ws_info: WorkspaceInfo | None,
    workspace_arg: str,
    resolve_error: str | None,
    home_override: Path | str | None,
) -> list[dict[str, Any]]:
    if ws_info is None:
        return [
            _make_check(
                "workspace.resolve",
                "workspace",
                "fail",
                t(
                    "doctor.workspace.resolve_failed",
                    workspace=workspace_arg,
                    error=resolve_error or "unknown error",
                ),
                details={"workspace": workspace_arg, "error": resolve_error},
                fix_hint=t("doctor.fix.workspace_check", workspace=workspace_arg),
            )
        ]

    checks: list[dict[str, Any]] = []
    repos = list(ws_info.repos)

    # 1. Git status across workspace repos
    missing_dirs: list[str] = []
    non_git: list[str] = []
    dirty_repos: list[str] = []
    repo_git_details: list[dict[str, Any]] = []
    for repo in repos:
        repo_path = Path(repo.path)
        exists = repo_path.exists()
        repo_git_details.append(
            {
                "name": repo.name,
                "path": repo.path,
                "exists": exists,
                "is_git": repo.is_git,
                "branch": repo.branch,
                "dirty": repo.dirty,
            }
        )
        if not exists:
            missing_dirs.append(repo.name)
        elif not repo.is_git:
            non_git.append(repo.name)
        elif repo.dirty:
            dirty_repos.append(f"{repo.name}({repo.branch or 'HEAD'})")

    if missing_dirs:
        checks.append(
            _make_check(
                "workspace.git",
                "workspace",
                "fail",
                t("doctor.workspace.git_missing_dir", repos=", ".join(missing_dirs)),
                details={"alias": ws_info.alias, "repos": repo_git_details},
                fix_hint=t("doctor.fix.workspace_check", workspace=workspace_arg),
            )
        )
    elif non_git or dirty_repos:
        parts: list[str] = []
        if non_git:
            parts.append(f"non-git: {', '.join(non_git)}")
        if dirty_repos:
            parts.append(f"dirty: {', '.join(dirty_repos)}")
        checks.append(
            _make_check(
                "workspace.git",
                "workspace",
                "warn",
                t("doctor.workspace.git_issues", details="; ".join(parts)),
                details={"alias": ws_info.alias, "repos": repo_git_details},
            )
        )
    else:
        clean_desc = ", ".join(f"{r.name}({r.branch or 'HEAD'})" for r in repos) or "-"
        checks.append(
            _make_check(
                "workspace.git",
                "workspace",
                "ok",
                t("doctor.workspace.git_clean", count=len(repos), repos=clean_desc),
                details={"alias": ws_info.alias, "repos": repo_git_details},
            )
        )

    # 2. Toolchains across existing repos
    probes: list[dict[str, Any]] = []
    summaries: list[str] = []
    toolchain_warn = False
    for repo in repos:
        if not Path(repo.path).is_dir():
            continue
        probe = probe_repo_toolchains(repo.path)
        probes.append(probe)
        summary, has_warn = _summarize_repo_toolchain(probe)
        if summary:
            summaries.append(summary)
        if has_warn:
            toolchain_warn = True

    if not summaries:
        checks.append(
            _make_check(
                "workspace.toolchains",
                "workspace",
                "ok",
                t("doctor.workspace.toolchains_empty", count=len(probes)),
                details={"repos": probes},
            )
        )
    elif toolchain_warn:
        checks.append(
            _make_check(
                "workspace.toolchains",
                "workspace",
                "warn",
                t("doctor.workspace.toolchains_warn", summary="; ".join(summaries)),
                details={"repos": probes},
            )
        )
    else:
        checks.append(
            _make_check(
                "workspace.toolchains",
                "workspace",
                "ok",
                t("doctor.workspace.toolchains_ok", summary="; ".join(summaries)),
                details={"repos": probes},
            )
        )

    # 3. Repo .castrun.json validity and setup_cmd / verify_cmd hook trust
    corrupt_configs: list[dict[str, str]] = []
    untrusted_hooks: list[dict[str, Any]] = []
    valid_configs = 0
    repo_cfg_details: list[dict[str, Any]] = []

    for repo in repos:
        repo_path = Path(repo.path)
        cfg_file = repo_path / ".castrun.json"
        if not os.path.lexists(cfg_file):
            repo_cfg_details.append({"repo": repo.name, "exists": False})
            continue
        try:
            override = load_repo_override(repo_path)
        except Exception as exc:
            corrupt_configs.append({"repo": repo.name, "path": str(cfg_file), "error": str(exc)})
            repo_cfg_details.append(
                {"repo": repo.name, "exists": True, "valid": False, "error": str(exc)}
            )
            continue

        valid_configs += 1
        hooks_defined = [
            key for key in ("setup_cmd", "verify_cmd") if bool(override.get(key))
        ]
        trusted: bool | None = None
        if hooks_defined:
            trusted = is_repo_hooks_trusted(repo_path, home_override=home_override)
            if not trusted:
                untrusted_hooks.append({"repo": repo.name, "hooks": hooks_defined})
        repo_cfg_details.append(
            {
                "repo": repo.name,
                "exists": True,
                "valid": True,
                "hooks": hooks_defined,
                "trusted": trusted,
            }
        )

    if corrupt_configs:
        err_desc = "; ".join(f"{c['repo']}: {c['error']}" for c in corrupt_configs)
        paths_desc = ", ".join(c["path"] for c in corrupt_configs)
        checks.append(
            _make_check(
                "workspace.repo_config",
                "workspace",
                "fail",
                t("doctor.workspace.repo_config_corrupt", details=err_desc),
                details={"repos": repo_cfg_details},
                fix_hint=t("doctor.fix.repo_config_repair", paths=paths_desc),
            )
        )
    elif untrusted_hooks:
        desc = ", ".join(f"{u['repo']}({', '.join(u['hooks'])})" for u in untrusted_hooks)
        checks.append(
            _make_check(
                "workspace.repo_config",
                "workspace",
                "warn",
                t("doctor.workspace.repo_config_untrusted", repos=desc),
                details={"repos": repo_cfg_details},
                fix_hint=t("doctor.fix.repo_hooks_trust"),
            )
        )
    elif valid_configs == 0:
        checks.append(
            _make_check(
                "workspace.repo_config",
                "workspace",
                "ok",
                t("doctor.workspace.repo_config_none", count=len(repos)),
                details={"repos": repo_cfg_details},
            )
        )
    else:
        checks.append(
            _make_check(
                "workspace.repo_config",
                "workspace",
                "ok",
                t("doctor.workspace.repo_config_ok", count=valid_configs),
                details={"repos": repo_cfg_details},
            )
        )

    return checks


def run_doctor(
    *,
    workspace: str | None = None,
    live: bool = False,
    origin: str | None = None,
    home_override: Path | str | None = None,
    cwd: Path | str | None = None,
) -> dict[str, Any]:
    """Run read-only environment diagnostics across 6 core groups (+ optional workspace group)."""
    home_dir = get_home_dir(home_override)
    origin_clean = str(origin or "").strip()
    effective_origin = origin_clean if (origin_clean and origin_clean != "unknown") else None

    # Config checks run early internally so workspace/agents share the parsed effective config,
    # while report check ordering stays deterministic by group.
    config_checks, effective_config = _check_configs(
        home_override=home_override,
        origin=effective_origin,
    )

    ws_info: WorkspaceInfo | None = None
    ws_error: str | None = None
    if workspace is not None:
        try:
            ws_info = resolve_target(workspace, effective_config)
        except Exception as exc:
            ws_error = str(exc)

    # Resolve CoW source directory: first existing repo in target workspace, else cwd
    cow_src: Path | None = None
    if ws_info is not None:
        for repo in ws_info.repos:
            cand = Path(repo.path)
            if cand.exists():
                cow_src = cand.resolve()
                break
    if cow_src is None:
        cow_src = Path(cwd).expanduser().resolve() if cwd is not None else Path.cwd().resolve()

    runs_dir = get_runs_dir(home_override, origin=effective_origin)

    checks: list[dict[str, Any]] = []
    # 1. runtime
    checks.append(_check_runtime_castrun())
    checks.append(_check_runtime_python())
    checks.append(_check_runtime_git())
    checks.append(_check_runtime_home(home_dir))
    checks.append(_check_runtime_releases(home_dir))
    # 2. cow
    checks.append(_check_cow(cow_src, runs_dir))
    # 3. network
    checks.append(_check_network())
    # 4. config
    checks.extend(config_checks)
    # 5. agents
    checks.extend(
        _check_agents(
            config=effective_config,
            home_override=home_override,
            live=bool(live),
        )
    )
    # 6. stack
    checks.extend(_check_stack(home_override=home_override))
    # 7. workspace (optional)
    if workspace is not None:
        checks.extend(
            _check_workspace(
                ws_info=ws_info,
                workspace_arg=workspace,
                resolve_error=ws_error,
                home_override=home_override,
            )
        )

    summary = {"ok": 0, "warn": 0, "fail": 0}
    for item in checks:
        st = str(item.get("status") or "fail")
        if st in summary:
            summary[st] += 1

    return {
        "schema_version": SCHEMA_VERSION,
        "castrun_version": __version__,
        "ok": summary["fail"] == 0,
        "live": bool(live),
        "summary": summary,
        "checks": checks,
    }


def format_doctor_report(report: dict[str, Any]) -> str:
    """Format a run_doctor() report into a grouped, cp1252-safe text summary."""
    version = str(report.get("castrun_version") or __version__)
    mode = t("doctor.report.mode_live") if report.get("live") else t("doctor.report.mode_fast")
    summary = report.get("summary") or {}
    ok_cnt = int(summary.get("ok", 0))
    warn_cnt = int(summary.get("warn", 0))
    fail_cnt = int(summary.get("fail", 0))
    overall = t("doctor.report.overall_ok") if report.get("ok") else t("doctor.report.overall_fail")

    lines: list[str] = [
        t("doctor.report.title", version=version, mode=mode),
        t("doctor.report.summary", status=overall, ok=ok_cnt, warn=warn_cnt, fail=fail_cnt),
    ]

    checks = list(report.get("checks") or [])
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in checks:
        grp = str(item.get("group") or "other")
        grouped.setdefault(grp, []).append(item)

    ordered_groups: list[str] = [g for g in _GROUP_ORDER if g in grouped]
    for grp in grouped:
        if grp not in ordered_groups:
            ordered_groups.append(grp)

    for grp in ordered_groups:
        lines.append("")
        group_key = f"doctor.group.{grp}"
        group_label = t(group_key)
        if group_label == group_key:
            group_label = grp
        lines.append(f"[{group_label}]")
        for item in grouped[grp]:
            badge = _STATUS_BADGES.get(str(item.get("status") or ""), "[FAIL]")
            cid = str(item.get("id") or "")
            msg = str(item.get("message") or "")
            lines.append(f"  {badge:<6} {cid}: {msg}")

    fixes: list[str] = []
    seen_fixes: set[str] = set()
    for item in checks:
        hint = item.get("fix_hint")
        if isinstance(hint, str):
            cleaned = hint.strip()
            if cleaned and cleaned not in seen_fixes:
                seen_fixes.add(cleaned)
                fixes.append(cleaned)

    if fixes:
        lines.append("")
        lines.append(t("doctor.report.suggested_fixes"))
        for hint in fixes:
            lines.append(f"  - {hint}")

    return "\n".join(lines)
