from __future__ import annotations

from dataclasses import dataclass, field

from austere.core.llm.messages import LLMMessage, LLMToolSchema


@dataclass
class TruncationReport:
    original_tokens: int = 0
    final_tokens: int = 0
    overflow_tokens: int = 0
    strategy: str = ""


@dataclass
class ContextWindow:
    llm_messages: list[LLMMessage] = field(default_factory=list)
    llm_tools: list[LLMToolSchema] | None = None
    estimated_tokens: int = 0
    truncation_report: TruncationReport | None = None
