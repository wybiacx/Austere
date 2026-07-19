from __future__ import annotations

import json
import math
from typing import Any, Protocol

from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolSchema, TextBlock

# Providers downscale oversized images before tokenizing, so one image costs at
# most ~1.6k context tokens (Anthropic caps near 1600) regardless of file size.
# The context-cost estimate (include_image_payload=False) is capped here; the
# uncapped payload estimate stays for media/wire-size concerns.
IMAGE_CONTEXT_TOKEN_CAP = 1600


class TokenCounter(Protocol):
    def count(
        self,
        messages: list[LLMMessage],
        tools: list[Any] | None = None,
        *,
        include_image_payload: bool = True,
    ) -> int: ...


class TiktokenCounter:
    def __init__(self, model: str = "cl100k_base"):
        import tiktoken

        self._encoder = tiktoken.get_encoding(model)

    def count(
        self,
        messages: list[LLMMessage],
        tools: list[Any] | None = None,
        *,
        include_image_payload: bool = True,
    ) -> int:
        total = 0
        for message in messages:
            if not isinstance(message, LLMMessage):
                raise TypeError(
                    "TiktokenCounter.count() expects LLMMessage instances; dict messages are no longer accepted"
                )
            total += self._count_llm_message(message, include_image_payload=include_image_payload)
        if tools:
            total += self._count_tools(tools)
        return total

    def _count_llm_message(self, message: LLMMessage, *, include_image_payload: bool) -> int:
        if message.role == "tool" and message.tool_result is not None:
            total = self._count_blocks(message.tool_result.content, include_image_payload=include_image_payload)
        else:
            total = self._count_blocks(message.content, include_image_payload=include_image_payload)
        if message.reasoning is not None:
            total += len(self._encoder.encode(message.reasoning.text))
            if message.reasoning.details:
                total += len(self._encoder.encode(json.dumps(message.reasoning.details, ensure_ascii=False)))
        for call in message.tool_calls:
            total += len(self._encoder.encode(call.name))
            total += len(self._encoder.encode(json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)))
        return total

    def _count_blocks(self, blocks: list[Any], *, include_image_payload: bool) -> int:
        total = 0
        for block in blocks:
            if isinstance(block, TextBlock):
                total += len(self._encoder.encode(block.text))
            elif isinstance(block, ImageBlock):
                total += self._count_image_block(block, include_image_payload=include_image_payload)
        return total

    def _count_image_block(self, block: ImageBlock, *, include_image_payload: bool) -> int:
        metadata = " ".join(part for part in (block.mime_type, block.artifact_id) if part)
        if not include_image_payload:
            ref = block.artifact_id or block.uri
            payload = self._image_payload_estimate(block)
            context_cost = IMAGE_CONTEXT_TOKEN_CAP if payload is None else min(IMAGE_CONTEXT_TOKEN_CAP, payload)
            return context_cost + len(self._encoder.encode(" ".join(part for part in (metadata, ref) if part)))
        payload = self._image_payload_estimate(block)
        if payload is not None:
            return payload + len(self._encoder.encode(metadata))
        ref = block.artifact_id or block.uri
        return 85 + len(self._encoder.encode(ref))

    def _image_payload_estimate(self, block: ImageBlock) -> int | None:
        if block.source == "base64":
            return max(256, len(block.data) // 4)
        if block.source == "artifact":
            size = _image_size_bytes(block)
            base64_chars = math.ceil(size * 4 / 3)
            return max(256, base64_chars // 4)
        return None

    def _count_tools(self, tools: list[Any]) -> int:
        serializable = []
        for tool in tools:
            if isinstance(tool, LLMToolSchema):
                serializable.append(
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "input_schema": tool.input_schema,
                    }
                )
            else:
                serializable.append(tool)
        serialized_tools = json.dumps(serializable, ensure_ascii=False, sort_keys=True)
        return len(self._encoder.encode(serialized_tools))


def _image_size_bytes(block: ImageBlock) -> int:
    value = block.metadata.get("size_bytes")
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return MAX_IMAGE_ATTACHMENT_BYTES
