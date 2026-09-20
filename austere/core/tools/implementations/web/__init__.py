from austere.core.tools.implementations.web.instruction import web_tools_instruction
from austere.core.tools.implementations.web.provider import build_web_provider
from austere.core.tools.implementations.web.query import WebFetchService
from austere.core.tools.implementations.web.web_fetch import WEB_FETCH_SCHEMA
from austere.core.tools.implementations.web.web_search import WEB_SEARCH_SCHEMA, web_search

__all__ = [
    "WEB_FETCH_SCHEMA",
    "WEB_SEARCH_SCHEMA",
    "build_web_provider",
    "WebFetchService",
    "web_search",
    "web_tools_instruction",
]
