from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from austere.core.tools.call import ToolCall
from austere.core.tools.observation import ToolObservation


@dataclass(frozen=True)
class TextBlock:
    text: str


@dataclass(frozen=True)
class ImageBlock:
    source: Literal["url", "base64", "file", "artifact"]
    uri: str = ""
    data: str = ""
    mime_type: str = ""
    artifact_id: str = ""


type ContentBlock = TextBlock | ImageBlock


@dataclass(frozen=True)
class ReasoningContent:
    text: str = ""
    details: list[dict[str, Any]] | None = None
    visibility: Literal["hidden", "summary", "visible"] = "hidden"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMToolResult:
    tool_call_id: str
    content: list[ContentBlock]
    is_error: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: list[ContentBlock] = field(default_factory=list)
    reasoning: ReasoningContent | None = None
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    tool_result: LLMToolResult | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.role == "tool":
            if self.tool_result is None:
                raise ValueError('LLMMessage(role="tool") requires tool_result')
        elif self.tool_result is not None:
            raise ValueError('LLMMessage.tool_result is only valid for role="tool"')
        if self.tool_calls and self.role != "assistant":
            raise ValueError("LLMMessage.tool_calls is only valid for assistant messages")

    def get(self, key: str, default: Any = None) -> Any:
        return serialize_llm_message_to_openai_chat(self).get(key, default)

    def __getitem__(self, key: str) -> Any:
        return serialize_llm_message_to_openai_chat(self)[key]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, dict):
            return serialize_llm_message_to_openai_chat(self) == other
        if not isinstance(other, LLMMessage):
            return False
        return (
            self.role == other.role
            and self.content == other.content
            and self.reasoning == other.reasoning
            and self.tool_calls == other.tool_calls
            and self.tool_result == other.tool_result
            and self.metadata == other.metadata
        )


@dataclass(frozen=True)
class LLMToolSchema:
    name: str
    description: str
    input_schema: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return serialize_llm_tool_schema_to_openai_chat(self).get(key, default)

    def __getitem__(self, key: str) -> Any:
        return serialize_llm_tool_schema_to_openai_chat(self)[key]


def normalize_messages(messages: list[dict[str, Any]]) -> list[LLMMessage]:
    return [normalize_message(message) for message in messages]


def normalize_message(message: dict[str, Any]) -> LLMMessage:
    role = str(message.get("role") or "")
    if role not in {"system", "user", "assistant", "tool"}:
        raise ValueError(f"unsupported LLM message role: {role!r}")

    content = _normalize_content(message.get("content"))
    reasoning = _normalize_reasoning(message)
    tool_calls = _normalize_tool_calls(message.get("tool_calls")) if role == "assistant" else []
    if role == "tool":
        tool_result = tool_observation_message_to_llm_result(message)
        return LLMMessage(
            role="tool",
            content=content,
            reasoning=reasoning,
            tool_result=tool_result,
            metadata=_provider_metadata(message, exclude={"role", "content", "tool_call_id"}),
        )
    return LLMMessage(
        role=role,  # type: ignore[arg-type]
        content=content,
        reasoning=reasoning,
        tool_calls=tool_calls,
        metadata=_provider_metadata(message, exclude={"role", "content", "tool_calls"}),
    )


def normalize_tools(tools: list[dict[str, Any]] | None) -> list[LLMToolSchema]:
    if not tools:
        return []
    return [normalize_tool_schema(tool) for tool in tools]


def normalize_tool_schema(tool: dict[str, Any]) -> LLMToolSchema:
    function = tool.get("function") if isinstance(tool, dict) else None
    if isinstance(function, dict):
        return LLMToolSchema(
            name=str(function.get("name") or ""),
            description=str(function.get("description") or ""),
            input_schema=dict(function.get("parameters") or {}),
            raw=dict(tool),
        )
    return LLMToolSchema(
        name=str(tool.get("name") or ""),
        description=str(tool.get("description") or ""),
        input_schema=dict(tool.get("input_schema") or tool.get("schema") or {}),
        raw=dict(tool),
    )


def llm_tool_call_to_runtime_tool_call(call: LLMToolCall) -> ToolCall:
    raw = call.raw or _openai_tool_call_from_llm(call)
    arguments = _raw_openai_arguments(raw)
    if arguments is None:
        arguments = json.dumps(call.arguments, ensure_ascii=False, separators=(",", ":"))
    return ToolCall(id=call.id, name=call.name, arguments=arguments, raw=raw)


def tool_observation_message_to_llm_result(message: dict[str, Any]) -> LLMToolResult:
    content = _normalize_content(message.get("content"))
    return LLMToolResult(
        tool_call_id=str(message.get("tool_call_id") or ""),
        content=content,
        metadata=_provider_metadata(message, exclude={"role", "content", "tool_call_id"}),
    )


def tool_observation_to_llm_message(observation: ToolObservation) -> LLMMessage:
    content_text = tool_observation_content(observation)
    content = [TextBlock(content_text)] if content_text else []
    metadata = {
        "tool_name": observation.tool_name,
        "arguments": observation.arguments,
        "status": observation.result.status,
    }
    if observation.metadata:
        metadata.update(observation.metadata)
    if observation.result.metadata:
        metadata["result_metadata"] = observation.result.metadata
    tool_result = LLMToolResult(
        tool_call_id=observation.tool_call_id,
        content=content,
        is_error=observation.result.status in {"denied", "error"},
        metadata=metadata,
    )
    return LLMMessage(
        role="tool",
        content=content,
        tool_result=tool_result,
        metadata=metadata,
    )


def tool_observation_content(observation: ToolObservation) -> str:
    content = observation.result.text
    if observation.result.artifacts:
        artifact_lines = [artifact.summary() for artifact in observation.result.artifacts]
        suffix = "Artifacts:\n" + "\n".join(artifact_lines)
        content = f"{content}\n\n{suffix}" if content else suffix
    return content


def serialize_llm_messages_to_openai_chat(
    messages: list[LLMMessage],
    *,
    include_reasoning: bool = True,
) -> list[dict[str, Any]]:
    return [serialize_llm_message_to_openai_chat(message, include_reasoning=include_reasoning) for message in messages]


def serialize_llm_message_to_openai_chat(message: LLMMessage, *, include_reasoning: bool = True) -> dict[str, Any]:
    if message.role == "tool":
        assert message.tool_result is not None
        return {
            "role": "tool",
            "tool_call_id": message.tool_result.tool_call_id,
            "content": _blocks_to_openai_content(message.tool_result.content),
        }

    serialized: dict[str, Any] = {
        "role": message.role,
        "content": _blocks_to_openai_content(message.content),
    }
    if include_reasoning and message.reasoning is not None:
        if message.reasoning.text:
            serialized[_openai_reasoning_field(message.reasoning)] = message.reasoning.text
        if message.reasoning.details:
            serialized["reasoning_details"] = message.reasoning.details
    if message.tool_calls:
        serialized["tool_calls"] = [_openai_tool_call_from_llm(call) for call in message.tool_calls]
        if serialized["content"] == "":
            serialized["content"] = None
    return serialized


def _openai_reasoning_field(reasoning: ReasoningContent) -> str:
    field = reasoning.metadata.get("provider_field")
    if field in {"reasoning", "reasoning_content"}:
        return str(field)
    return "reasoning"


def serialize_llm_tools_to_openai_chat(tools: list[LLMToolSchema] | None) -> list[dict[str, Any]] | None:
    if tools is None:
        return None
    return [serialize_llm_tool_schema_to_openai_chat(tool) for tool in tools]


def serialize_llm_tool_schema_to_openai_chat(tool: LLMToolSchema) -> dict[str, Any]:
    if _looks_like_openai_tool_schema(tool.raw):
        return dict(tool.raw)
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.input_schema,
        },
    }


def content_blocks_text(blocks: list[ContentBlock], *, include_non_text_refs: bool = True) -> str:
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, TextBlock):
            if block.text:
                parts.append(block.text)
            continue
        if include_non_text_refs:
            ref = block.artifact_id or block.uri
            if ref:
                parts.append(ref)
    return "\n".join(parts)


def llm_message_text(message: LLMMessage, *, include_non_text_refs: bool = True) -> str:
    if message.role == "tool" and message.tool_result is not None:
        return content_blocks_text(message.tool_result.content, include_non_text_refs=include_non_text_refs)
    return content_blocks_text(message.content, include_non_text_refs=include_non_text_refs)


def _normalize_content(content: Any) -> list[ContentBlock]:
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
        block_type = block.get("type")
        if block_type == "text":
            text = str(block.get("text") or "")
            if text:
                blocks.append(TextBlock(text))
        elif block_type == "image_url":
            image_url = block.get("image_url")
            url = image_url.get("url") if isinstance(image_url, dict) else image_url
            if url:
                blocks.append(ImageBlock(source="url", uri=str(url)))
        elif block_type == "image":
            source = block.get("source")
            if isinstance(source, dict):
                source_type = str(source.get("type") or "")
                if source_type == "base64":
                    blocks.append(
                        ImageBlock(
                            source="base64",
                            data=str(source.get("data") or ""),
                            mime_type=str(source.get("media_type") or source.get("mime_type") or ""),
                        )
                    )
                elif source_type == "url":
                    blocks.append(ImageBlock(source="url", uri=str(source.get("url") or "")))
        elif block.get("text"):
            blocks.append(TextBlock(str(block["text"])))
    return blocks


def _normalize_reasoning(message: dict[str, Any]) -> ReasoningContent | None:
    text = message.get("reasoning")
    metadata: dict[str, Any] = {}
    if text is None and message.get("reasoning_content") is not None:
        text = message.get("reasoning_content")
        metadata["provider_field"] = "reasoning_content"
    elif text is not None:
        metadata["provider_field"] = "reasoning"

    details = message.get("reasoning_details")
    if text is None and not details:
        return None
    return ReasoningContent(
        text=str(text or ""),
        details=list(details) if isinstance(details, list) else None,
        metadata=metadata,
    )


def _normalize_tool_calls(raw_tool_calls: Any) -> list[LLMToolCall]:
    if not isinstance(raw_tool_calls, list):
        return []
    calls: list[LLMToolCall] = []
    for raw in raw_tool_calls:
        if not isinstance(raw, dict):
            continue
        function = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        raw_arguments = str(function.get("arguments") or "")
        try:
            arguments = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError:
            arguments = {"_raw": raw_arguments}
        if not isinstance(arguments, dict):
            arguments = {"value": arguments}
        calls.append(
            LLMToolCall(
                id=str(raw.get("id") or ""),
                name=str(function.get("name") or raw.get("name") or ""),
                arguments=arguments,
                raw=dict(raw),
            )
        )
    return calls


def _openai_tool_call_from_llm(call: LLMToolCall) -> dict[str, Any]:
    if _looks_like_openai_tool_call(call.raw):
        return dict(call.raw)
    return {
        "id": call.id,
        "type": "function",
        "function": {
            "name": call.name,
            "arguments": json.dumps(call.arguments, ensure_ascii=False, separators=(",", ":")),
        },
    }


def _looks_like_openai_tool_call(raw: dict[str, Any]) -> bool:
    function = raw.get("function") if isinstance(raw, dict) else None
    return isinstance(function, dict) and "name" in function and "arguments" in function


def _looks_like_openai_tool_schema(raw: dict[str, Any]) -> bool:
    function = raw.get("function") if isinstance(raw, dict) else None
    return raw.get("type") == "function" and isinstance(function, dict) and "name" in function


def _raw_openai_arguments(raw: dict[str, Any]) -> str | None:
    function = raw.get("function") if isinstance(raw, dict) else None
    if not isinstance(function, dict):
        return None
    arguments = function.get("arguments")
    return arguments if isinstance(arguments, str) else None


def _blocks_to_openai_content(blocks: list[ContentBlock]) -> Any:
    if not blocks:
        return ""
    if len(blocks) == 1 and isinstance(blocks[0], TextBlock):
        return blocks[0].text
    serialized: list[dict[str, Any]] = []
    for block in blocks:
        if isinstance(block, TextBlock):
            serialized.append({"type": "text", "text": block.text})
        elif block.source == "url":
            serialized.append({"type": "image_url", "image_url": {"url": block.uri}})
        elif block.source == "base64":
            serialized.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{block.mime_type};base64,{block.data}"},
                }
            )
        else:
            serialized.append({"type": "text", "text": block.artifact_id or block.uri})
    return serialized


def _provider_metadata(message: dict[str, Any], *, exclude: set[str]) -> dict[str, Any]:
    return {key: value for key, value in message.items() if key not in exclude}
