"""Project provider-private reasoning without rewriting durable history."""

from __future__ import annotations

import json
from dataclasses import replace

from austere.core.llm.adapter_constants import RESPONSES_OUTPUT_ITEMS_METADATA_KEY
from austere.core.llm.messages import LLMMessage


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
    reasoning = None
    candidate = message.reasoning
    if (
        candidate is not None
        and candidate.text
        and not candidate.details
        and candidate.metadata.get("wire_format") == "chat_completions"
        and candidate.metadata.get("wire_reasoning_field") == "reasoning_content"
    ):
        # Tool continuations need this text even after an effort change. Keep
        # full request provenance unchanged for calibration and structured replay.
        recorded_model = _active_chat_model(recorded_source)
        if recorded_model is not None and recorded_model == _active_chat_model(current_source):
            reasoning = candidate
    # Responses raw items bypass the normal text/tool-call serializer. Removing
    # that shortcut makes the target adapter reconstruct portable dialog instead
    # of replaying another model's encrypted reasoning or response identifiers.
    metadata = dict(message.metadata)
    metadata.pop(RESPONSES_OUTPUT_ITEMS_METADATA_KEY, None)
    return replace(message, reasoning=reasoning, metadata=metadata)


def _active_chat_model(source: str) -> tuple[str, str, str] | None:
    try:
        parts = json.loads(source)
    except json.JSONDecodeError:
        return None
    # model_source_id encodes [provider selection, adapter, model, reasoning].
    if not isinstance(parts, list) or len(parts) != 4 or not all(isinstance(part, str) and part for part in parts):
        return None
    if parts[1] not in {"chat_completions", "deepseek", "openrouter"} or parts[3] in {"off", "none"}:
        return None
    return parts[0], parts[1], parts[2]
