
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import List, Dict, Any, Optional
from dataclasses import dataclass


@dataclass
class StreamChunk:
    delta_type: str           # "text" | "reasoning" | "tool_call" | "done"
    text: str = ""
    tool_index: int = 0
    tool_id: str = ""
    tool_name: str = ""
    tool_args: str = ""
    reasoning_field: str = ""  # "reasoning" (OpenAI) or "reasoning_content" (DeepSeek)
    reasoning_details: list | None = None  # accumulated from delta, yielded on "done"
    usage: Dict[str, Any] | None = None
    finish_reason: str = ""


@dataclass
class LLMCallResult:
    usage: Dict[str, Any]
    message_raw: Dict


class BaseLLM(ABC):

    def __init__(self, model_name: str, api_key: str, base_url: str, **kwargs):
        self.model_name = model_name
        self.api_key = api_key
        self.base_url = base_url
        self.kwargs = kwargs

    @abstractmethod
    async def generate(self, messages: List[Dict], tools: Optional[List[Dict]] = None) -> LLMCallResult:
        pass

    @abstractmethod
    async def generate_stream(self, messages: List[Dict], tools: Optional[List[Dict]] = None) -> AsyncIterator[StreamChunk]:
        pass