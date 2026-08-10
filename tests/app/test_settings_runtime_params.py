from __future__ import annotations

import pytest

from austere.app.config import (
    DEFAULT_COMPACT_THRESHOLD,
    DEFAULT_TOKEN_BUDGETS,
    resolve_config,
    resolve_runtime_settings,
)
from austere.app.settings_file import (
    SettingsError,
    load_settings,
)
from austere.core.llm.base import resolve_default_headers
from austere.core.llm.capabilities import ModelCapabilities
from tests.helpers.settings_file import _write


@pytest.fixture
def clean_env(monkeypatch):
    # Strip env vars that the resolver layers on top of file params, so file
    # behavior can be asserted in isolation.
    for name in (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_THINKING_TYPE",
        "DEEPSEEK_REASONING_EFFORT",
        "OPENROUTER_API_KEY",
        "OPENROUTER_BASE_URL",
        "OPENROUTER_REASONING_EFFORT",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_EFFORT",
        "ANTHROPIC_THINKING_TYPE",
        "ANTHROPIC_MAX_TOKENS",
    ):
        monkeypatch.delenv(name, raising=False)


def _ds_settings(tmp_path, model_overrides=None, provider_defaults=None):
    model = {"model_name": "deepseek-v4-pro"}
    model.update(model_overrides or {})
    provider = {"type": "anthropic_messages", "api_key_env": "MY_DS_KEY", "models": {"pro": model}}
    if provider_defaults is not None:
        provider["defaults"] = provider_defaults
    return load_settings(_write(tmp_path, {"providers": {"my-ds": provider}}))


def test_disabled_thinking_via_params_drops_reasoning_effort(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        {"params": {"extra_body": {"thinking": {"type": "disabled"}}}},
    )
    config = resolve_config("my-ds", "pro", settings=settings)
    assert config["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in config


def test_capabilities_attached_to_llm_config_as_partial(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        {"capabilities": {"vision": False, "context_window": 128000}},
    )
    config = resolve_config("my-ds", "pro", settings=settings)
    caps = config["capabilities"]
    assert isinstance(caps, ModelCapabilities)
    # config attaches only the explicit fields; the LLM class fills the rest.
    assert caps.vision is False
    assert caps.context_window == 128000
    assert caps.tool_calling is None


def test_capabilities_not_in_llm_config_when_absent(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(tmp_path)
    assert "capabilities" not in resolve_config("my-ds", "pro", settings=settings)


def test_unknown_capability_field_is_rejected(tmp_path):
    with pytest.raises(SettingsError, match="capability"):
        load_settings(
            _write(
                tmp_path,
                {
                    "providers": {
                        "my-ds": {
                            "type": "anthropic_messages",
                            "models": {
                                "pro": {"model_name": "x", "capabilities": {"nope": True}}
                            },
                        }
                    }
                },
            )
        )


def test_capability_wrong_type_is_rejected(tmp_path):
    with pytest.raises(SettingsError, match="boolean"):
        load_settings(
            _write(
                tmp_path,
                {
                    "providers": {
                        "my-ds": {
                            "type": "anthropic_messages",
                            "models": {
                                "pro": {"model_name": "x", "capabilities": {"vision": 1}}
                            },
                        }
                    }
                },
            )
        )


def test_runtime_params_model_overrides_provider_defaults(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        {"token_budget": 50000, "compact_threshold": 0.7, "max_steps": 9},
        provider_defaults={"token_budget": 800000, "compact_threshold": 0.95, "max_steps": 3},
    )
    budget, threshold, max_steps = resolve_runtime_settings("my-ds", settings=settings, model="pro")
    assert (budget, threshold, max_steps) == (50000, 0.7, 9)


def test_runtime_params_fall_back_to_provider_defaults(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        provider_defaults={"token_budget": 800000, "compact_threshold": 0.95, "max_steps": 3},
    )
    assert resolve_runtime_settings("my-ds", settings=settings, model="pro") == (800000, 0.95, 3)


def test_cli_args_override_file_runtime_params(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        {"token_budget": 50000, "compact_threshold": 0.7, "max_steps": 9},
    )
    result = resolve_runtime_settings(
        "my-ds",
        token_budget=123,
        compact_threshold=0.5,
        max_steps=2,
        settings=settings,
        model="pro",
    )
    assert result == (123, 0.5, 2)


def test_runtime_settings_defaults_without_file():
    budget, threshold, max_steps = resolve_runtime_settings("deepseek")
    assert budget == DEFAULT_TOKEN_BUDGETS["deepseek"]
    assert threshold == DEFAULT_COMPACT_THRESHOLD
    assert max_steps is None


def test_invalid_compact_threshold_in_file_is_rejected(tmp_path):
    with pytest.raises(SettingsError, match="between 0 and 1"):
        load_settings(
            _write(
                tmp_path,
                {
                    "providers": {
                        "my-ds": {
                            "type": "anthropic_messages",
                            "models": {
                                "pro": {"model_name": "x", "compact_threshold": 1.5}
                            },
                        }
                    }
                },
            )
        )


def test_resolve_default_headers_uses_configured_user_agent(monkeypatch):
    monkeypatch.setenv("LLM_USER_AGENT", "austere-env")

    assert resolve_default_headers("austere-file") == {"User-Agent": "austere-file"}


def test_resolve_default_headers_uses_llm_user_agent(monkeypatch):
    monkeypatch.setenv("LLM_USER_AGENT", "austere-test")

    assert resolve_default_headers() == {"User-Agent": "austere-test"}


def test_resolve_default_headers_returns_none_without_llm_user_agent(monkeypatch):
    monkeypatch.delenv("LLM_USER_AGENT", raising=False)

    assert resolve_default_headers() is None
