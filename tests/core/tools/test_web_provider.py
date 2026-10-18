from __future__ import annotations

import pytest

from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.implementations.web import (
    DeepSeekSearchConfig,
    WebSearchConfig,
    build_search_backend,
    build_web_provider,
)


def _web_search(provider):
    return next(definition for definition in provider.list() if definition.name == "web_search")


def test_web_search_defaults_to_tavily():
    definition = _web_search(build_web_provider())

    assert definition.description == "Search the web using Tavily and return structured results."
    assert set(definition.schema["properties"]) == {"query", "max_results", "include_answer", "search_depth"}
    assert definition.risk == RiskLevel.NETWORK
    assert definition.category == ToolCategory.WEB


def test_web_search_uses_deepseek_schema():
    config = WebSearchConfig(
        backend="deepseek",
        max_results=7,
        deepseek=DeepSeekSearchConfig(api_key_env="MY_DEEPSEEK_KEY"),
    )
    definition = _web_search(build_web_provider(search_config=config))

    assert definition.description.startswith("Search the web using DeepSeek Search")
    assert set(definition.schema["properties"]) == {"query", "max_results"}
    assert definition.schema["additionalProperties"] is False
    assert definition.risk == RiskLevel.NETWORK
    assert definition.category == ToolCategory.WEB


def test_first_party_assembly_forwards_web_search_config(tmp_path):
    config = WebSearchConfig(
        backend="deepseek",
        deepseek=DeepSeekSearchConfig(api_key_env="MY_DEEPSEEK_KEY"),
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(workspace=[str(tmp_path)], web_search_config=config)
    )
    definition = _web_search(provider)

    assert set(definition.schema["properties"]) == {"query", "max_results"}


def test_unknown_web_search_backend_is_rejected():
    with pytest.raises(ValueError, match="unknown web_search backend"):
        build_search_backend(WebSearchConfig(backend="brave"))
