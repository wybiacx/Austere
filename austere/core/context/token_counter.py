from __future__ import annotations

import json
from typing import Any, Protocol

from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolSchema, TextBlock


class TokenCounter(Protocol):
    def count(self, messages: list[Any], tools: list[Any] | None = None) -> int: ...


class TiktokenCounter:
    def __init__(self, model: str = "cl100k_base"):
        import tiktoken

        self._encoder = tiktoken.get_encoding(model)

    def count(self, messages: list[Any], tools: list[Any] | None = None) -> int:
        total = 0
        for message in messages:
            if isinstance(message, LLMMessage):
                total += self._count_llm_message(message)
                continue
            for key in ("content", "reasoning", "reasoning_content"):
                value = message.get(key)
                if isinstance(value, str):
                    total += len(self._encoder.encode(value))
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    for field in ("name", "arguments"):
                        value = fn.get(field)
                        if isinstance(value, str):
                            total += len(self._encoder.encode(value))
        if tools:
            total += self._count_tools(tools)
        return total

    def _count_llm_message(self, message: LLMMessage) -> int:
        if message.role == "tool" and message.tool_result is not None:
            total = self._count_blocks(message.tool_result.content)
        else:
            total = self._count_blocks(message.content)
        if message.reasoning is not None:
            total += len(self._encoder.encode(message.reasoning.text))
            if message.reasoning.details:
                total += len(self._encoder.encode(json.dumps(message.reasoning.details, ensure_ascii=False)))
        for call in message.tool_calls:
            total += len(self._encoder.encode(call.name))
            total += len(self._encoder.encode(json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)))
        return total

    def _count_blocks(self, blocks: list[Any]) -> int:
        total = 0
        for block in blocks:
            if isinstance(block, TextBlock):
                total += len(self._encoder.encode(block.text))
            elif isinstance(block, ImageBlock):
                total += self._count_image_block(block)
        return total

    def _count_image_block(self, block: ImageBlock) -> int:
        if block.source == "base64":
            metadata = " ".join(part for part in (block.mime_type, block.artifact_id) if part)
            return 256 + len(self._encoder.encode(metadata))
        ref = block.artifact_id or block.uri
        return 85 + len(self._encoder.encode(ref))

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
