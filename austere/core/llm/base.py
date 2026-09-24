import os
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import resolve_output_token_limit
from austere.core.llm.messages import LLMMessage, LLMToolSchema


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
    _output_budget_keys: tuple[str, ...] = ()

    def __init__(
        self,
        model_name: str,
        api_key: str,
        base_url: str,
        *,
        capabilities: ModelCapabilities | None = None,
        **kwargs,
    ):
        self.model_name = model_name
        self.api_key = api_key
        self.base_url = base_url
        self.llm_user_agent = kwargs.pop("llm_user_agent", None)
        self.kwargs = kwargs
        self._capabilities = capabilities or ModelCapabilities()

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    def resolve_output_token_limit(self, requested: int) -> int:
        options = {key: self.kwargs[key] for key in self._output_budget_keys if key in self.kwargs}
        return resolve_output_token_limit(requested, self.capabilities, options)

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
