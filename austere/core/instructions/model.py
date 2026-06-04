from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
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
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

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
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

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
