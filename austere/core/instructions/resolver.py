from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from austere.core.instructions.model import EMPTY_INSTRUCTIONS, InstructionBundle, InstructionSource
from austere.core.prompts.model import PromptLayer


def resolve_instructions(
    sources: Iterable[InstructionSource | PromptLayer] | None = None,
    *,
    metadata: dict[str, Any] | None = None,
) -> InstructionBundle:
    if sources is None:
        return EMPTY_INSTRUCTIONS if metadata is None else InstructionBundle(metadata=metadata)

    layers: list[PromptLayer] = []
    for source in sources:
        if isinstance(source, PromptLayer):
            if source.content:
                layers.append(source)
            continue
        if source.content:
            layers.append(source.to_prompt_layer())
    return InstructionBundle(layers=tuple(layers), metadata=metadata or {})
