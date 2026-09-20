from __future__ import annotations

from austere.core.tools.contracts.provider import OutputPersistenceKind, RiskLevel, ToolCategory, ToolOutputHandling
from austere.core.tools.implementations.builtins.provider import build_local_provider
from austere.core.tools.implementations.web.query import WebFetchService
from austere.core.tools.implementations.web.web_fetch import WEB_FETCH_SCHEMA
from austere.core.tools.implementations.web.web_search import WEB_SEARCH_SCHEMA, web_search
from austere.core.tools.providers.local import LocalToolProvider

_WEB_FETCH_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.WEB_FETCH)


def build_web_provider(service: WebFetchService | None = None) -> LocalToolProvider:
    service = service if service is not None else WebFetchService()
    provider = build_local_provider(provider_name="first_party", enabled_tools=())
    provider.register(
        name="web_search",
        description="Search the web using Tavily and return structured results.",
        parameters=WEB_SEARCH_SCHEMA,
        func=web_search,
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
