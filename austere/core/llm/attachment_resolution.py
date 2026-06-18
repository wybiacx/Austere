from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path

from austere.core.artifacts import ArtifactStore
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.messages import ContentBlock, ImageBlock, LLMMessage


def resolve_artifact_images_for_llm(messages: list[LLMMessage], artifacts: ArtifactStore) -> list[LLMMessage]:
    return [_resolve_message(message, artifacts) for message in messages]


def _resolve_message(message: LLMMessage, artifacts: ArtifactStore) -> LLMMessage:
    content = _resolve_blocks(message.content, artifacts)
    tool_result = message.tool_result
    if tool_result is not None:
        tool_result = replace(tool_result, content=_resolve_blocks(tool_result.content, artifacts))
    if content is message.content and tool_result is message.tool_result:
        return message
    return replace(message, content=content, tool_result=tool_result)


def _resolve_blocks(blocks: list[ContentBlock], artifacts: ArtifactStore) -> list[ContentBlock]:
    resolved: list[ContentBlock] | None = None
    for index, block in enumerate(blocks):
        replacement = _resolve_block(block, artifacts)
        if replacement is block:
            continue
        if resolved is None:
            resolved = list(blocks)
        resolved[index] = replacement
    return blocks if resolved is None else resolved


def _resolve_block(block: ContentBlock, artifacts: ArtifactStore) -> ContentBlock:
    if not isinstance(block, ImageBlock) or block.source != "artifact":
        return block
    artifact_id = block.artifact_id
    artifact = artifacts.get(artifact_id)
    if artifact is None:
        raise ValueError(f"image artifact not found: {artifact_id}")
    content = artifact.content
    if not isinstance(content, bytes):
        local_path = artifact.metadata.get("local_path")
        if not isinstance(local_path, str) or not local_path:
            raise ValueError(f"image artifact content is not bytes: {artifact_id}")
        path = Path(local_path).expanduser()
        if path.stat().st_size > MAX_IMAGE_ATTACHMENT_BYTES:
            raise ValueError(f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes")
        content = path.read_bytes()
    if len(content) > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError(f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes")
    mime_type = block.mime_type or artifact.mime_type
    if not mime_type:
        raise ValueError(f"image artifact MIME type is missing: {artifact_id}")
    return ImageBlock(
        source="base64",
        data=base64.b64encode(content).decode("ascii"),
        mime_type=mime_type,
        artifact_id=artifact_id,
    )
