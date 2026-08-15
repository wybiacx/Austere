"""Keep the SDK tests off the real ~/.austere settings file."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_default_settings_path(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "austere.app.settings_file.DEFAULT_SETTINGS_PATH",
        tmp_path / "missing-setting.json",
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
