from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from austere.core.llm.messages import LLMMessage, LLMToolSchema

if TYPE_CHECKING:
    from austere.core.context.eviction import EvictionRecord


@dataclass
class TruncationReport:
    original_tokens: int = 0
    final_tokens: int = 0
    overflow_tokens: int = 0
    strategy: str = ""
    # 撞线时 builder 的工具结果淘汰试算建议(build 期瞬态,不序列化;
    # durable 记录是 gate/engine 落进 history 的 EVICTION 标记)。
    # overflow_tokens 已按试算淘汰后的总数计。
    eviction_suggestion: EvictionRecord | None = None


@dataclass
class ContextWindow:
    llm_messages: list[LLMMessage] = field(default_factory=list)
    llm_tools: list[LLMToolSchema] | None = None
    estimated_tokens: int = 0
    truncation_report: TruncationReport | None = None
