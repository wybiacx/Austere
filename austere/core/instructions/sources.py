from __future__ import annotations

from austere.core.instructions.model import InstructionSource


def static_instruction(
    name: str,
    content: str,
    *,
    priority: int = 80,
    source: str = "",
    tags: frozenset[str] | None = None,
) -> InstructionSource:
    return InstructionSource(
        name=name,
        content=content,
        priority=priority,
        source=source,
        tags=frozenset({"static", *(tags or frozenset())}),
    )
