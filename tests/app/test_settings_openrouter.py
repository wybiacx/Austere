from __future__ import annotations

import pytest

from austere.app.config import (
    resolve_config,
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
