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
                            "models": {"pro": {"model_name": "x", "capabilities": {"nope": True}}},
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
                            "models": {"pro": {"model_name": "x", "capabilities": {"vision": 1}}},
                        }
                    }
                },
            )
        )


def test_runtime_params_model_overrides_provider_defaults(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        {"token_budget": 50000, "compact_threshold": 0.7, "max_steps": 9, "retry_delays": [2, 4.5]},
        provider_defaults={
            "token_budget": 800000,
            "compact_threshold": 0.95,
            "max_steps": 3,
            "retry_delays": [10, 10, 10],
        },
    )
    result = resolve_runtime_settings("my-ds", settings=settings, model="pro")
    assert result == (50000, 0.7, 9, (2.0, 4.5))


def test_runtime_params_fall_back_to_provider_defaults(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        provider_defaults={
            "token_budget": 800000,
            "compact_threshold": 0.95,
            "max_steps": 3,
            "retry_delays": [10, 20],
        },
    )
    assert resolve_runtime_settings("my-ds", settings=settings, model="pro") == (
        800000,
        0.95,
        3,
        (10.0, 20.0),
    )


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
    assert result == (123, 0.5, 2, None)


def test_runtime_settings_defaults_without_file():
    budget, threshold, max_steps, retry_delays = resolve_runtime_settings("deepseek")
    assert budget == DEFAULT_TOKEN_BUDGETS["deepseek"]
    assert threshold == DEFAULT_COMPACT_THRESHOLD
    assert max_steps is None
    assert retry_delays is None


def test_retry_delays_do_not_leak_into_generation_params(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(
        tmp_path,
        {"retry_delays": [2, 4]},
        provider_defaults={"retry_delays": [10]},
    )
    config = resolve_config("my-ds", "pro", settings=settings)
    assert "retry_delays" not in config


def test_invalid_retry_delays_in_model_are_rejected(tmp_path):
    # 1e309 overflows to +inf via json.loads and NaN is accepted as a literal;
    # both must be rejected or asyncio.sleep would hang the turn forever.
    for bad in ([], [0], [-1], [True], ["5"], "5", 5, [1e309], [float("nan")]):
        with pytest.raises(SettingsError, match="retry_delays"):
            load_settings(
                _write(
                    tmp_path,
                    {
                        "providers": {
                            "my-ds": {
                                "type": "anthropic_messages",
                                "models": {"pro": {"model_name": "x", "retry_delays": bad}},
                            }
                        }
                    },
                )
            )


def test_invalid_retry_delays_in_provider_defaults_are_rejected(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    for bad in ([0.0], [1e309], [float("nan")]):
        settings = _ds_settings(tmp_path, provider_defaults={"retry_delays": bad})
        with pytest.raises(ValueError, match="retry_delays"):
            resolve_runtime_settings("my-ds", settings=settings, model="pro")


def test_explicit_retry_delays_override_file(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = _ds_settings(tmp_path, {"retry_delays": [9, 9]})
    result = resolve_runtime_settings("my-ds", retry_delays=[1, 2.5], settings=settings, model="pro")
    assert result[3] == (1.0, 2.5)


def test_invalid_explicit_retry_delays_are_rejected():
    for bad in ([], [float("inf")], [float("nan")], [0]):
        with pytest.raises(ValueError, match="retry_delays"):
            resolve_runtime_settings("deepseek", retry_delays=bad)


@pytest.mark.parametrize("bad", [0, -0.1, 1.5, float("nan"), float("inf"), -float("inf"), True, False, "0.5"])
def test_invalid_explicit_compact_threshold_is_rejected(bad):
    with pytest.raises(ValueError, match="compact_threshold"):
        resolve_runtime_settings("deepseek", compact_threshold=bad)


@pytest.mark.parametrize("threshold", [None, 0.001, 0.9, 1])
def test_valid_explicit_compact_threshold(threshold):
    result = resolve_runtime_settings("deepseek", compact_threshold=threshold)
    assert result[1] == (DEFAULT_COMPACT_THRESHOLD if threshold is None else threshold)


@pytest.mark.parametrize("bad", [0, -0.1, 1.5, float("nan"), float("inf"), -float("inf"), True, False, "0.5"])
def test_invalid_provider_default_compact_threshold_is_rejected(tmp_path, clean_env, monkeypatch, bad):
    monkeypatch.setenv("MY_DS_KEY", "test-key")
    settings = _ds_settings(tmp_path, provider_defaults={"compact_threshold": bad})
    with pytest.raises(ValueError, match="compact_threshold.*provider 'my-ds'"):
        resolve_runtime_settings("my-ds", settings=settings, model="pro")


@pytest.mark.parametrize("bad", [0, -0.1, 1.5, float("nan"), float("inf"), -float("inf"), True, False, "0.5"])
def test_invalid_compact_threshold_in_file_is_rejected(tmp_path, bad):
    with pytest.raises(SettingsError, match="compact_threshold"):
        load_settings(
            _write(
                tmp_path,
                {
                    "providers": {
                        "my-ds": {
                            "type": "anthropic_messages",
                            "models": {"pro": {"model_name": "x", "compact_threshold": bad}},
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
