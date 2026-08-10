from __future__ import annotations

import pytest

from austere.app.settings_file import (
    SettingsError,
    load_settings,
    resolve_api_key,
)
from tests.helpers.settings_file import _write


def test_load_settings_returns_none_when_file_absent(tmp_path):
    assert load_settings(tmp_path / "missing.json") is None


def test_load_settings_rejects_malformed_json(tmp_path):
    path = tmp_path / "setting.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(SettingsError):
        load_settings(path)


def test_load_settings_rejects_unknown_provider_type(tmp_path):
    path = _write(tmp_path, {"providers": {"p": {"type": "made-up", "models": {}}}})
    with pytest.raises(SettingsError):
        load_settings(path)


def test_load_settings_rejects_unknown_provider_preset(tmp_path):
    path = _write(tmp_path, {"providers": {"p": {"preset": "local", "models": {}}}})
    with pytest.raises(SettingsError, match="preset"):
        load_settings(path)


def test_load_settings_rejects_active_pointing_at_missing_provider(tmp_path):
    path = _write(tmp_path, {"active": {"provider": "nope"}, "providers": {}})
    with pytest.raises(SettingsError):
        load_settings(path)


def test_load_settings_allows_active_builtin_preset(tmp_path):
    settings = load_settings(_write(tmp_path, {"active": {"provider": "openrouter", "model": "custom-model"}}))
    assert settings.active_provider == "openrouter"
    assert settings.active_model == "custom-model"


def test_load_settings_rejects_model_without_model_name(tmp_path):
    path = _write(
        tmp_path,
        {"providers": {"p": {"type": "anthropic_messages", "models": {"m": {"enabled": True}}}}},
    )
    with pytest.raises(SettingsError):
        load_settings(path)


def test_load_settings_parses_full_shape(tmp_path):
    path = _write(
        tmp_path,
        {
            "active": {"provider": "my-ds", "model": "pro"},
            "providers": {
                "my-ds": {
                    "type": "anthropic_messages",
                    "base_url": "https://example.test/v1",
                    "api_key_env": "MY_DS_KEY",
                    "defaults": {"temperature": 0.5, "token_budget": 123},
                    "models": {
                        "pro": {"model_name": "deepseek-v4-pro", "params": {"temperature": 0.1}}
                    },
                }
            },
        },
    )
    settings = load_settings(path)
    assert settings is not None
    assert settings.active_provider == "my-ds"
    assert settings.active_model == "pro"
    entry = settings.provider("my-ds")
    assert entry.type == "anthropic_messages"
    assert entry.base_url == "https://example.test/v1"
    assert entry.models["pro"].model_name == "deepseek-v4-pro"


def test_resolve_api_key_prefers_env_then_inline_then_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "from-env")
    path = _write(
        tmp_path,
        {
            "providers": {
                "p": {
                    "type": "anthropic_messages",
                    "api_key_env": "MY_DS_KEY",
                    "api_key": "inline-key",
                    "models": {"m": {"model_name": "deepseek-v4-pro"}},
                }
            }
        },
    )
    entry = load_settings(path).provider("p")
    assert resolve_api_key(entry) == ("from-env", "env")

    monkeypatch.delenv("MY_DS_KEY", raising=False)
    assert resolve_api_key(entry) == ("inline-key", "inline")

    bare = load_settings(
        _write(tmp_path, {"providers": {"p": {"type": "anthropic_messages", "models": {"m": {"model_name": "x"}}}}})
    ).provider("p")
    assert resolve_api_key(bare) == (None, "unconfigured")


def test_resolve_api_key_env_configured_but_unset_is_distinct_from_unconfigured(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("MY_DS_KEY", raising=False)
    entry = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "p": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "models": {"m": {"model_name": "deepseek-v4-pro"}},
                    }
                }
            },
        )
    ).provider("p")
    # api_key_env named but unset, no inline -> env_missing, not unconfigured.
    assert resolve_api_key(entry) == (None, "env_missing")
