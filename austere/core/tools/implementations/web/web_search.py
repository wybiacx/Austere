from __future__ import annotations

from collections.abc import Callable
from typing import Any

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.web.search import (
    DEFAULT_MAX_RESULTS,
    SearchResponse,
    SearchResult,
    TavilySearchConfig,
    clamp_max_results,
    error_result,
    format_search_response,
    resolve_search_api_key,
    safe_request_error,
)

_MAX_SEARCH_QUERY_CHARS = 500

WEB_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Search query string. Limited to 500 characters.",
        },
        "max_results": {
            "type": "integer",
            "description": "Maximum result count, clamped to 1..10.",
        },
        "include_answer": {
            "type": "string",
            "description": "Tavily answer mode: basic or advanced.",
            "enum": ["basic", "advanced"],
        },
        "search_depth": {
            "type": "string",
            "description": "Tavily search depth: basic or advanced.",
            "enum": ["basic", "advanced"],
        },
    },
    "required": ["query"],
}


def _get_tavily_client(api_key: str, *, base_url: str, timeout: int):
    try:
        from tavily import TavilyClient
    except Exception as exc:
        raise ImportError("Tavily search client is unavailable") from exc

    return TavilyClient(api_key=api_key, base_url=base_url, timeout=timeout)


def _tavily_response(payload: Any) -> SearchResponse:
    if not isinstance(payload, dict):
        raise ValueError("Tavily returned a non-object response")
    raw_results = payload.get("results", [])
    if raw_results is None:
        raw_results = []
    if not isinstance(raw_results, list):
        raise ValueError("Tavily returned a non-list 'results' field")

    results: list[SearchResult] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        url = item.get("url")
        content = item.get("content")
        results.append(
            SearchResult(
                title=str(title) if title else "(no title)",
                url=str(url) if url else "",
                text=str(content) if content else "",
            )
        )

    answer = payload.get("answer")
    return SearchResponse(answer=str(answer) if answer else None, results=results)


class TavilySearchBackend:
    name = "tavily"
    schema = WEB_SEARCH_SCHEMA
    description = "Search the web using Tavily and return structured results."

    def __init__(
        self,
        config: TavilySearchConfig | None = None,
        *,
        default_max_results: int = DEFAULT_MAX_RESULTS,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config if config is not None else TavilySearchConfig()
        self.default_max_results = default_max_results
        self._client_factory = client_factory or _get_tavily_client

    def search(
        self,
        query: str,
        max_results: int | None = None,
        include_answer: str | None = None,
        search_depth: str | None = None,
    ) -> ToolResult:
        if not isinstance(query, str) or not query.strip():
            return error_result("query is required")
        query = query.strip()
        if len(query) > _MAX_SEARCH_QUERY_CHARS:
            return error_result(f"query exceeds {_MAX_SEARCH_QUERY_CHARS} characters")

        limit = clamp_max_results(max_results, self.default_max_results)

        answer_mode: str | bool = include_answer if include_answer is not None else self.config.include_answer
        if answer_mode is True:
            answer_mode = "basic"
        if answer_mode is not False and answer_mode not in {"basic", "advanced"}:
            return error_result("include_answer must be one of basic, advanced")

        depth = search_depth if search_depth is not None else self.config.search_depth
        if depth not in {"basic", "advanced"}:
            return error_result("search_depth must be one of basic, advanced")

        api_key = resolve_search_api_key(self.config.api_key_env, self.config.api_key)
        if not api_key:
            return error_result(f"web search failed: {self.config.api_key_env} not found in environment")

        try:
            client = self._client_factory(
                api_key,
                base_url=self.config.base_url,
                timeout=self.config.timeout_seconds,
            )
            payload = client.search(
                query=query,
                max_results=limit,
                include_answer=answer_mode,
                search_depth=depth,
            )
        except Exception as exc:
            return error_result(safe_request_error("web search failed", exc))

        try:
            response = _tavily_response(payload)
        except Exception as exc:
            return error_result(f"web search failed: {exc}")

        return ToolResult(status="ok", text=format_search_response(response))


def web_search(
    query: str,
    max_results: int = DEFAULT_MAX_RESULTS,
    include_answer: str = "basic",
    search_depth: str = "advanced",
) -> str:
    """Backward-compatible module-level entry point for direct callers.

    The registered tool uses :class:`TavilySearchBackend` so omitted arguments
    can fall back to setting.json defaults; this wrapper keeps its historical
    defaults for callers that import it directly.
    """
    return (
        TavilySearchBackend()
        .search(
            query=query,
            max_results=max_results,
            include_answer=include_answer,
            search_depth=search_depth,
        )
        .text
    )
