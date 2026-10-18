from __future__ import annotations

import pytest

from austere.app.config import resolve_web_search_config
from austere.app.settings_file import SettingsError, TavilySearchEntry, load_settings
from austere.core.tools.implementations.web.search import TavilySearchConfig
from tests.helpers.settings_file import _write


def test_web_search_absent_returns_defaults(tmp_path):
    settings = load_settings(_write(tmp_path, {}))
    assert settings.web_search is None

    config = resolve_web_search_config(settings)
    assert config.backend == "tavily"
    assert config.max_results == 5
    assert config.tavily.api_key_env == "TAVILY_API_KEY"
    assert config.tavily.base_url == "https://api.tavily.com"
    assert config.tavily.timeout_seconds == 60
    assert config.tavily.include_answer == "basic"
    assert config.tavily.search_depth == "advanced"
    assert config.deepseek.api_key_env == "DEEPSEEK_API_KEY"
    assert config.deepseek.base_url == "https://api.deepseek.com/v1"
    assert config.deepseek.timeout_seconds == 20.0


def test_web_search_parses_full_shape_and_maps_to_core_config(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {
                "web_search": {
                    "backend": "DeepSeek",
                    "max_results": 8,
                    "tavily": {
                        "api_key_env": "MY_TAVILY_KEY",
                        "base_url": "https://tavily.example.com",
                        "timeout_seconds": 12,
                        "include_answer": False,
                        "search_depth": "basic",
                    },
                    "deepseek": {
                        "api_key_env": "MY_DEEPSEEK_KEY",
                        "base_url": "https://deepseek.example.com/v1",
                        "timeout_seconds": 9,
                    },
                }
            },
        )
    )

    entry = settings.web_search
    assert entry is not None
    assert entry.backend == "deepseek"
    assert entry.max_results == 8
    assert entry.tavily is not None and entry.tavily.include_answer is False
    assert entry.tavily.search_depth == "basic"
    assert entry.deepseek is not None and entry.deepseek.api_key_env == "MY_DEEPSEEK_KEY"

    config = resolve_web_search_config(settings)
    assert config.backend == "deepseek"
    assert config.max_results == 8
    assert config.tavily.api_key_env == "MY_TAVILY_KEY"
    assert config.tavily.base_url == "https://tavily.example.com"
    assert config.tavily.timeout_seconds == 12
    assert config.tavily.include_answer is False
    assert config.tavily.search_depth == "basic"
    assert config.deepseek.api_key_env == "MY_DEEPSEEK_KEY"
    assert config.deepseek.base_url == "https://deepseek.example.com/v1"
    assert config.deepseek.timeout_seconds == 9.0


@pytest.mark.parametrize("value, expected", [(1, 1), (60, 60), (120, 120), (60.0, 60)])
def test_tavily_timeout_accepts_supported_values(tmp_path, value, expected):
    settings = load_settings(_write(tmp_path, {"web_search": {"tavily": {"timeout_seconds": value}}}))
    config = resolve_web_search_config(settings)

    assert settings.web_search.tavily.timeout_seconds == expected
    assert config.tavily.timeout_seconds == expected


def test_web_search_backend_only_uses_defaults(tmp_path):
    settings = load_settings(_write(tmp_path, {"web_search": {"backend": "deepseek"}}))
    config = resolve_web_search_config(settings)

    assert config.backend == "deepseek"
    assert config.tavily == TavilySearchConfig()
    assert config.deepseek.api_key_env == "DEEPSEEK_API_KEY"


@pytest.mark.parametrize(
    "section",
    [
        "not-an-object",
        {"backend": "brave"},
        {"max_results": 0},
        {"max_results": 11},
        {"max_results": True},
        {"max_results": "5"},
        {"tavily": "not-an-object"},
        {"tavily": {"api_key_env": ""}},
        {"tavily": {"api_key": "   "}},
        {"tavily": {"timeout_seconds": 0}},
        {"tavily": {"timeout_seconds": -1}},
        {"tavily": {"timeout_seconds": 0.5}},
        {"tavily": {"timeout_seconds": 12.9}},
        {"tavily": {"timeout_seconds": 121}},
        {"tavily": {"timeout_seconds": 180}},
        {"tavily": {"timeout_seconds": True}},
        {"tavily": {"timeout_seconds": "fast"}},
        {"tavily": {"timeout_seconds": float("nan")}},
        {"tavily": {"timeout_seconds": float("inf")}},
        {"tavily": {"base_url": "ftp://example.com"}},
        {"tavily": {"base_url": "https://"}},
        {"tavily": {"base_url": "https://user:pass@example.com"}},
        {"tavily": {"base_url": "https://example.com/?q=1"}},
        {"tavily": {"base_url": "https://example.com/#frag"}},
        {"tavily": {"include_answer": "yes"}},
        {"tavily": {"include_answer": 1}},
        {"tavily": {"search_depth": "deep"}},
        {"tavily": {"search_depth": 1}},
        {"deepseek": "not-an-object"},
        {"deepseek": {"api_key_env": ""}},
        {"deepseek": {"api_key": "   "}},
        {"deepseek": {"base_url": "not-a-url"}},
        {"deepseek": {"timeout_seconds": 0}},
    ],
)
def test_web_search_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError):
        load_settings(_write(tmp_path, {"web_search": section}))


def test_inline_api_keys_are_not_in_repr():
    assert "secret" not in repr(TavilySearchEntry(api_key="secret"))
    assert "secret" not in repr(TavilySearchConfig(api_key="secret"))
