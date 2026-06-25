from __future__ import annotations

from austere.core.tools.builtins.provider import build_local_provider
from austere.core.tools.metadata import TOOL_CATEGORY
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.web.web_fetch import WEB_FETCH_SCHEMA, web_fetch
from austere.core.tools.web.web_search import WEB_SEARCH_SCHEMA, web_search

_CATEGORY_METADATA = {TOOL_CATEGORY: "web"}


def build_web_provider() -> LocalToolProvider:
    provider = build_local_provider(provider_name="first_party", enabled_tools=())
    provider.register(
        name="web_search",
        description="Search the web using Tavily and return structured results.",
        parameters=WEB_SEARCH_SCHEMA,
        func=web_search,
        risk=RiskLevel.NETWORK,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        name="web_fetch",
        description=(
            "Fetch an HTTP(S) URL with URL-level safeguards and return Markdown plus diagnostic metadata. "
            "This is not a strict SSRF boundary."
        ),
        parameters=WEB_FETCH_SCHEMA,
        func=web_fetch,
        risk=RiskLevel.NETWORK,
        metadata=_CATEGORY_METADATA,
    )
    return provider
