from __future__ import annotations

import pytest

from austere.app.config import (
    resolve_config,
    resolve_model_name,
    resolve_token_budget,
)
from austere.app.settings_file import (
    SettingsError,
    load_settings,
)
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


def test_resolve_config_file_alias_maps_type_and_seeds_params(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "base_url": "https://example.test/v1",
                        "api_key_env": "MY_DS_KEY",
                        "models": {
                            "pro": {
                                "model_name": "deepseek-v4-pro",
                                "params": {"temperature": 0.15, "reasoning_effort": "max"},
                            }
                        },
                    }
                }
            },
        )
    )
    config = resolve_config("my-ds", "pro", settings=settings)
    assert config["provider"] == "anthropic_messages"  # adapter kind, not the alias
    assert config["model_name"] == "deepseek-v4-pro"
    assert config["api_key"] == "secret"
    assert config["base_url"] == "https://example.test/v1"
    assert config["temperature"] == 0.15
    assert config["reasoning_effort"] == "max"  # from file params


def test_resolve_config_includes_file_llm_user_agent(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "llm_user_agent": "austere-file/1.0",
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "models": {"pro": {"model_name": "deepseek-v4-pro"}},
                    }
                },
            },
        )
    )

    config = resolve_config("my-ds", "pro", settings=settings)

    assert config["llm_user_agent"] == "austere-file/1.0"


def test_file_params_win_and_generation_env_is_ignored(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    # Parameter-class env vars are abolished: this must NOT affect the result.
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "high")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "models": {
                            "pro": {
                                "model_name": "deepseek-v4-pro",
                                "params": {"reasoning_effort": "max"},
                            }
                        },
                    }
                }
            },
        )
    )
    config = resolve_config("my-ds", "pro", settings=settings)
    assert config["reasoning_effort"] == "max"  # file params win; env is ignored


def test_resolve_uses_active_when_model_omitted(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "active": {"provider": "my-ds", "model": "flash"},
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "defaults": {"token_budget": 555},
                        "models": {
                            "pro": {"model_name": "deepseek-v4-pro"},
                            "flash": {"model_name": "deepseek-v4-flash"},
                        },
                    }
                },
            },
        )
    )
    assert resolve_model_name("my-ds", None, settings) == "deepseek-v4-flash"
    assert resolve_token_budget("my-ds", None, settings, None) == 555


def test_resolve_config_unknown_model_alias_errors(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "models": {"pro": {"model_name": "deepseek-v4-pro"}},
                    }
                }
            },
        )
    )
    with pytest.raises(ValueError):
        resolve_config("my-ds", "ghost", settings=settings)


def _alias_with_env(tmp_path, env_name="MY_DS_KEY", inline=None):
    provider = {
        "type": "anthropic_messages",
        "api_key_env": env_name,
        "models": {"pro": {"model_name": "deepseek-v4-pro"}},
    }
    if inline is not None:
        provider["api_key"] = inline
    return load_settings(_write(tmp_path, {"providers": {"my-ds": provider}}))


def test_missing_alias_env_does_not_fall_back_to_builtin_key(tmp_path, clean_env, monkeypatch):
    # The adapter's vendor env key IS set, proving env_missing does not borrow it.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "builtin-key")
    monkeypatch.delenv("MY_DS_KEY", raising=False)
    settings = _alias_with_env(tmp_path)
    with pytest.raises(RuntimeError, match="MY_DS_KEY"):
        resolve_config("my-ds", "pro", settings=settings)


def test_missing_alias_env_uses_inline_fallback(tmp_path, clean_env, monkeypatch):
    monkeypatch.delenv("MY_DS_KEY", raising=False)
    settings = _alias_with_env(tmp_path, inline="inline-key")
    config = resolve_config("my-ds", "pro", settings=settings)
    assert config["api_key"] == "inline-key"


def test_unconfigured_alias_falls_back_to_adapter_vendor_key(tmp_path, clean_env, monkeypatch):
    # No api_key_env and no inline key: the adapter's vendor env var is the fallback
    # (anthropic_messages -> ANTHROPIC_API_KEY).
    monkeypatch.setenv("ANTHROPIC_API_KEY", "builtin-key")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "models": {"pro": {"model_name": "deepseek-v4-pro"}},
                    }
                }
            },
        )
    )
    config = resolve_config("my-ds", "pro", settings=settings)
    assert config["api_key"] == "builtin-key"


def test_chat_completions_requires_base_url(tmp_path):
    with pytest.raises(SettingsError, match="base_url"):
        load_settings(
            _write(
                tmp_path,
                {"providers": {"x": {"type": "chat_completions", "models": {"m": {"model_name": "y"}}}}},
            )
        )


def test_chat_completions_unconfigured_api_key_errors(tmp_path, clean_env, monkeypatch):
    # chat_completions has no canonical vendor env var, so an alias with no
    # api_key_env / api_key cannot silently borrow a built-in key.
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "custom": {
                        "type": "chat_completions",
                        "base_url": "https://my-endpoint.test/v1",
                        "models": {"m": {"model_name": "custom-model"}},
                    }
                }
            },
        )
    )
    with pytest.raises(RuntimeError, match="chat_completions"):
        resolve_config("custom", "m", settings=settings)


def test_chat_completions_resolves_base_url_and_dispatch_type(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("CUSTOM_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "custom": {
                        "type": "chat_completions",
                        "base_url": "https://my-endpoint.test/v1",
                        "api_key_env": "CUSTOM_KEY",
                        "models": {"m": {"model_name": "custom-model", "params": {"temperature": 0.4}}},
                    }
                }
            },
        )
    )
    config = resolve_config("custom", "m", settings=settings)
    assert config["provider"] == "chat_completions"
    assert config["base_url"] == "https://my-endpoint.test/v1"
    assert config["api_key"] == "secret"
    assert config["temperature"] == 0.4


def test_disabled_provider_is_rejected(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "enabled": False,
                        "api_key_env": "MY_DS_KEY",
                        "models": {"pro": {"model_name": "deepseek-v4-pro"}},
                    }
                }
            },
        )
    )
    with pytest.raises(ValueError, match="disabled"):
        resolve_config("my-ds", "pro", settings=settings)


def test_disabled_model_via_explicit_alias_is_rejected(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "models": {
                            "pro": {"model_name": "deepseek-v4-pro", "enabled": False},
                        },
                    }
                }
            },
        )
    )
    with pytest.raises(ValueError, match="disabled"):
        resolve_config("my-ds", "pro", settings=settings)


def test_disabled_model_via_active_is_rejected(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "active": {"provider": "my-ds", "model": "pro"},
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "models": {
                            "pro": {"model_name": "deepseek-v4-pro", "enabled": False},
                            "flash": {"model_name": "deepseek-v4-flash"},
                        },
                    }
                },
            },
        )
    )
    # active.model names a disabled model: reject rather than silently substitute.
    with pytest.raises(ValueError, match="disabled"):
        resolve_config("my-ds", None, settings=settings)


def test_default_model_skips_disabled(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("MY_DS_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "my-ds": {
                        "type": "anthropic_messages",
                        "api_key_env": "MY_DS_KEY",
                        "models": {
                            "pro": {"model_name": "deepseek-v4-pro", "enabled": False},
                            "flash": {"model_name": "deepseek-v4-flash"},
                        },
                    }
                }
            },
        )
    )
    # No explicit model and no active: fall through to the first enabled model.
    config = resolve_config("my-ds", None, settings=settings)
    assert config["model_name"] == "deepseek-v4-flash"


def test_builtin_path_unaffected_by_settings_object(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    settings = load_settings(
        _write(
            tmp_path,
            {"providers": {"my-ds": {"type": "anthropic_messages", "models": {"m": {"model_name": "x"}}}}},
        )
    )
    # 'deepseek' is a built-in name, not the file alias, so file is ignored here.
    config = resolve_config("deepseek", None, settings=settings)
    assert config["model_name"] == "deepseek-v4-pro"
    assert config["extra_body"] == {"thinking": {"type": "enabled"}}
    assert config["reasoning_effort"] == "high"
