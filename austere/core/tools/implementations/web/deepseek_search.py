"""DeepSeek Search backend for the single ``web_search`` tool.

The endpoint is ``POST {base_url}/tools/search`` with the same Bearer key as
the model API. Search responses are mapped into the shared ``SearchResponse``
shape; deep page content is intentionally not requested (``need_content``
stays at its false default) because ``web_search`` has no output persistence
and the model can call ``web_fetch`` for a full page.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.web.search import (
    DEFAULT_MAX_RESULTS,
    DeepSeekSearchConfig,
    SearchResponse,
    SearchResult,
    clamp_max_results,
    error_result,
    format_search_response,
    redact_secrets,
    resolve_search_api_key,
    safe_request_error,
)

_MAX_SEARCH_QUERY_CHARS = 128
_MAX_ERROR_MESSAGE_CHARS = 500
_USER_AGENT = "Austere web_search/1.0"
_RETRYABLE_STATUSES = frozenset({408, 429})

DEEPSEEK_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": (
                "Search query, 1-128 Unicode characters. Supports site:, -site:, "
                "lang:, after:, before:, exact phrases, and keyword exclusions."
            ),
        },
        "max_results": {
            "type": "integer",
            "description": "Maximum result count, clamped to 1..10.",
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}


def _one_line(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _is_retryable(status_code: int) -> bool:
    return status_code in _RETRYABLE_STATUSES or 500 <= status_code <= 599


def _http_error(response: httpx.Response, api_key: str) -> str:
    message = ""
    try:
        body = response.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
        elif isinstance(error, str):
            message = error
    if not message:
        try:
            message = response.text
        except Exception:
            message = ""
    # Redact before collapsing whitespace: a malformed key may itself contain
    # a newline, and the exact-secret replacement needs the original form.
    message = redact_secrets(message, (api_key,))
    message = _one_line(message)[:_MAX_ERROR_MESSAGE_CHARS]
    suffix = f": {message}" if message else ""
    return f"web search failed: DeepSeek HTTP {response.status_code}{suffix}"


def _deepseek_response(payload: Any) -> SearchResponse:
    if not isinstance(payload, dict):
        raise ValueError("DeepSeek returned a non-object response")
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise ValueError("DeepSeek returned an unexpected 'results' field")

    results: list[SearchResult] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        title = _one_line(item.get("title")) or "(no title)"
        url = _one_line(item.get("url"))
        text = _one_line(item.get("summary")) or _one_line(item.get("snippet")) or _one_line(item.get("content"))
        date = _one_line(item.get("date")) or None
        authority = item.get("authority")
        if isinstance(authority, bool) or not isinstance(authority, int):
            authority = None
        results.append(
            SearchResult(
                title=title,
                url=url,
                text=text,
                date=date,
                authority=authority,
            )
        )
    return SearchResponse(results=results)


class DeepSeekSearchBackend:
    name = "deepseek"
    schema = DEEPSEEK_SEARCH_SCHEMA
    description = (
        "Search the web using DeepSeek Search and return structured results. "
        "Supports site:, lang:, after:, and before: in the query."
    )

    def __init__(
        self,
        config: DeepSeekSearchConfig | None = None,
        *,
        default_max_results: int = DEFAULT_MAX_RESULTS,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config if config is not None else DeepSeekSearchConfig()
        self.default_max_results = default_max_results
        self._transport = transport
        self._sleep = sleep or time.sleep

    def search(self, query: str, max_results: int | None = None) -> ToolResult:
        if not isinstance(query, str) or not query.strip():
            return error_result("query is required")
        query = query.strip()
        if len(query) > _MAX_SEARCH_QUERY_CHARS:
            return error_result(f"query exceeds {_MAX_SEARCH_QUERY_CHARS} characters")

        limit = clamp_max_results(max_results, self.default_max_results)

        api_key = resolve_search_api_key(self.config.api_key_env, self.config.api_key)
        if not api_key:
            return error_result(f"web search failed: {self.config.api_key_env} not found in environment")

        url = f"{self.config.base_url.rstrip('/')}/tools/search"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": _USER_AGENT,
        }
        body = {"query": query, "count": limit}
        delays = self.config.retry_delays

        response: httpx.Response | None = None
        for attempt in range(len(delays) + 1):
            try:
                with httpx.Client(timeout=self.config.timeout_seconds, transport=self._transport) as client:
                    response = client.post(url, headers=headers, json=body)
            except Exception as exc:
                return error_result(safe_request_error("web search failed", exc))

            if response.status_code == 200:
                break
            if not _is_retryable(response.status_code) or attempt >= len(delays):
                return error_result(_http_error(response, api_key))
            self._sleep(max(0.0, delays[attempt]))

        if response is None or response.status_code != 200:
            return error_result("web search failed: DeepSeek search did not return a response")

        try:
            payload = response.json()
            search_response = _deepseek_response(payload)
        except Exception:
            return error_result("web search failed: DeepSeek search returned an unexpected response")

        if not search_response.results:
            return ToolResult(status="ok", text="No results found.")
        return ToolResult(status="ok", text=format_search_response(search_response))
