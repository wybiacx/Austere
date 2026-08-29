from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from austere.core.llm.reasoning_details import (
    normalize_chat_reasoning_details,
    requires_structured_reasoning_replay,
)
from austere.core.tools.contracts.observation import ToolObservation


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
    metadata: dict[str, Any] = field(default_factory=dict)


ContentBlock = TextBlock | ImageBlock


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
    wire_arguments: str = ""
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


@dataclass(frozen=True)
class LLMToolSchema:
    name: str
    description: str
    input_schema: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)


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


def tool_observation_to_llm_message(observation: ToolObservation) -> LLMMessage:
    content_text = tool_observation_content(observation)
    content: list[ContentBlock] = [TextBlock(content_text)] if content_text else []
    # Image-mime artifacts additionally project as ImageBlocks so the model can
    # see them. Capability gating lives at the tool layer (read_file only mints
    # image artifacts when the runtime's vision gate is open); the projection
    # is capability-blind and derives blocks fresh from the persisted artifacts
    # on every build. The "Artifacts:" summary line stays in the text above —
    # it is the model-visible remnant when the byte budget strips the image.
    content.extend(_tool_result_image_blocks(observation))
    metadata = {
        "tool_name": observation.tool_name,
        "arguments": observation.arguments,
        "status": observation.result.status,
    }
    if observation.invocation_id:
        metadata["invocation_id"] = observation.invocation_id
    if observation.recovery is not None:
        metadata["recovered_from_journal"] = True
    if observation.result.output.context_truncated or observation.result.output.persisted is not None:
        metadata["result_output"] = _tool_result_output_metadata(observation.result.output)
    if observation.result.filesystem_effect is not None:
        metadata["filesystem_effect"] = {
            "kind": observation.result.filesystem_effect.kind.value,
            "path": observation.result.filesystem_effect.path,
            "reason": observation.result.filesystem_effect.reason,
        }
    if observation.result.termination is not None:
        metadata["termination"] = {
            "kind": observation.result.termination.kind.value,
            "reason": observation.result.termination.reason,
            "canceled_by": observation.result.termination.canceled_by,
        }
    if observation.result.provider_metadata:
        metadata["provider_metadata"] = observation.result.provider_metadata
    # result.display_metadata (and display_diff) are deliberately NOT copied:
    # they are display-only channels that reach the UI via completed events
    # and replay payloads. Keeping them out of the projection makes "never
    # projected to the LLM" a property of this function rather than of
    # adapters happening to ignore message metadata.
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


def _tool_result_output_metadata(output) -> dict:
    data = {
        "context_truncated": output.context_truncated,
        "visible_output_chars": output.visible_output_chars,
        "persist_error": output.persist_error,
    }
    if output.persisted is not None:
        data["persisted"] = {
            "uri": output.persisted.uri,
            "chars": output.persisted.chars,
            "sha256": output.persisted.sha256,
        }
    if output.truncation is not None:
        data["truncation"] = {
            "line": output.truncation.line,
            "column": output.truncation.column,
            "continue_read_offset": output.truncation.continue_read_offset,
        }
    return {key: value for key, value in data.items() if value is not None and value != ""}


def _tool_result_image_blocks(observation: ToolObservation) -> list[ImageBlock]:
    blocks: list[ImageBlock] = []
    for artifact in observation.result.artifacts:
        mime_type = artifact.mime_type or ""
        if not mime_type.startswith("image/"):
            continue
        # Only metadata["size_bytes"] feeds the block metadata: Artifact and
        # its post-engine ArtifactRef swap share metadata, so the projection
        # stays byte-identical across the swap (prompt-prefix stability).
        metadata: dict[str, Any] = {}
        size_bytes = artifact.metadata.get("size_bytes")
        if size_bytes is not None:
            metadata["size_bytes"] = size_bytes
        blocks.append(
            ImageBlock(
                source="artifact",
                artifact_id=artifact.id,
                mime_type=mime_type,
                metadata=metadata,
            )
        )
    return blocks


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
    # The Chat Completions API only accepts images in user-role messages, so
    # tool-result images ride a bridge: the tool message carries a text
    # placeholder, and after each contiguous run of tool messages one user
    # message is injected with the run's images (run order preserved).
    # Injecting after the whole run keeps every tool message directly behind
    # its assistant tool_calls message. Placeholders and labels derive only
    # from tool_call_id/artifact_id/uri, so the injected prefix is stable
    # across builds (prompt caching).
    serialized: list[dict[str, Any]] = []
    pending_bridge_parts: list[dict[str, Any]] = []

    def flush_bridge() -> None:
        if pending_bridge_parts:
            serialized.append({"role": "user", "content": list(pending_bridge_parts)})
            pending_bridge_parts.clear()

    for message in messages:
        if message.role == "tool":
            assert message.tool_result is not None
            serialized.append(serialize_llm_message_to_openai_chat(message, include_reasoning=include_reasoning))
            pending_bridge_parts.extend(_tool_result_bridge_parts(message.tool_result))
            continue
        flush_bridge()
        serialized.append(serialize_llm_message_to_openai_chat(message, include_reasoning=include_reasoning))
    flush_bridge()
    return serialized


def serialize_llm_message_to_openai_chat(message: LLMMessage, *, include_reasoning: bool = True) -> dict[str, Any]:
    if message.role == "tool":
        assert message.tool_result is not None
        return {
            "role": "tool",
            "tool_call_id": message.tool_result.tool_call_id,
            "content": _tool_blocks_to_openai_content(message.tool_result.content),
        }

    serialized: dict[str, Any] = {
        "role": message.role,
        "content": _blocks_to_openai_content(message.content),
    }
    if include_reasoning and message.reasoning is not None and _should_serialize_openai_reasoning(message.reasoning):
        # Re-normalize at send time so resumed runs with pre-normalized stream fragments replay safely.
        reasoning_details = normalize_chat_reasoning_details(message.reasoning.details)
        if message.reasoning.text and not requires_structured_reasoning_replay(reasoning_details):
            serialized[_openai_reasoning_field(message.reasoning)] = message.reasoning.text
        if reasoning_details:
            serialized["reasoning_details"] = reasoning_details
    if message.tool_calls:
        serialized["tool_calls"] = [_openai_tool_call_from_llm(call) for call in message.tool_calls]
        if serialized["content"] == "":
            serialized["content"] = None
    return serialized


def _should_serialize_openai_reasoning(reasoning: ReasoningContent) -> bool:
    return reasoning.metadata.get("wire_format") in {None, "chat_completions"}


def _openai_reasoning_field(reasoning: ReasoningContent) -> str:
    field = reasoning.metadata.get("wire_reasoning_field")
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


def _openai_tool_call_from_llm(call: LLMToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "type": "function",
        "function": {
            "name": call.name,
            "arguments": tool_call_wire_arguments(call),
        },
    }


def tool_call_wire_arguments(call: LLMToolCall) -> str:
    if call.wire_arguments:
        return call.wire_arguments
    return json.dumps(call.arguments, ensure_ascii=False, separators=(",", ":"))


def _looks_like_openai_tool_schema(raw: dict[str, Any]) -> bool:
    function = raw.get("function") if isinstance(raw, dict) else None
    return raw.get("type") == "function" and isinstance(function, dict) and "name" in function


def _tool_blocks_to_openai_content(blocks: list[ContentBlock]) -> Any:
    # Text-only tool results serialize byte-identically to the generic path;
    # images become placeholders because the API rejects image parts in
    # role="tool" — the actual image ships in the bridge user message.
    if not any(isinstance(block, ImageBlock) for block in blocks):
        return _blocks_to_openai_content(blocks)
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, TextBlock):
            if block.text:
                parts.append(block.text)
        else:
            parts.append(f"[image {image_block_ref(block)} attached in the following user message]")
    return "\n".join(parts)


def _tool_result_bridge_parts(tool_result: LLMToolResult) -> list[dict[str, Any]]:
    image_parts: list[dict[str, Any]] = []
    for block in tool_result.content:
        if not isinstance(block, ImageBlock):
            continue
        if block.source == "url":
            image_parts.append({"type": "image_url", "image_url": {"url": block.uri}})
        elif block.source == "base64":
            image_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{block.mime_type};base64,{block.data}"},
                }
            )
        else:
            # Unmaterialized artifact/file blocks never reach a healthy wire
            # path; degrade to the same text ref the generic path emits.
            image_parts.append({"type": "text", "text": image_block_ref(block)})
    if not image_parts:
        return []
    label = {"type": "text", "text": f"[image output of tool call {tool_result.tool_call_id}]"}
    return [label, *image_parts]


def image_block_ref(block: ImageBlock) -> str:
    """Canonical display name for an image block.

    The single fallback chain for every user/model-facing marker (dropped,
    omitted, unavailable, bridge placeholders): one image must print under one
    name on every path, or a transcript cannot correlate them.
    """
    return block.artifact_id or block.uri or block.mime_type or "image"


def merge_marker_into_blocks(blocks: list[ContentBlock], marker: str) -> list[ContentBlock]:
    """Append a correction marker, merged into the last text block.

    Shared merge discipline for every image-removal path (byte-budget strip,
    send-time degrade/unavailable): merged so single-block wire shapes survive
    (strict chat-completions gateways may only accept string content for tool
    messages), standalone only when no text block remains.
    """
    merged = list(blocks)
    last_text = next(
        (index for index in range(len(merged) - 1, -1, -1) if isinstance(merged[index], TextBlock)),
        None,
    )
    if last_text is None:
        merged.append(TextBlock(marker))
    else:
        last_block = merged[last_text]
        assert isinstance(last_block, TextBlock)
        merged[last_text] = TextBlock(f"{last_block.text}\n{marker}")
    return merged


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
