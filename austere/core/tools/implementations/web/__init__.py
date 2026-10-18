from austere.core.tools.implementations.web.deepseek_search import (
    DEEPSEEK_SEARCH_SCHEMA,
    DeepSeekSearchBackend,
)
from austere.core.tools.implementations.web.instruction import web_tools_instruction
from austere.core.tools.implementations.web.provider import build_search_backend, build_web_provider
from austere.core.tools.implementations.web.query import WebFetchService
from austere.core.tools.implementations.web.search import (
    DEFAULT_MAX_RESULTS,
    DeepSeekSearchConfig,
    TavilySearchConfig,
    WebSearchConfig,
)
from austere.core.tools.implementations.web.web_fetch import WEB_FETCH_SCHEMA
from austere.core.tools.implementations.web.web_search import (
    WEB_SEARCH_SCHEMA,
    TavilySearchBackend,
    web_search,
)

__all__ = [
    "DEFAULT_MAX_RESULTS",
    "DEEPSEEK_SEARCH_SCHEMA",
    "WEB_FETCH_SCHEMA",
    "WEB_SEARCH_SCHEMA",
    "DeepSeekSearchBackend",
    "DeepSeekSearchConfig",
    "TavilySearchBackend",
    "TavilySearchConfig",
    "WebFetchService",
    "WebSearchConfig",
    "build_search_backend",
    "build_web_provider",
    "web_search",
    "web_tools_instruction",
]
