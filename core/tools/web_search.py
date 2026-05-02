def web_search(query: str) -> str:
    """Placeholder for web search. Returns a message indicating the feature is not yet configured."""
    return (
        f"Web search is not configured. Query received: '{query}'. "
        "Set up a search API backend (e.g. SerpAPI, Tavily) to enable this tool."
    )


WEB_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The search query string.",
        },
    },
    "required": ["query"],
}
