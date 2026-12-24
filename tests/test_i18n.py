"""Tests for zero-dependency i18n core (castrun/i18n.py) and locale catalogs."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from castrun import i18n
from castrun.i18n import (
    CONFIG_LANG_VALUES,
    SUPPORTED_LANGS,
    detect_system_lang,
    get_runtime_lang,
    load_catalog,
    normalize_lang,
    resolve_lang,
    set_runtime_lang,
    t,
    use_lang,
)
from castrun.monitor_config import save_monitor_config


def test_constants_and_default_conftest_isolation() -> None:
    assert SUPPORTED_LANGS == ("zh-CN", "en")
    assert CONFIG_LANG_VALUES == ("auto", "zh-CN", "en")
    assert os.environ.get("CASTRUN_LANG") == "zh-CN"
    assert get_runtime_lang() == "zh-CN"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("zh", "zh-CN"),
        ("zh-cn", "zh-CN"),
        ("zh_CN", "zh-CN"),
        ("zh_CN.UTF-8", "zh-CN"),
        ("zh-Hant", "zh-CN"),
        ("zh-TW", "zh-CN"),
        ("  ZH_hk  ", "zh-CN"),
        ("en", "en"),
        ("en-US", "en"),
        ("en_GB.UTF-8", "en"),
        ("EN", "en"),
        ("", None),
        ("   ", None),
        (None, None),
        ("auto", None),
        ("C", None),
        ("POSIX", None),
        ("fr-FR", None),
        ("ja_JP.UTF-8", None),
    ],
)
def test_normalize_lang(raw: str | None, expected: str | None) -> None:
    assert normalize_lang(raw) == expected


def test_detect_system_lang_env_and_locale_fallback() -> None:
    assert detect_system_lang({"LANG": "zh_CN.UTF-8"}) == "zh-CN"
    assert detect_system_lang({"LANG": "en_US.UTF-8"}) == "en"
    assert detect_system_lang({"LANG": "C"}) == "en"
    assert detect_system_lang({"LC_MESSAGES": "zh_CN.UTF-8", "LANG": "en_US.UTF-8"}) == "zh-CN"
    assert detect_system_lang({"LC_ALL": "C", "LANG": "zh_CN.UTF-8"}) == "en"
    assert detect_system_lang({"LC_ALL": "zh_TW.UTF-8", "LANG": "C"}) == "zh-CN"
    assert detect_system_lang({"LC_ALL": "   ", "LC_MESSAGES": "", "LANG": "zh_CN.UTF-8"}) == "zh-CN"

    with patch("castrun.i18n.locale.getlocale", return_value=("zh_CN", "UTF-8")):
        assert detect_system_lang({}) == "zh-CN"
    with patch("castrun.i18n.locale.getlocale", return_value=("en_US", "UTF-8")):
        assert detect_system_lang({}) == "en"
    with patch("castrun.i18n.locale.getlocale", return_value=(None, None)):
        assert detect_system_lang({}) == "en"
    with patch("castrun.i18n.locale.getlocale", side_effect=ValueError("bad locale")):
        assert detect_system_lang({}) == "en"


def test_resolve_lang_priority_chain(tmp_path: Path) -> None:
    home = tmp_path / ".castrun"

    # Level 4: system detection fallback when nothing else is set
    with patch("castrun.i18n.locale.getlocale", return_value=("en_US", "UTF-8")):
        assert resolve_lang(env={}, home_override=home) == "en"
    assert resolve_lang(env={"LANG": "zh_CN.UTF-8"}, home_override=home) == "zh-CN"
    assert resolve_lang(env={"LANG": "C"}, home_override=home) == "en"

    # Level 3: monitor.json appearance.language (non-auto) beats system
    save_monitor_config({"appearance": {"language": "zh-CN"}}, home_override=home)
    assert resolve_lang(env={"LANG": "en_US.UTF-8"}, home_override=home) == "zh-CN"
    save_monitor_config({"appearance": {"language": "en"}}, home_override=home)
    assert resolve_lang(env={"LANG": "zh_CN.UTF-8"}, home_override=home) == "en"

    # appearance.language == "auto" falls through to system
    save_monitor_config({"appearance": {"language": "auto"}}, home_override=home)
    assert resolve_lang(env={"LANG": "zh_CN.UTF-8"}, home_override=home) == "zh-CN"
    assert resolve_lang(env={"LANG": "en_US.UTF-8"}, home_override=home) == "en"

    # Level 2: CASTRUN_LANG beats monitor.json and system
    save_monitor_config({"appearance": {"language": "en"}}, home_override=home)
    assert resolve_lang(env={"CASTRUN_LANG": "zh", "LANG": "en_US.UTF-8"}, home_override=home) == "zh-CN"
    assert resolve_lang(env={"CASTRUN_LANG": "fr", "LANG": "en_US.UTF-8"}, home_override=home) == "en"

    # Level 1: cli_lang beats everything; invalid/auto cli_lang falls through
    assert (
        resolve_lang(
            cli_lang="en-US",
            env={"CASTRUN_LANG": "zh-CN", "LANG": "zh_CN.UTF-8"},
            home_override=home,
        )
        == "en"
    )
    assert (
        resolve_lang(
            cli_lang="auto",
            env={"CASTRUN_LANG": "zh-CN"},
            home_override=home,
        )
        == "zh-CN"
    )


def test_runtime_lang_and_use_lang_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CASTRUN_HOME", str(tmp_path))
    monkeypatch.delenv("CASTRUN_LANG", raising=False)
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")

    # No override: follows resolve_lang -> en
    assert get_runtime_lang() == "en"

    set_runtime_lang("zh_CN")
    assert get_runtime_lang() == "zh-CN"

    with use_lang("en"):
        assert get_runtime_lang() == "en"
        with use_lang("zh-TW"):
            assert get_runtime_lang() == "zh-CN"
        assert get_runtime_lang() == "en"
        with use_lang(None):
            assert get_runtime_lang() == "en"

    assert get_runtime_lang() == "zh-CN"

    with pytest.raises(RuntimeError):
        with use_lang("en"):
            assert get_runtime_lang() == "en"
            raise RuntimeError("boom")
    assert get_runtime_lang() == "zh-CN"

    set_runtime_lang(None)
    assert get_runtime_lang() == "en"


def test_catalogs_symmetry_and_builtin_terms() -> None:
    zh = load_catalog("zh-CN")
    en = load_catalog("en")
    assert zh
    assert en
    assert set(zh.keys()) == set(en.keys())

    # Returning a copy prevents callers from mutating the cache
    zh["__mutated__"] = "bad"
    assert "__mutated__" not in load_catalog("zh-CN")

    expected_roles = {
        "role.scout": ("代码摸底员", "Scout"),
        "role.planner": ("技术架构师", "Architect"),
        "role.builder": ("一线搬砖侠", "Builder"),
        "role.qa": ("找茬测开", "QA"),
        "role.chief": ("救火大队长", "Chief"),
        "role.reviewer": ("终审主程", "Reviewer"),
    }
    for key, (zh_val, en_val) in expected_roles.items():
        assert t(key, lang="zh-CN") == zh_val
        assert t(key, lang="en") == en_val


def test_t_interpolation_safe_missing_params_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    assert t("common.error", lang="zh-CN", message="失败") == "错误：失败"
    assert t("common.error", lang="en", message="failed") == "Error: failed"
    # Missing placeholder must not raise KeyError
    assert t("common.error", lang="en", other="ignored") == "Error: {message}"
    assert t("common.error", lang="en") == "Error: {message}"
    # Completely missing key returns key itself
    assert t("nonexistent.dotted.key", lang="zh-CN") == "nonexistent.dotted.key"

    # Bidirectional fallback between zh-CN and en
    fake_catalogs = {
        "zh-CN": {"only.zh": "仅中文 {name}", "broken.fmt": "bad {unclosed"},
        "en": {"only.en": "English only {name}"},
    }
    monkeypatch.setattr(i18n, "_load_catalog_cached", lambda lang: fake_catalogs.get(lang, {}))
    assert t("only.en", lang="zh-CN", name="CastRun") == "English only CastRun"
    assert t("only.zh", lang="en", name="CastRun") == "仅中文 CastRun"
    assert t("broken.fmt", lang="zh-CN", name="x") == "bad {unclosed"


def test_conftest_env_override_works(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CASTRUN_HOME", str(tmp_path))
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    monkeypatch.setenv("CASTRUN_LANG", "en")
    assert get_runtime_lang() == "en"
    monkeypatch.delenv("CASTRUN_LANG", raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    assert get_runtime_lang() == "en"
