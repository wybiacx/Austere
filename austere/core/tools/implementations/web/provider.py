from __future__ import annotations

from austere.core.tools.contracts.provider import OutputPersistenceKind, RiskLevel, ToolCategory, ToolOutputHandling
from austere.core.tools.implementations.builtins.provider import build_local_provider
from austere.core.tools.implementations.web.deepseek_search import DeepSeekSearchBackend
from austere.core.tools.implementations.web.query import WebFetchService
from austere.core.tools.implementations.web.search import SearchBackend, WebSearchConfig
from austere.core.tools.implementations.web.web_fetch import WEB_FETCH_SCHEMA
from austere.core.tools.implementations.web.web_search import TavilySearchBackend
from austere.core.tools.providers.local import LocalToolProvider

_WEB_FETCH_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.WEB_FETCH)


def build_search_backend(config: WebSearchConfig) -> SearchBackend:
    if config.backend == "tavily":
        return TavilySearchBackend(config.tavily, default_max_results=config.max_results)
    if config.backend == "deepseek":
        return DeepSeekSearchBackend(config.deepseek, default_max_results=config.max_results)
    raise ValueError(f"unknown web_search backend: {config.backend!r}")


def build_web_provider(
    service: WebFetchService | None = None,
    search_config: WebSearchConfig | None = None,
    search_backend: SearchBackend | None = None,
) -> LocalToolProvider:
    service = service if service is not None else WebFetchService()
    backend = (
        search_backend
        if search_backend is not None
        else build_search_backend(search_config if search_config is not None else WebSearchConfig())
    )
    provider = build_local_provider(provider_name="first_party", enabled_tools=())
    provider.register(
        name="web_search",
        description=backend.description,
        parameters=backend.schema,
        func=backend.search,
        risk=RiskLevel.NETWORK,
        category=ToolCategory.WEB,
    )
    provider.register(
        name="web_fetch",
        description=(
            "Answer a self-contained question from a known HTTP(S) page or text URL. "
            "Supports local, intranet and public hosts, preserving the URL's HTTP or HTTPS scheme. "
            "Follows same-host redirects; a different host requires an explicit fetch. "
            "Reuses per-run cached material; an isolated reader answers your question from the content. "
            "PDFs, images and local files are unsupported."
        ),
        parameters=WEB_FETCH_SCHEMA,
        func=service.web_fetch,
        risk=RiskLevel.NETWORK,
        category=ToolCategory.WEB,
        output_handling=_WEB_FETCH_OUTPUT_HANDLING,
    )
    return provider
