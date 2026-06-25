from __future__ import annotations

import json
import os

_MAX_SEARCH_QUERY_CHARS = 500
_MAX_SEARCH_RESULTS = 10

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


def _get_tavily_client():
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("TAVILY_API_KEY not found in environment")

    try:
        from tavily import TavilyClient
    except Exception as exc:
        raise RuntimeError(f"failed to import TavilyClient: {exc}") from exc

    return TavilyClient(api_key)


def web_search(
    query: str,
    max_results: int = 5,
    include_answer: str = "basic",
    search_depth: str = "advanced",
) -> str:
    query = query.strip()
    if not query:
        return "Error: query is required"
    if len(query) > _MAX_SEARCH_QUERY_CHARS:
        return f"Error: query exceeds {_MAX_SEARCH_QUERY_CHARS} characters"
    if include_answer not in {"basic", "advanced"}:
        return "Error: include_answer must be one of basic, advanced"
    if search_depth not in {"basic", "advanced"}:
        return "Error: search_depth must be one of basic, advanced"

    max_results = max(1, min(max_results, _MAX_SEARCH_RESULTS))

    try:
        client = _get_tavily_client()
        response = client.search(
            query=query,
            max_results=max_results,
            include_answer=include_answer,
            search_depth=search_depth,
        )
    except Exception as exc:
        return f"Error: web search failed: {exc}"

    parts: list[str] = []

    answer = response.get("answer")
    if answer:
        parts.append(f"[Answer]\n{answer}")

    results = response.get("results", [])
    if results:
        lines = []
        for i, result in enumerate(results, 1):
            title = result.get("title", "(no title)")
            url = result.get("url", "")
            content = result.get("content", "")
            lines.append(f"{i}. {title}\n   URL: {url}\n   {content}")
        parts.append("[Results]\n" + "\n".join(lines))

    if parts:
        return "\n\n".join(parts)
    return json.dumps(response, ensure_ascii=False, indent=2, sort_keys=True)
