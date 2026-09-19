from __future__ import annotations

from austere.core.tools.contracts.provider import OutputPersistenceKind, RiskLevel, ToolCategory, ToolOutputHandling
from austere.core.tools.implementations.builtins.provider import build_local_provider
from austere.core.tools.implementations.web.web_fetch import WEB_FETCH_SCHEMA, web_fetch
from austere.core.tools.implementations.web.web_search import WEB_SEARCH_SCHEMA, web_search
from austere.core.tools.providers.local import LocalToolProvider

_WEB_FETCH_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.WEB_FETCH)


def build_web_provider() -> LocalToolProvider:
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
            "Fetch webpage content from an HTTP(S) URL with URL-level safeguards "
            "and return Markdown plus diagnostic metadata. "
            "Only webpage content retrieval is supported; direct downloads of PDF files or images are not supported. "
            "This is not a strict SSRF boundary."
        ),
        parameters=WEB_FETCH_SCHEMA,
        func=web_fetch,
        risk=RiskLevel.NETWORK,
        category=ToolCategory.WEB,
        output_handling=_WEB_FETCH_OUTPUT_HANDLING,
    )
    return provider
