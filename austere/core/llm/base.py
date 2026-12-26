import os
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any

import httpx2

from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.messages import LLMMessage, LLMToolSchema


def _is_loopback(host: str) -> bool:
    host = host.rstrip(".")
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def resolve_default_headers(user_agent: str | None = None) -> dict[str, str] | None:
    """Return SDK default headers derived from configured or environment User-Agent."""
    value = user_agent if user_agent is not None else os.getenv("LLM_USER_AGENT")
    if not value:
        return None
    return {"User-Agent": value}


@dataclass
class StreamChunk:
    # "retry_reset" is emitted only by generate_stream_with_retries when a
    # mid-stream retry discards the partial attempt; consumers that accumulate
    # deltas MUST drop their buffers on it (see austere.core.llm.retry).
    delta_type: str  # "text" | "reasoning" | "tool_call" | "done" | "retry_reset"
    text: str = ""
    tool_index: int = 0
    tool_id: str = ""
    tool_name: str = ""
    tool_args: str = ""
    reasoning_metadata: dict[str, Any] = field(default_factory=dict)
    reasoning_details: list | None = None  # accumulated from delta, yielded on "done"
    usage: dict[str, Any] | None = None
    finish_reason: str = ""
    message: LLMMessage | None = None


@dataclass
class LLMCallResult:
    usage: dict[str, Any]
    message_raw: dict
    message: LLMMessage | None = None


class BaseLLM(ABC):
    def __init__(
        self,
        model_name: str,
        api_key: str,
        base_url: str,
        *,
        capabilities: ModelCapabilities | None = None,
        bind_credentials: bool = False,
        **kwargs,
    ):
        self.model_name = model_name
        self.api_key = api_key
        self.bind_credentials = bind_credentials
        self.base_url = base_url
        self.llm_user_agent = kwargs.pop("llm_user_agent", None)
        self.kwargs = kwargs
        self._capabilities = capabilities or ModelCapabilities()

    def _model_http_client(
        self, client_type: type[httpx2.AsyncClient], *, anthropic: bool = False
    ) -> httpx2.AsyncClient | None:
        # Keep the SDK transport defaults. Unlike Authorization, X-Api-Key can
        # survive a cross-origin redirect, including on legacy Messages clients.
        if not self.bind_credentials:
            return client_type(follow_redirects=False) if anthropic else None

        endpoint = httpx2.URL(self.base_url)
        origin = endpoint.origin
        key = self.api_key

        async def bind_auth(request: httpx2.Request) -> None:
            # Both SDKs read *_CUSTOM_HEADERS after application config resolution.
            # Normalize the final, case-insensitive headers without mutating os.environ.
            if request.url.origin != origin:
                raise ValueError("Unexpected model service origin")
            headers = request.headers
            for name in (
                "Authorization",
                "X-Api-Key",
                "Api-Key",
                "X-Goog-Api-Key",
                "Proxy-Authorization",
                "Cookie",
                "OpenAI-Organization",
                "OpenAI-Project",
            ):
                headers.pop(name, None)
            headers["Host"] = request.url.netloc.decode("ascii")
            if anthropic:
                headers["X-Api-Key"] = key
            else:
                headers["Authorization"] = f"Bearer {key}"

        # Anthropic builds proxy mounts itself unless given an explicit transport.
        # Bypass environment proxies only for saved loopback endpoints.
        hooks = {"request": [bind_auth]}
        if _is_loopback(endpoint.host):
            return client_type(transport=httpx2.AsyncHTTPTransport(), follow_redirects=False, event_hooks=hooks)
        return client_type(follow_redirects=False, event_hooks=hooks)

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    @abstractmethod
    async def generate(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> LLMCallResult:
        pass

    @abstractmethod
    async def generate_stream(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        pass
