"""Project provider-private reasoning without rewriting durable history."""

from __future__ import annotations

from dataclasses import replace

from austere.core.llm.messages import LLMMessage
from austere.core.llm.openai_responses import RESPONSES_OUTPUT_ITEMS_METADATA_KEY


def compatible_history_message(
    message: LLMMessage,
    *,
    recorded_source: str,
    current_source: str,
    discard_unknown: bool = False,
) -> LLMMessage:
    if message.role != "assistant" or not current_source:
        return message
    if recorded_source == current_source or (not recorded_source and not discard_unknown):
        return message
    # Responses raw items bypass the normal text/tool-call serializer. Removing
    # that shortcut makes the target adapter reconstruct portable dialog instead
    # of replaying another model's encrypted reasoning or response identifiers.
    metadata = dict(message.metadata)
    metadata.pop(RESPONSES_OUTPUT_ITEMS_METADATA_KEY, None)
    return replace(message, reasoning=None, metadata=metadata)
