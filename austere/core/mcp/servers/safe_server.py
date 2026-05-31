"""
MCP server for safe tools: calculator, get_current_time, web_search,
text_count, regex_match, json_parse, date_math, hash_text.

These tools avoid filesystem/shell side effects and are computationally bounded
except web_search, which performs a read-only Tavily API request.
Core tool logic lives in austere.core.tools.shared; this module only provides the
MCP FastMCP wrappers.
"""

import os
from datetime import UTC, datetime

from mcp.server.fastmcp import FastMCP

from austere.core.tools.shared.calc import calculator
from austere.core.tools.shared.regex import regex_match as _regex_match
from austere.core.tools.shared.text_utils import (
    date_math as _date_math,
)
from austere.core.tools.shared.text_utils import (
    hash_text as _hash_text,
)
from austere.core.tools.shared.text_utils import (
    json_parse as _json_parse,
)
from austere.core.tools.shared.text_utils import (
    text_count as _text_count,
)

mcp = FastMCP("safe-tools", log_level="WARNING")

_MAX_SEARCH_QUERY_CHARS = 500
_MAX_SEARCH_RESULTS = 10


# ── safe tools (delegating to shared) ──────────────────────────────────────────────


@mcp.tool()
def calculate(expression: str) -> str:
    """Safely evaluate a mathematical expression over a restricted AST evaluator.

    Supports arithmetic (+, -, *, /, **, %), comparisons (>, <, ==),
    math module functions (sqrt, log, sin, cos, etc.), and builtins like
    sum/min/max/round. Returns the result as a string.
    """
    return calculator(expression)


@mcp.tool()
def get_current_time(format: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    """Get the current UTC date and time. Accepts an optional strftime format string."""
    now = datetime.now(tz=UTC)
    return now.strftime(format)


# ── web_search (unique to MCP, not in builtins) ────────────────────────────────────


def _get_tavily_client():
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("TAVILY_API_KEY not found in environment")

    try:
        from tavily import TavilyClient
    except Exception as exc:
        raise RuntimeError(f"failed to import TavilyClient: {exc}") from exc

    return TavilyClient(api_key)


@mcp.tool()
def web_search(
    query: str,
    max_results: int = 5,
    include_answer: str = "basic",
    search_depth: str = "advanced",
) -> str:
    """Search the web using Tavily and return structured results.

    Args:
        query: Search query string. Limited to 500 characters.
        max_results: Maximum result count, clamped to 1..10.
        include_answer: Tavily answer mode: "basic" or "advanced".
        search_depth: Tavily search depth: "basic" or "advanced".
    """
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
    import json as _json

    return _json.dumps(response, ensure_ascii=False, indent=2, sort_keys=True)


# ── shared tool wrappers ───────────────────────────────────────────────────────────


@mcp.tool()
def regex_match(pattern: str, text: str, ignore_case: bool = False, max_matches: int = 20) -> str:
    """Run a bounded regular-expression search and return matches.

    Args:
        pattern: Python regular expression. Limited to 500 characters.
        text: Text to search. Limited to 20,000 characters.
        ignore_case: Whether to use case-insensitive matching.
        max_matches: Maximum matches to return, capped at 50.
    """
    return _regex_match(pattern, text, ignore_case=ignore_case, max_matches=max_matches)


@mcp.tool()
def text_count(text: str, substring: str = "") -> str:
    """Count text length, lines, words, characters, and optional substring occurrences.

    Args:
        text: Input text to inspect. Limited to 100,000 characters.
        substring: Optional literal substring to count inside text.
    """
    return _text_count(text, substring=substring)


@mcp.tool()
def json_parse(text: str, path: str = "") -> str:
    """Validate JSON, pretty-print it, and optionally extract a dotted path.

    Args:
        text: JSON text. Limited to 100,000 characters.
        path: Optional dotted path, e.g. "items.0.name".
    """
    return _json_parse(text, path=path)


@mcp.tool()
def date_math(operation: str, date_value: str, days: int = 0, other_date: str = "") -> str:
    """Perform bounded ISO date calculations.

    Args:
        operation: One of add_days, diff_days, weekday.
        date_value: ISO date or datetime, e.g. 2026-05-16.
        days: Days to add for add_days; absolute value limited to 100,000.
        other_date: Second ISO date/datetime for diff_days.
    """
    return _date_math(operation, date_value, days=days, other_date=other_date)


@mcp.tool()
def hash_text(text: str, algorithm: str = "sha256") -> str:
    """Hash text with sha256, sha1, md5, or blake2b.

    Args:
        text: Input text. Limited to 100,000 characters.
        algorithm: Hash algorithm: sha256, sha1, md5, or blake2b.
    """
    return _hash_text(text, algorithm=algorithm)


if __name__ == "__main__":
    mcp.run()
