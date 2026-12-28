"""Shared pytest fixtures for CastRun tests."""

from __future__ import annotations

import pytest

from castrun.i18n import set_runtime_lang


@pytest.fixture(autouse=True)
def _isolate_test_locale(monkeypatch: pytest.MonkeyPatch):
    """Default CASTRUN_LANG to zh-CN, disable overlay autostart, and reset runtime override per test."""
    monkeypatch.setenv("CASTRUN_LANG", "zh-CN")
    monkeypatch.setenv("CASTRUN_DISABLE_OVERLAY_AUTOSTART", "1")
    monkeypatch.setattr(
        "castrun.quota._run_agy_usage",
        lambda _env, _timeout: (-1, "", "live agy /usage probe disabled in pytest", False),
    )
    set_runtime_lang(None)
    yield
    set_runtime_lang(None)
