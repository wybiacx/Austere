from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from austere.core.llm.messages import LLMMessage, TextBlock

PromptRole = Literal["system", "user"]


@dataclass(frozen=True)
class PromptLayer:
    name: str
    role: PromptRole
    content: str
    priority: int = 0
    source: str = ""
    tags: frozenset[str] = field(default_factory=frozenset)

    def to_message(self) -> LLMMessage:
        return LLMMessage(role=self.role, content=[TextBlock(self.content)] if self.content else [])


@dataclass(frozen=True)
class PromptProfile:
    name: str
    layers: tuple[PromptLayer, ...] = ()
    tags: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class PromptAssembly:
    profile: PromptProfile
    messages: tuple[LLMMessage, ...] = ()
    tools: tuple[dict, ...] | None = None
