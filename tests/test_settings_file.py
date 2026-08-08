from __future__ import annotations

import json

import pytest

from austere.app.config import (
    DEFAULT_COMPACT_THRESHOLD,
    DEFAULT_TOKEN_BUDGETS,
    resolve_config,
    resolve_model_name,
    resolve_runtime_settings,
    resolve_sandbox_writable,
    resolve_subagent_selection,
    resolve_token_budget,
)
from austere.app.settings_file import (
    SettingsError,
    load_settings,
    resolve_api_key,
)
from austere.core.llm.base import resolve_default_headers
from austere.core.llm.capabilities import ModelCapabilities


def _write(tmp_path, data: dict):
    path = tmp_path / "setting.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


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


def test_openrouter_preset_can_omit_type_and_base_url(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "active": {"provider": "openrouter", "model": "sonnet"},
                "providers": {
                    "openrouter": {
                        "preset": "openrouter",
                        "models": {"sonnet": {"model_name": "anthropic/claude-sonnet-4"}},
                    }
                },
            },
        )
    )

    config = resolve_config("openrouter", None, settings=settings)

    assert config["provider"] == "openrouter"
    assert config["model_name"] == "anthropic/claude-sonnet-4"
    assert config["base_url"] == "https://openrouter.ai/api/v1"
    assert config["api_key"] == "secret"
    assert config["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert config["openrouter_session"] is True


def test_openrouter_preset_accepts_matching_type(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "or": {
                        "preset": "openrouter",
                        "type": "chat_completions",
                        "models": {"m": {"model_name": "model"}},
                    }
                }
            },
        )
    )

    assert settings.provider("or").type == "chat_completions"
    assert settings.provider("or").preset == "openrouter"


def test_openrouter_preset_rejects_mismatched_type(tmp_path):
    with pytest.raises(SettingsError, match="requires type"):
        load_settings(
            _write(
                tmp_path,
                {
                    "providers": {
                        "or": {
                            "preset": "openrouter",
                            "type": "openai_responses",
                            "models": {"m": {"model_name": "model"}},
                        }
                    }
                },
            )
        )


def test_openrouter_preset_merges_nested_extra_body(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "or": {
                        "preset": "openrouter",
                        "defaults": {"extra_body": {"provider": {"order": ["anthropic"]}}},
                        "models": {
                            "sonnet": {
                                "model_name": "anthropic/claude-sonnet-4",
                                "params": {"extra_body": {"transforms": ["middle-out"]}},
                            }
                        },
                    }
                }
            },
        )
    )

    config = resolve_config("or", "sonnet", settings=settings)

    assert config["extra_body"] == {
        "reasoning": {"effort": "medium"},
        "provider": {"order": ["anthropic"]},
        "transforms": ["middle-out"],
    }


def test_openrouter_model_params_can_override_nested_reasoning_effort(
    tmp_path, clean_env, monkeypatch
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "or": {
                        "preset": "openrouter",
                        "models": {
                            "m": {
                                "model_name": "model",
                                "params": {"extra_body": {"reasoning": {"effort": "high"}}},
                            }
                        },
                    }
                }
            },
        )
    )

    assert resolve_config("or", "m", settings=settings)["extra_body"]["reasoning"]["effort"] == "high"


def test_openrouter_session_can_be_disabled(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "or": {
                        "preset": "openrouter",
                        "preset_options": {"openrouter_session": False},
                        "models": {"m": {"model_name": "model"}},
                    }
                }
            },
        )
    )

    assert resolve_config("or", "m", settings=settings)["openrouter_session"] is False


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


# ── safety_review section ─────────────────────────────────────────────────────

_SAFETY_PROVIDERS = {
    "my-ds": {
        "type": "anthropic_messages",
        "models": {"mini": {"model_name": "small-model"}},
    }
}


def test_safety_review_absent_is_none(tmp_path):
    settings = load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS}))
    assert settings.safety_review is None


def test_safety_review_parses_full_shape(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": _SAFETY_PROVIDERS,
                "safety_review": {"provider": "my-ds", "model": "mini", "timeout_seconds": 8},
            },
        )
    )
    assert settings.safety_review.provider == "my-ds"
    assert settings.safety_review.model == "mini"
    assert settings.safety_review.timeout_seconds == 8.0


def test_safety_review_allows_builtin_preset_provider(tmp_path):
    settings = load_settings(
        _write(tmp_path, {"safety_review": {"provider": "deepseek"}})
    )
    assert settings.safety_review.provider == "deepseek"
    assert settings.safety_review.model is None
    assert settings.safety_review.timeout_seconds is None


@pytest.mark.parametrize(
    "section",
    [
        "not-an-object",
        {},
        {"provider": "nope"},
        {"provider": "my-ds", "model": "missing-model"},
        {"provider": "my-ds", "timeout_seconds": 0},
        {"provider": "my-ds", "timeout_seconds": -1},
        {"provider": "my-ds", "timeout_seconds": True},
        {"provider": "my-ds", "timeout_seconds": "fast"},
    ],
)
def test_safety_review_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError):
        load_settings(
            _write(tmp_path, {"providers": _SAFETY_PROVIDERS, "safety_review": section})
        )


# ── subagent section ──────────────────────────────────────────────────────────


def test_subagent_absent_is_none(tmp_path):
    settings = load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS}))
    assert settings.subagent is None


def test_subagent_parses_full_shape(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": _SAFETY_PROVIDERS,
                "subagent": {
                    "provider": "my-ds",
                    "model": "mini",
                    "max_steps": 120,
                    "timeout_seconds": 300,
                    "max_concurrent": 2,
                },
            },
        )
    )
    assert settings.subagent.provider == "my-ds"
    assert settings.subagent.model == "mini"
    assert settings.subagent.max_steps == 120
    assert settings.subagent.timeout_seconds == 300.0
    assert settings.subagent.max_concurrent == 2


def test_subagent_allows_budget_only_section(tmp_path):
    # Unlike safety_review, provider is optional: budget knobs alone are valid
    # and the model selection falls back to inheritance.
    settings = load_settings(_write(tmp_path, {"subagent": {"max_steps": 80}}))
    assert settings.subagent.provider is None
    assert settings.subagent.model is None
    assert settings.subagent.max_steps == 80


@pytest.mark.parametrize(
    "section",
    [
        "not-an-object",
        {"provider": ""},
        {"provider": "nope"},
        {"provider": "my-ds", "model": "missing-model"},
        {"model": "mini"},
        {"max_steps": 0},
        {"max_steps": -3},
        {"max_steps": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": -1},
        {"timeout_seconds": True},
        {"timeout_seconds": "slow"},
        {"max_concurrent": 0},
        {"max_concurrent": -1},
        {"max_concurrent": True},
    ],
)
def test_subagent_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError):
        load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS, "subagent": section}))


def test_resolve_subagent_selection_inherits_without_section(tmp_path):
    settings = load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS}))

    assert resolve_subagent_selection(
        settings, parent_provider="deepseek", parent_model="chat"
    ) == ("deepseek", "chat")
    assert resolve_subagent_selection(
        None, parent_provider="deepseek", parent_model=None
    ) == ("deepseek", None)


def test_resolve_subagent_max_concurrent_defaults_and_override(tmp_path):
    from austere.app.subagent import DEFAULT_SUBAGENT_MAX_CONCURRENT, resolve_subagent_max_concurrent

    assert resolve_subagent_max_concurrent(None) == DEFAULT_SUBAGENT_MAX_CONCURRENT
    without = load_settings(_write(tmp_path, {"subagent": {"max_steps": 80}}))
    assert resolve_subagent_max_concurrent(without) == DEFAULT_SUBAGENT_MAX_CONCURRENT
    with_cap = load_settings(_write(tmp_path, {"subagent": {"max_concurrent": 2}}))
    assert resolve_subagent_max_concurrent(with_cap) == 2


def test_resolve_subagent_selection_replaces_pair_wholesale(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {"providers": _SAFETY_PROVIDERS, "subagent": {"provider": "my-ds"}},
        )
    )

    # The parent's model alias must not leak across providers.
    assert resolve_subagent_selection(
        settings, parent_provider="deepseek", parent_model="chat"
    ) == ("my-ds", None)


def test_load_settings_sandbox_section_defaults_to_none(tmp_path):
    settings = load_settings(_write(tmp_path, {}))
    assert settings is not None
    assert settings.sandbox is None


def test_load_settings_parses_sandbox_writable(tmp_path):
    settings = load_settings(_write(tmp_path, {"sandbox": {"writable": ["~/.gradle", "/opt/cache"]}}))
    assert settings is not None
    assert settings.sandbox is not None
    assert settings.sandbox.writable == ("~/.gradle", "/opt/cache")


def test_load_settings_sandbox_section_allows_missing_writable(tmp_path):
    settings = load_settings(_write(tmp_path, {"sandbox": {}}))
    assert settings.sandbox is not None
    assert settings.sandbox.writable == ()


@pytest.mark.parametrize(
    "sandbox_raw",
    [
        "not-an-object",
        {"writable": "not-a-list"},
        {"writable": [123]},
        {"writable": [""]},
        {"writable": ["  "]},
    ],
)
def test_load_settings_rejects_malformed_sandbox_section(tmp_path, sandbox_raw):
    with pytest.raises(SettingsError, match="sandbox"):
        load_settings(_write(tmp_path, {"sandbox": sandbox_raw}))


def test_resolve_sandbox_writable_precedence(tmp_path):
    settings = load_settings(_write(tmp_path, {"sandbox": {"writable": ["/from/file"]}}))

    # CLI overrides the file list as a whole; [] clears it; None falls through.
    assert resolve_sandbox_writable(["/from/cli"], settings) == ["/from/cli"]
    assert resolve_sandbox_writable([], settings) == []
    assert resolve_sandbox_writable(None, settings) == ["/from/file"]
    assert resolve_sandbox_writable(None, None) == []
