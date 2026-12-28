"""Configuration management and JSONC utilities for castrun."""

from __future__ import annotations

import copy
import json
import os
import stat
import threading
from collections.abc import Mapping
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from .i18n import t
from .origin import normalize_origin

EFFORT_ORDER: tuple[str, ...] = ("none", "low", "medium", "high", "xhigh", "max")

BUILTIN_ROLE_DEFAULT_LABELS: dict[str, tuple[str, ...]] = {
    "scout": ("代码摸底员", "Scout"),
    "planner": ("技术架构师", "Architect"),
    "builder": ("一线搬砖侠", "Builder"),
    "qa": ("找茬测开", "QA"),
    "chief": ("救火大队长", "Chief"),
    "reviewer": ("终审主程", "Reviewer"),
}


def resolve_role_label(
    role: str | None,
    raw_label: str | None = None,
    *,
    lang: str | None = None,
) -> str:
    """Resolve a localized display label for built-in roles while preserving custom labels."""
    role_key = role.strip() if isinstance(role, str) else ""
    cleaned_label = raw_label.strip() if isinstance(raw_label, str) else ""
    defaults = BUILTIN_ROLE_DEFAULT_LABELS.get(role_key)
    if defaults is not None:
        if not cleaned_label or cleaned_label in defaults:
            return t(f"role.{role_key}.label", lang=lang)
        return cleaned_label
    return cleaned_label or role_key

def is_isolated_track(track_cfg: dict[str, Any] | None) -> bool:
    """Return True if a track is isolated (explicit `isolated` flag, or `allow_auto_escalate: False`)."""
    if not isinstance(track_cfg, dict):
        return False
    if track_cfg.get("isolated") is not None:
        return bool(track_cfg["isolated"])
    return track_cfg.get("allow_auto_escalate") is False


DEFAULT_RETENTION_CONFIG: dict[str, Any] = {
    "auto_archive": False,
    "completed_run_days": 7,
    "failed_run_days": 3,
    "orphan_plan_days": 7,
    "repo_temp_days": 7,
    "repo_tracked_warn_days": 14,
    "keep_recent_per_workspace": 5,
    "purge_after_archive_days": 30,
    "repo_tracked_globs": ["docs/plans/**", "docs/context/**"],
    "repo_temp_globs": [".qa-artifacts/**", "**/*-briefs/**", "**/*.plan.json"],
}


DEFAULT_CONFIG: dict[str, Any] = {
    "default_track": "default",
    "default_single_isolation": "direct",
    "tracks": {
        "default": {
            "description": "默认通用调度赛道（Antigravity + Cursor 池）",
            "preferred_workers": ["antigravity", "cursor"],
            "routing_strategy": "quota_first",
            "default_profile": "fast",
        },
        "hard": {
            "description": "攻坚赛道（高难任务或返工失败升级）",
            "preferred_workers": ["antigravity", "cursor"],
            "routing_strategy": "quota_first",
            "default_profile": "strong",
        },
        "planner": {
            "description": "需求分析与任务拆解赛道（固定 Antigravity，默认 balanced）",
            "preferred_workers": ["antigravity"],
            "allow_auto_escalate": False,
            "default_profile": "balanced",
        },
    },
    "roles": {
        "scout": {
            "label": "代码摸底员",
            "description": "只读翻源码、理调用链、输出 ≤3KB 调研摘要",
            "profile": "fast",
            "read_only": True,
            "isolation": "direct",
        },
        "planner": {
            "label": "技术架构师",
            "description": "需求分析与任务拆解（固定 Antigravity）",
            "worker": "antigravity",
            "track": "planner",
            "profile": "balanced",
            "isolation": "direct",
        },
        "builder": {
            "label": "一线搬砖侠",
            "description": "常规模块开发、页面样式、单测落地",
            "profile": "fast",
            "isolation": "direct",
        },
        "qa": {
            "label": "找茬测开",
            "description": "浏览器 E2E 与回归测试，报告写 .qa-artifacts/",
            "profile": "fast",
            "isolation": "direct",
            "resource_locks": ["browser"],
        },
        "chief": {
            "label": "救火大队长",
            "description": "高难攻关、复杂重构、疑难 Bug 排障（可写强力池）",
            "track": "hard",
            "profile": "strong",
            "isolation": "direct",
            "read_only": False,
        },
        "reviewer": {
            "label": "终审主程",
            "description": "只读 Code Review、口径复核、改动风险排查",
            "profile": "balanced",
            "read_only": True,
            "isolation": "direct",
        },
    },
    "workspaces": {},
    "path_rules": [],
    "quota_policy": {
        "agy_cache_ttl_seconds": 180,
        "agy_low_threshold": 0.15,
        "agy_exhausted_threshold": 0.05,
        "agy_prefer_alt_pool_before_fallback": True,
        "cursor_fallback_on_rate_limit": True,
        "cooldown_minutes": 30,
    },
    "models": {
        "antigravity": {
            "fast": ["gemini-flash", "claude-sonnet"],
            "balanced": ["gemini-pro", "claude-sonnet"],
            "strong": ["gemini-pro", "claude-opus"],
        },
        "gemini-cli": {
            "fast": "auto",
            "balanced": "auto",
            "strong": "auto",
        },
        "cursor": {
            "fast": "auto",
            "balanced": "auto",
            "strong": "auto",
        },
        "codebuddy": {
            "fast": "auto",
            "balanced": "auto",
            "strong": "auto",
        },
        "claude": {
            "fast": "haiku",
            "balanced": "sonnet",
            "strong": "opus",
        },
        "codex": {
            "fast": "auto",
            "balanced": "auto",
            "strong": "auto",
        },
    },
    "worker_options": {
        "codebuddy": {
            "context_window": {
                "fast": "600k",
                "balanced": "600k",
                "strong": "1m",
            },
            "effort": {
                "fast": None,
                "balanced": "high",
                "strong": "max",
            },
        },
        "cursor": {
            "context_window": None,
            "effort": None,
        },
    },
    "model_capabilities": {
        "gemini-4-carbon*": {"max_effort": "high"},
        "gemini-4-neon*": {"max_effort": "xhigh"},
        "gemini-helium*": {"max_effort": "xhigh"},
        "gemini-4-hydrogen*": {"max_effort": "xhigh"},
        "claude-*": {"max_effort": "high"},
    },
    "default_timeout_seconds": 2400,
    "watchdog": {
        "codebuddy": {"first_activity_seconds": 60, "idle_seconds": 120},
        "cursor": {"first_activity_seconds": 180, "idle_seconds": 300},
        "antigravity": {"first_activity_seconds": 180, "idle_seconds": 300},
        "gemini-cli": {"first_activity_seconds": 120, "idle_seconds": 240},
        "claude": {"first_activity_seconds": 180, "idle_seconds": 300},
        "codex": {"first_activity_seconds": 180, "idle_seconds": 300},
        "_default": {"first_activity_seconds": 120, "idle_seconds": 240},
    },
    "handoff": {"context_warn_tokens": 100000},
    "monitor": {
        "scan_external_sessions": False,
    },
    "notifications": {
        "macos": True,
        "sound": "Glass",
        "auto_conversation": {
            "enabled": True,
            "model": "flash",
            "tags": ["castrun", "acceptance"],
            "only_on_detach": True,
        },
    },
    "bootstrap": {
        "default_strategy": "auto",
        "copy_env_files": True,
        "npm_registry": "",
    },
    "qa": {
        "artifacts_dir": ".qa-artifacts",
        "default_level": "L0+L1",
        "max_inline_level": "L1",
        "tool": "auto",
        "skill": None,
        "enable_mcp": False,
        "ready_timeout_seconds": 45,
    },
    "retention": copy.deepcopy(DEFAULT_RETENTION_CONFIG),
}


def get_home_dir(home_override: Path | str | None = None) -> Path:
    """Return the runtime home directory (~/.castrun or CASTRUN_HOME)."""
    if home_override is not None:
        return Path(home_override).expanduser().resolve()
    env_home = os.environ.get("CASTRUN_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".castrun").resolve()


def get_config_path(home_override: Path | str | None = None) -> Path:
    return get_home_dir(home_override) / "config.json"


def get_origin_config_path(origin: str, home_override: Path | str | None = None) -> Path:
    return get_home_dir(home_override) / "configs" / f"{normalize_origin(origin, strict=True)}.json"


def get_quota_state_path(home_override: Path | str | None = None) -> Path:
    return get_home_dir(home_override) / "state" / "quota.json"


def get_runs_dir(home_override: Path | str | None = None, origin: str | None = None) -> Path:
    base = get_home_dir(home_override) / "runs"
    if origin is None or not str(origin).strip():
        return base
    return base / normalize_origin(origin, strict=True)


def get_plans_dir(home_override: Path | str | None = None, origin: str | None = None) -> Path:
    base = get_home_dir(home_override) / "plans"
    if origin is None or not str(origin).strip():
        return base
    return base / normalize_origin(origin, strict=True)


def get_archive_dir(home_override: Path | str | None = None, origin: str | None = None) -> Path:
    base = get_home_dir(home_override) / "archive"
    if origin is None or not str(origin).strip():
        return base
    return base / normalize_origin(origin, strict=True)


def get_archive_meta_path(home_override: Path | str | None = None) -> Path:
    return get_home_dir(home_override) / "state" / "archive-meta.json"


def get_runtime_dir(home_override: Path | str | None = None) -> Path:
    """Return `<home>/runtime` without creating it."""
    return get_home_dir(home_override) / "runtime"


def get_backups_dir(home_override: Path | str | None = None) -> Path:
    """Return `<home>/backups` without creating it."""
    return get_home_dir(home_override) / "backups"


DEFAULT_ORIGIN_CONFIGS: dict[str, dict[str, Any]] = {
    "codebuddy": {
        "default_track": "self",
        "ignore_track_rules": True,
        "allowed_workers": ["codebuddy"],
        "tracks": {
            "self": {
                "description": "CodeBuddy 独立主脑赛道（仅使用 CodeBuddy）",
                "preferred_workers": ["codebuddy"],
                "allow_auto_escalate": False,
                "skip_npm_mirror": False,
                "escalate_track": "self",
                "escalate_to": ["codebuddy"],
                "default_profile": "fast",
            },
        },
        "roles": {
            "planner": {
                "worker": "codebuddy",
                "track": "self",
                "profile": "balanced",
            },
            "chief": {
                "track": "self",
                "profile": "strong",
            },
        },
        "notifications": {
            "auto_conversation": {
                "enabled": False,
            },
        },
    },
}


def strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas from JSONC text safely."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue

        out.append(ch)
        i += 1

    no_comments = "".join(out)

    # Second pass: remove trailing commas before '}' or ']' outside strings.
    cleaned: list[str] = []
    i = 0
    m = len(no_comments)
    in_string = False
    escape = False
    while i < m:
        ch = no_comments[i]
        if in_string:
            cleaned.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            cleaned.append(ch)
            i += 1
            continue

        if ch == ",":
            j = i + 1
            while j < m and no_comments[j] in (" ", "\t", "\r", "\n"):
                j += 1
            if j < m and no_comments[j] in ("]", "}"):
                i += 1
                continue

        cleaned.append(ch)
        i += 1

    return "".join(cleaned)


def parse_jsonc(text: str) -> Any:
    """Parse JSONC string into Python objects."""
    return json.loads(strip_jsonc(text))


def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON atomically using a temporary file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


_CONFIG_CACHE_LOCK = threading.Lock()
_JSONC_FILE_CACHE: dict[tuple[str, int, int, int], Any] = {}
_MERGED_CONFIG_CACHE: dict[
    tuple[str, tuple[int, int, int] | None, str | None, tuple[int, int, int] | None],
    dict[str, Any],
] = {}


def _file_stat_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _invalidate_config_cache_for_path(path: Path) -> None:
    resolved = str(path.resolve())
    with _CONFIG_CACHE_LOCK:
        for key in [k for k in _JSONC_FILE_CACHE if k[0] == resolved]:
            _JSONC_FILE_CACHE.pop(key, None)
        for key in [k for k in _MERGED_CONFIG_CACHE if k[0] == resolved or k[2] == resolved]:
            _MERGED_CONFIG_CACHE.pop(key, None)


def clear_config_cache() -> None:
    """Clear all cached JSONC file parses and merged config objects."""
    with _CONFIG_CACHE_LOCK:
        _JSONC_FILE_CACHE.clear()
        _MERGED_CONFIG_CACHE.clear()


def _parse_jsonc_file_cached(path: Path, resolved: str, sig: tuple[int, int, int]) -> Any:
    cache_key = (resolved, sig[0], sig[1], sig[2])
    with _CONFIG_CACHE_LOCK:
        if cache_key in _JSONC_FILE_CACHE:
            return _JSONC_FILE_CACHE[cache_key]
    raw = parse_jsonc(path.read_text(encoding="utf-8"))
    with _CONFIG_CACHE_LOCK:
        for key in [k for k in _JSONC_FILE_CACHE if k[0] == resolved and k != cache_key]:
            _JSONC_FILE_CACHE.pop(key, None)
        _JSONC_FILE_CACHE[cache_key] = raw
    return raw


def init_default_config(
    force: bool = False,
    home_override: Path | str | None = None,
) -> tuple[Path, bool]:
    """Initialize default config.json if absent (or overwrite when force=True).

    Returns (config_path, created_or_overwritten).
    """
    cfg_path = get_config_path(home_override)
    if cfg_path.exists() and not force:
        return cfg_path, False
    atomic_write_json(cfg_path, DEFAULT_CONFIG)
    _invalidate_config_cache_for_path(cfg_path)
    return cfg_path, True


def init_origin_config(
    origin: str,
    force: bool = False,
    home_override: Path | str | None = None,
) -> tuple[Path, bool]:
    """Initialize origin-specific config overlay if absent (or overwrite when force=True)."""
    norm_origin = normalize_origin(origin, strict=True)
    cfg_path = get_origin_config_path(norm_origin, home_override)
    if cfg_path.exists() and not force:
        return cfg_path, False
    template = copy.deepcopy(DEFAULT_ORIGIN_CONFIGS.get(norm_origin, {}))
    atomic_write_json(cfg_path, template)
    _invalidate_config_cache_for_path(cfg_path)
    return cfg_path, True


def load_config(
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Load config.json merged on top of DEFAULT_CONFIG, with optional origin overlay."""
    cfg_path = get_config_path(home_override)
    cfg_resolved = str(cfg_path.resolve())
    cfg_sig = _file_stat_sig(cfg_path)

    origin_path: Path | None = None
    origin_resolved: str | None = None
    origin_sig: tuple[int, int, int] | None = None
    if origin is not None and str(origin).strip():
        origin_path = get_origin_config_path(origin, home_override)
        origin_resolved = str(origin_path.resolve())
        origin_sig = _file_stat_sig(origin_path)

    merged_key = (cfg_resolved, cfg_sig, origin_resolved, origin_sig)
    with _CONFIG_CACHE_LOCK:
        cached = _MERGED_CONFIG_CACHE.get(merged_key)
    if cached is not None:
        return copy.deepcopy(cached)

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if cfg_sig is not None:
        raw = _parse_jsonc_file_cached(cfg_path, cfg_resolved, cfg_sig)
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid config JSON object in {cfg_path}")
        cfg = _deep_merge(cfg, raw)
    elif cfg_path.exists():
        raw = parse_jsonc(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid config JSON object in {cfg_path}")
        cfg = _deep_merge(cfg, raw)

    if origin_path is not None and origin_sig is not None and origin_resolved is not None:
        overlay = _parse_jsonc_file_cached(origin_path, origin_resolved, origin_sig)
        if not isinstance(overlay, dict):
            raise ValueError(f"Invalid origin config JSON object in {origin_path}")
        cfg = _deep_merge(cfg, overlay)

    with _CONFIG_CACHE_LOCK:
        for key in [k for k in _MERGED_CONFIG_CACHE if k[0] == cfg_resolved and k[2] == origin_resolved and k != merged_key]:
            _MERGED_CONFIG_CACHE.pop(key, None)
        _MERGED_CONFIG_CACHE[merged_key] = cfg

    return copy.deepcopy(cfg)


def save_config(config: dict[str, Any], home_override: Path | str | None = None) -> Path:
    """Persist config dictionary to config.json."""
    cfg_path = get_config_path(home_override)
    atomic_write_json(cfg_path, config)
    _invalidate_config_cache_for_path(cfg_path)
    return cfg_path


def load_repo_override(repo_path: Path | str) -> dict[str, Any]:
    """Load optional <repo>/.castrun.json override configuration."""
    override_path = Path(repo_path) / ".castrun.json"
    if not override_path.is_file():
        return {}
    data = parse_jsonc(override_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid override JSON object in {override_path}")
    return data


def clamp_effort_for_model(
    effort: str | None,
    model: str | None,
    config: Mapping[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """Clamp an effort level to a model's configured `max_effort` capability.

    Returns `(effective_effort, clamp_reason)`.
    """
    norm_effort = effort.strip().lower() if isinstance(effort, str) else ""
    if not norm_effort:
        return None, None

    model_clean = model.strip() if isinstance(model, str) else ""
    model_lower = model_clean.lower()
    if not model_lower or norm_effort not in EFFORT_ORDER:
        return norm_effort, None

    merged_caps: dict[str, Any] = {}
    default_caps = DEFAULT_CONFIG.get("model_capabilities")
    if isinstance(default_caps, Mapping):
        for pattern, spec in default_caps.items():
            if isinstance(pattern, str):
                merged_caps[pattern.strip().lower()] = spec
    if isinstance(config, Mapping):
        user_caps = config.get("model_capabilities")
        if isinstance(user_caps, Mapping):
            for pattern, spec in user_caps.items():
                if isinstance(pattern, str):
                    merged_caps[pattern.strip().lower()] = spec

    best_key: tuple[int, int, int] | None = None
    best_spec: Any = None
    for pattern, spec in merged_caps.items():
        if not pattern or not fnmatchcase(model_lower, pattern):
            continue
        is_exact = 0 if any(ch in pattern for ch in "*?[]") else 1
        literal_len = len(pattern.replace("*", "").replace("?", ""))
        rank_key = (is_exact, literal_len, len(pattern))
        if best_key is None or rank_key > best_key:
            best_key = rank_key
            best_spec = spec

    if not isinstance(best_spec, Mapping):
        return norm_effort, None

    raw_max = best_spec.get("max_effort")
    max_effort = raw_max.strip().lower() if isinstance(raw_max, str) else ""
    if not max_effort or max_effort not in EFFORT_ORDER:
        return norm_effort, None

    if EFFORT_ORDER.index(norm_effort) > EFFORT_ORDER.index(max_effort):
        return max_effort, f"clamped effort '{norm_effort}' -> '{max_effort}' for model '{model_clean}'"

    return norm_effort, None
