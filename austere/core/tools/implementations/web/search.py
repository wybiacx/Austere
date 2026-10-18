"""Shared types and formatting for web search backends.

The ``web_search`` tool keeps one name and one output contract while the
backend (Tavily or DeepSeek) is chosen from setting.json at assembly time.
Backends map their raw responses into :class:`SearchResponse`; the formatter
here owns the model-facing ``[Answer]`` / ``[Results]`` text that the TUI
renderer already understands.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from austere.core.tools.contracts.result import ToolResult

DEFAULT_MAX_RESULTS = 5
MAX_SEARCH_RESULTS = 10
_TAVILY_TIMEOUT_ERROR = "Tavily timeout_seconds must be an integer between 1 and 120"


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    text: str
    date: str | None = None
    authority: int | None = None


@dataclass(frozen=True)
class SearchResponse:
    answer: str | None = None
    results: list[SearchResult] = field(default_factory=list)


@dataclass(frozen=True)
class TavilySearchConfig:
    api_key_env: str = "TAVILY_API_KEY"
    # repr=False keeps an inline key out of accidental debug output. The
    # adapters still never log or echo the resolved value.
    api_key: str | None = field(default=None, repr=False)
    base_url: str = "https://api.tavily.com"
    # The SDK clamps at 120 and expects an integer; validate at construction so
    # a loaded config always means exactly what it says.
    timeout_seconds: int = 60
    include_answer: str | bool = "basic"
    search_depth: str = "advanced"

    def __post_init__(self) -> None:
        value = self.timeout_seconds
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(_TAVILY_TIMEOUT_ERROR)
        if not 1 <= value <= 120 or (isinstance(value, float) and not value.is_integer()):
            raise ValueError(_TAVILY_TIMEOUT_ERROR)
        if isinstance(value, float):
            object.__setattr__(self, "timeout_seconds", int(value))


@dataclass(frozen=True)
class DeepSeekSearchConfig:
    api_key_env: str = "DEEPSEEK_API_KEY"
    api_key: str | None = field(default=None, repr=False)
    base_url: str = "https://api.deepseek.com/v1"
    timeout_seconds: float = 20.0
    retry_delays: tuple[float, ...] = (1.0, 2.0)


@dataclass(frozen=True)
class WebSearchConfig:
    backend: str = "tavily"
    max_results: int = DEFAULT_MAX_RESULTS
    tavily: TavilySearchConfig = field(default_factory=TavilySearchConfig)
    deepseek: DeepSeekSearchConfig = field(default_factory=DeepSeekSearchConfig)


class SearchBackend(Protocol):
    """The small surface the provider needs from a search backend."""

    name: str
    schema: dict[str, Any]
    description: str
    search: Callable[..., ToolResult]


def clamp_max_results(value: Any, default: int) -> int:
    """Clamp a model-supplied count to the tool's context-safe range."""
    try:
        parsed = int(default if value is None else value)
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(parsed, MAX_SEARCH_RESULTS))


def resolve_search_api_key(api_key_env: str, api_key: str | None) -> str | None:
    """Resolve a search key with the same env-first precedence as providers."""
    return os.getenv(api_key_env) or api_key


_REDACTED = "[redacted]"
_BEARER_PATTERN = re.compile(r"(Bearer\s+)[^\s'\"\\]+", re.IGNORECASE)
_SECRET_FIELD_PATTERN = re.compile(
    r"""(["']?(?:api[_-]?key|authorization)["']?\s*[=:]\s*["']?)[^"'\s,}]+""",
    re.IGNORECASE,
)

_SAFE_EXCEPTION_LABELS = {
    "LocalProtocolError": "request headers were rejected",
    "RemoteProtocolError": "remote protocol error",
    "ConnectError": "connection failed",
    "ConnectTimeout": "connection timed out",
    "ReadTimeout": "read timed out",
    "WriteTimeout": "write timed out",
    "PoolTimeout": "connection pool timed out",
    "TimeoutException": "request timed out",
    "TransportError": "network transport error",
    "HTTPError": "HTTP transport error",
    "ImportError": "search client is unavailable",
    "ModuleNotFoundError": "search client is unavailable",
}


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Remove known secrets and credential-shaped values from diagnostic text."""
    result = text
    for secret in sorted({value for value in secrets if value}, key=len, reverse=True):
        result = result.replace(secret, _REDACTED)
    result = _BEARER_PATTERN.sub(rf"\1{_REDACTED}", result)
    result = _SECRET_FIELD_PATTERN.sub(rf"\1{_REDACTED}", result)
    return result


def safe_request_error(prefix: str, exc: BaseException) -> str:
    """Surface a fixed classification, never the raw client exception text.

    HTTP clients can embed request headers (including Authorization) in their
    protocol errors, so only the exception type and a fixed label are safe to
    put into a tool result.
    """
    name = type(exc).__name__
    label = _SAFE_EXCEPTION_LABELS.get(name, "request failed")
    return f"{prefix}: {label} ({name})"


def error_result(message: str) -> ToolResult:
    text = message if message.startswith("Error:") else f"Error: {message}"
    return ToolResult(status="error", text=text, error=text.removeprefix("Error: ").strip())


def format_search_response(response: SearchResponse) -> str:
    """Render a backend-neutral response in the existing web_search shape.

    The TUI parser splits result chunks on ``\\n(?=\\d+\\. )``, so backend
    adapters must collapse newlines inside titles/summaries before they reach
    this formatter.
    """
    parts: list[str] = []

    if response.answer:
        parts.append(f"[Answer]\n{response.answer}")

    if response.results:
        lines: list[str] = []
        for index, result in enumerate(response.results, start=1):
            item = f"{index}. {result.title}\n   URL: {result.url}\n   {result.text}"
            if result.date:
                item += f"\n   Date: {result.date}"
            if result.authority is not None:
                authority = "unknown" if result.authority == -1 else result.authority
                item += f"\n   Authority: {authority}"
            lines.append(item)
        parts.append("[Results]\n" + "\n".join(lines))

    if parts:
        return "\n\n".join(parts)
    return "No results found."
