from __future__ import annotations

from typing import Any

from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.errors import LLMCapabilityError
from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolSchema


def require_tool_capability(
    tools: list[LLMToolSchema] | list[dict[str, Any]] | None,
    capabilities: ModelCapabilities,
    messages: list[LLMMessage] | list[dict[str, Any]] | None = None,
) -> None:
    if capabilities.tool_calling is False and (tools or _messages_contain_tool_loop(messages or [])):
        raise LLMCapabilityError("provider does not support tool calling")


def require_vision_capability(
    messages: list[LLMMessage] | list[dict[str, Any]],
    capabilities: ModelCapabilities,
) -> None:
    if capabilities.vision is False and _messages_contain_images(messages):
        raise LLMCapabilityError("provider does not support image input")


def should_pass_reasoning_option(capabilities: ModelCapabilities) -> bool:
    return capabilities.reasoning is not False


def should_pass_parallel_tool_calls(capabilities: ModelCapabilities) -> bool:
    return capabilities.parallel_tool_calls is not False


def cap_max_output_tokens(value: Any, capabilities: ModelCapabilities) -> Any:
    if value is None or capabilities.max_output_tokens is None:
        return value
    try:
        requested = int(value)
    except (TypeError, ValueError):
        return value
    return min(requested, capabilities.max_output_tokens)


def _messages_contain_images(messages: list[LLMMessage] | list[dict[str, Any]]) -> bool:
    for message in messages:
        if isinstance(message, dict):
            if _dict_message_contains_image(message):
                return True
            continue
        blocks = (
            message.tool_result.content
            if message.role == "tool" and message.tool_result is not None
            else message.content
        )
        if any(isinstance(block, ImageBlock) for block in blocks):
            return True
    return False


def _messages_contain_tool_loop(messages: list[LLMMessage] | list[dict[str, Any]]) -> bool:
    for message in messages:
        if isinstance(message, dict):
            if _dict_message_contains_tool_loop(message):
                return True
            continue
        if message.role == "tool" or message.tool_calls:
            return True
    return False


def _dict_message_contains_tool_loop(message: dict[str, Any]) -> bool:
    if message.get("role") == "tool" or message.get("tool_calls"):
        return True
    if message.get("type") in {"function_call", "function_call_output", "tool_use", "tool_result"}:
        return True
    content = message.get("content")
    if isinstance(content, list):
        return any(
            isinstance(block, dict) and block.get("type") in {"tool_use", "tool_result"}
            for block in content
        )
    return False


def _dict_message_contains_image(message: dict[str, Any]) -> bool:
    content = message.get("content")
    if not isinstance(content, list):
        return False
    return any(_dict_content_block_is_image(block) for block in content if isinstance(block, dict))


def _dict_content_block_is_image(block: dict[str, Any]) -> bool:
    block_type = block.get("type")
    return block_type in {"image", "image_url", "input_image"}
