from __future__ import annotations

import json
from typing import Any

from austere.core.llm.messages import (
    ContentBlock,
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    ReasoningContent,
    TextBlock,
)


def llm_message(role: str, content: str = "", **kwargs: Any) -> LLMMessage:
    reasoning = None
    if "reasoning_content" in kwargs:
        reasoning = ReasoningContent(
            text=str(kwargs.pop("reasoning_content") or ""),
            metadata=_chat_reasoning_metadata("reasoning_content"),
        )
    elif "reasoning" in kwargs:
        reasoning = ReasoningContent(
            text=str(kwargs.pop("reasoning") or ""),
            metadata=_chat_reasoning_metadata("reasoning"),
        )

    tool_calls = [_llm_tool_call(call) for call in kwargs.pop("tool_calls", [])]
    if role == "tool":
        tool_call_id = str(kwargs.pop("tool_call_id", ""))
        blocks = [TextBlock(content)] if content else []
        return LLMMessage(
            role="tool",
            content=blocks,
            tool_result=LLMToolResult(tool_call_id=tool_call_id, content=blocks),
            metadata=kwargs,
        )

    return LLMMessage(
        role=role,  # type: ignore[arg-type]
        content=[TextBlock(content)] if content else [],
        reasoning=reasoning,
        tool_calls=tool_calls,
        metadata=kwargs,
    )


def llm_user(content: str) -> LLMMessage:
    return llm_message("user", content)


def llm_assistant(content: str = "", **kwargs: Any) -> LLMMessage:
    return llm_message("assistant", content, **kwargs)


def llm_system(content: str) -> LLMMessage:
    return llm_message("system", content)


def llm_tool(content: str, tool_call_id: str = "call_1") -> LLMMessage:
    return llm_message("tool", content, tool_call_id=tool_call_id)


def llm_text(message: LLMMessage) -> str:
    if message.role == "tool" and message.tool_result is not None:
        blocks = message.tool_result.content
    else:
        blocks = message.content
    return "\n".join(block.text for block in blocks if isinstance(block, TextBlock))


def llm_from_dict(message: dict[str, Any]) -> LLMMessage:
    role = str(message.get("role") or "")
    content = _content_blocks(message.get("content"))
    reasoning = None
    if message.get("reasoning") is not None:
        reasoning = ReasoningContent(
            text=str(message.get("reasoning") or ""),
            metadata=_chat_reasoning_metadata("reasoning"),
        )
    elif message.get("reasoning_content") is not None:
        reasoning = ReasoningContent(
            text=str(message.get("reasoning_content") or ""),
            metadata=_chat_reasoning_metadata("reasoning_content"),
        )
    if message.get("reasoning_details") and reasoning is None:
        reasoning = ReasoningContent(details=list(message["reasoning_details"]))
    elif message.get("reasoning_details") and reasoning is not None:
        reasoning = ReasoningContent(
            text=reasoning.text,
            details=list(message["reasoning_details"]),
            metadata=reasoning.metadata,
        )

    if role == "tool":
        tool_result = LLMToolResult(tool_call_id=str(message.get("tool_call_id") or ""), content=content)
        metadata = _provider_metadata(message, exclude={"role", "content", "tool_call_id"})
        return LLMMessage(role="tool", content=content, reasoning=reasoning, tool_result=tool_result, metadata=metadata)

    return LLMMessage(
        role=role,  # type: ignore[arg-type]
        content=content,
        reasoning=reasoning,
        tool_calls=[_llm_tool_call(call) for call in message.get("tool_calls") or []],
        metadata=_provider_metadata(message, exclude={"role", "content", "tool_calls"}),
    )


def llm_messages_from_dicts(messages: list[dict[str, Any]]) -> list[LLMMessage]:
    return [llm_from_dict(message) for message in messages]


def _content_blocks(content: Any) -> list[ContentBlock]:
    if content is None:
        return []
    if isinstance(content, str):
        return [TextBlock(content)] if content else []
    if not isinstance(content, list):
        return [TextBlock(str(content))]
    blocks: list[ContentBlock] = []
    for block in content:
        if isinstance(block, str):
            if block:
                blocks.append(TextBlock(block))
            continue
        if not isinstance(block, dict):
            blocks.append(TextBlock(str(block)))
            continue
        if block.get("type") == "text":
            text = str(block.get("text") or "")
            if text:
                blocks.append(TextBlock(text))
        elif block.get("type") == "image_url":
            image_url = block.get("image_url")
            url = image_url.get("url") if isinstance(image_url, dict) else image_url
            if url:
                blocks.append(ImageBlock(source="url", uri=str(url)))
    return blocks


def _provider_metadata(message: dict[str, Any], *, exclude: set[str]) -> dict[str, Any]:
    return {key: value for key, value in message.items() if key not in exclude}


def _chat_reasoning_metadata(wire_reasoning_field: str) -> dict[str, Any]:
    return {
        "wire_format": "chat_completions",
        "wire_reasoning_field": wire_reasoning_field,
    }


def _llm_tool_call(raw: dict[str, Any]) -> LLMToolCall:
    function = raw.get("function") if isinstance(raw.get("function"), dict) else {}
    raw_arguments = str(function.get("arguments") or "{}")
    try:
        arguments = json.loads(raw_arguments)
    except json.JSONDecodeError:
        arguments = {"_raw": raw_arguments}
    if not isinstance(arguments, dict):
        arguments = {"value": arguments}
    return LLMToolCall(
        id=str(raw.get("id") or ""),
        name=str(function.get("name") or raw.get("name") or ""),
        arguments=arguments,
        wire_arguments=raw_arguments,
        raw=dict(raw),
    )
