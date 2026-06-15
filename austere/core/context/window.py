from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.llm.messages import (
    LLMMessage,
    LLMToolSchema,
    normalize_messages,
    normalize_tools,
    serialize_llm_messages_to_openai_chat,
    serialize_llm_tools_to_openai_chat,
)


@dataclass
class TruncationReport:
    original_tokens: int = 0
    final_tokens: int = 0
    overflow_tokens: int = 0
    strategy: str = ""


@dataclass
class ContextWindow:
    messages: list[dict[str, Any]] = field(default_factory=list)
    tools: list[dict[str, Any]] | None = None
    llm_messages: list[LLMMessage] = field(default_factory=list)
    llm_tools: list[LLMToolSchema] | None = None
    estimated_tokens: int = 0
    truncation_report: TruncationReport | None = None

    def __post_init__(self) -> None:
        if not self.llm_messages and self.messages:
            self.llm_messages = normalize_messages(self.messages)
        elif self.llm_messages and not self.messages:
            self.messages = serialize_llm_messages_to_openai_chat(self.llm_messages)

        if self.llm_tools is None and self.tools is not None:
            self.llm_tools = normalize_tools(self.tools)
        elif self.llm_tools is not None and self.tools is None:
            self.tools = serialize_llm_tools_to_openai_chat(self.llm_tools)
