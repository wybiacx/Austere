from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.messages import LLMMessage, LLMToolSchema


@dataclass
class StreamChunk:
    delta_type: str  # "text" | "reasoning" | "tool_call" | "done"
    text: str = ""
    tool_index: int = 0
    tool_id: str = ""
    tool_name: str = ""
    tool_args: str = ""
    reasoning_field: str = ""  # "reasoning" (OpenAI) or "reasoning_content" (DeepSeek)
    reasoning_details: list | None = None  # accumulated from delta, yielded on "done"
    usage: dict[str, Any] | None = None
    finish_reason: str = ""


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
        **kwargs,
    ):
        self.model_name = model_name
        self.api_key = api_key
        self.base_url = base_url
        self.kwargs = kwargs
        self._capabilities = capabilities or ModelCapabilities()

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
