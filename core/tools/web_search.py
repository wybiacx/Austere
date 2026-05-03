import os
import json

from tavily import TavilyClient


def _get_client() -> TavilyClient:
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("TAVILY_API_KEY not found in environment")
    return TavilyClient(api_key)


def web_search(query: str, max_results: int = 5, include_answer: str = "basic", search_depth: str = "advanced") -> str:
    """Search the web using Tavily and return structured results."""
    try:
        client = _get_client()
        response = client.search(
            query=query,
            max_results=max_results,
            include_answer=include_answer,
            search_depth=search_depth,
        )
    except Exception as e:
        return f"Error: web search failed: {e}"

    parts = []

    answer = response.get("answer")
    if answer:
        parts.append(f"[Answer]\n{answer}")

    results = response.get("results", [])
    if results:
        lines = []
        for i, r in enumerate(results, 1):
            title = r.get("title", "(no title)")
            url = r.get("url", "")
            content = r.get("content", "")
            lines.append(f"{i}. {title}\n   URL: {url}\n   {content}")
        parts.append("[Results]\n" + "\n".join(lines))

    if not parts:
        return json.dumps(response, ensure_ascii=False, indent=2)

    return "\n\n".join(parts)


WEB_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The search query string.",
        },
        "max_results": {
            "type": "integer",
            "description": "Maximum number of results to return (default 5).",
        },
        "include_answer": {
            "type": "string",
            "enum": ["basic", "advanced"],
            "description": "Generate an AI answer summarizing the results. 'basic' for concise, 'advanced' for detailed (default 'basic').",
        },
        "search_depth": {
            "type": "string",
            "enum": ["basic", "advanced"],
            "description": "Search depth. 'basic' is faster, 'advanced' is more thorough (default 'advanced').",
        },
    },
    "required": ["query"],
}
