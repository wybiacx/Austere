from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.prompts.model import PromptLayer, PromptRole


@dataclass(frozen=True)
class InstructionSource:
    name: str
    content: str
    priority: int = 80
    role: PromptRole = "system"
    source: str = ""
    tags: frozenset[str] = field(default_factory=frozenset)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_prompt_layer(self) -> PromptLayer:
        return PromptLayer(
            name=f"instructions.{self.name}",
            role=self.role,
            content=self.content,
            priority=self.priority,
            source=self.source,
            tags=frozenset({"instructions", *self.tags}),
        )


@dataclass(frozen=True)
class InstructionBundle:
    layers: tuple[PromptLayer, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_sources(
        cls,
        sources: tuple[InstructionSource, ...],
        *,
        metadata: dict[str, Any] | None = None,
    ) -> InstructionBundle:
        return cls(
            layers=tuple(source.to_prompt_layer() for source in sources if source.content),
            metadata=metadata or {},
        )


EMPTY_INSTRUCTIONS = InstructionBundle()
