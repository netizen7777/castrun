"""Zero-dependency internationalization (i18n) core for CastRun."""

from __future__ import annotations

import contextvars
import importlib.resources
import json
import locale
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

SUPPORTED_LANGS: tuple[str, ...] = ("zh-CN", "en")
CONFIG_LANG_VALUES: tuple[str, ...] = ("auto", "zh-CN", "en")

_runtime_lang: str | None = None
_scoped_lang: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "castrun_scoped_lang",
    default=None,
)


class _SafeFormatDict(dict[str, Any]):
    """Preserve missing placeholders instead of raising KeyError."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def normalize_lang(raw: str | None) -> str | None:
    """Normalize a raw language tag to 'zh-CN' or 'en', or return None."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower().replace("_", "-")
    if not cleaned:
        return None
    if cleaned.startswith("zh"):
        return "zh-CN"
    if cleaned.startswith("en"):
        return "en"
    return None


def detect_system_lang(env: Mapping[str, str] | None = None) -> str:
    """Detect system language from LC_ALL, LC_MESSAGES, LANG, and locale.getlocale()."""
    environ = os.environ if env is None else env
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        raw = environ.get(var)
        if isinstance(raw, str) and raw.strip():
            return "zh-CN" if normalize_lang(raw) == "zh-CN" else "en"
    try:
        loc_lang, _encoding = locale.getlocale()
    except Exception:
        loc_lang = None
    return "zh-CN" if normalize_lang(loc_lang) == "zh-CN" else "en"


def _read_config_lang(home_override: Path | str | None = None) -> str | None:
    try:
        from .monitor_config import load_monitor_config

        cfg = load_monitor_config(home_override=home_override)
    except Exception:
        return None
    appearance = cfg.get("appearance")
    if not isinstance(appearance, dict):
        return None
    raw = appearance.get("language")
    if raw == "auto":
        return None
    return normalize_lang(raw)


def resolve_lang(
    *,
    cli_lang: str | None = None,
    env: Mapping[str, str] | None = None,
    home_override: Path | str | None = None,
) -> str:
    """Resolve effective language: cli_lang > CASTRUN_LANG > monitor.json > system."""
    cli_norm = normalize_lang(cli_lang)
    if cli_norm is not None:
        return cli_norm

    environ = os.environ if env is None else env
    env_norm = normalize_lang(environ.get("CASTRUN_LANG"))
    if env_norm is not None:
        return env_norm

    cfg_norm = _read_config_lang(home_override=home_override)
    if cfg_norm is not None:
        return cfg_norm

    return detect_system_lang(env=env)


def set_runtime_lang(lang: str | None) -> None:
    """Set or clear the process-wide runtime language override."""
    global _runtime_lang
    _runtime_lang = None if lang is None else normalize_lang(lang)


def get_runtime_lang(home_override: Path | str | None = None) -> str:
    """Return the active language (scoped > runtime override > resolve_lang)."""
    scoped = _scoped_lang.get()
    if scoped is not None:
        return scoped
    if _runtime_lang is not None:
        return _runtime_lang
    return resolve_lang(home_override=home_override)


@contextmanager
def use_lang(lang: str | None) -> Iterator[None]:
    """Temporarily override the active language in the current context."""
    normalized = normalize_lang(lang)
    if normalized is None:
        yield
        return
    token = _scoped_lang.set(normalized)
    try:
        yield
    finally:
        _scoped_lang.reset(token)


@lru_cache(maxsize=len(SUPPORTED_LANGS))
def _load_catalog_cached(canonical_lang: str) -> dict[str, str]:
    text: str | None = None
    try:
        resource = importlib.resources.files("castrun").joinpath("locales", f"{canonical_lang}.json")
        if resource.is_file():
            text = resource.read_text(encoding="utf-8")
    except Exception:
        text = None

    if text is None:
        fallback_path = Path(__file__).resolve().parent / "locales" / f"{canonical_lang}.json"
        if not fallback_path.is_file():
            return {}
        try:
            text = fallback_path.read_text(encoding="utf-8")
        except Exception:
            return {}

    try:
        data = json.loads(text)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def load_catalog(lang: str) -> dict[str, str]:
    """Load and cache the message catalog for the given language."""
    canonical = normalize_lang(lang) or "en"
    return dict(_load_catalog_cached(canonical))


def t(key: str, *, lang: str | None = None, **params: Any) -> str:
    """Translate `key` with bidirectional fallback and safe placeholder formatting."""
    if lang in SUPPORTED_LANGS:
        target_lang = lang
    else:
        target_lang = normalize_lang(lang) or get_runtime_lang()
    template = _load_catalog_cached(target_lang).get(key)
    if template is None:
        fallback_lang = "en" if target_lang == "zh-CN" else "zh-CN"
        template = _load_catalog_cached(fallback_lang).get(key)
    if template is None:
        template = key
    if not params:
        return template
    try:
        return template.format_map(_SafeFormatDict(params))
    except (ValueError, IndexError, KeyError):
        return template


__all__ = [
    "CONFIG_LANG_VALUES",
    "SUPPORTED_LANGS",
    "detect_system_lang",
    "get_runtime_lang",
    "load_catalog",
    "normalize_lang",
    "resolve_lang",
    "set_runtime_lang",
    "t",
    "use_lang",
]
