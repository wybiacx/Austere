from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

PromptRole = Literal["system", "user"]


@dataclass(frozen=True)
class PromptLayer:
    name: str
    role: PromptRole
    content: str
    priority: int = 0
    source: str = ""
    tags: frozenset[str] = field(default_factory=frozenset)

    def to_message(self) -> dict[str, Any]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class PromptProfile:
    name: str
    layers: tuple[PromptLayer, ...] = ()
    tags: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class PromptAssembly:
    profile: PromptProfile
    messages: tuple[dict[str, Any], ...] = ()
    tools: tuple[dict[str, Any], ...] | None = None
