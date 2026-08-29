from __future__ import annotations

import base64
import logging
from dataclasses import replace
from pathlib import Path
from typing import Literal

from austere.core.artifacts import ArtifactStore
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.messages import (
    ContentBlock,
    ImageBlock,
    LLMMessage,
    image_block_ref,
    merge_marker_into_blocks,
)

_LOG = logging.getLogger(__name__)


def resolve_artifact_images_for_llm(
    messages: list[LLMMessage],
    artifacts: ArtifactStore,
    *,
    capabilities: ModelCapabilities | None = None,
    degrade_scope: Literal["tool", "all"] = "tool",
) -> list[LLMMessage]:
    """Materialize artifact-backed image blocks to base64 for the wire.

    A request never dies over a historical image: any materialization failure
    (missing artifact, unreadable local_path fallback, oversized payload,
    missing MIME) drops that block and surfaces an
    `[image unavailable: <refs>]` marker instead of raising — a raise here
    would re-fire on every context rebuild with no self-heal path. Markers
    follow the shared merge discipline (merge_marker_into_blocks), same as the
    byte-budget strip's.

    Capability degrade covers exactly the tool-image surface: tool-result
    images were minted under an explicit vision=True gate, so when
    `capabilities` says the CURRENT model is not explicitly vision=True (a
    cross-config resume onto a non-vision model — False would fail the
    pre-flight check on every request, None would ship and be rejected by the
    provider), tool-message images degrade to an `[image omitted ...]` marker
    and the run continues. User-message images (attachments) keep their
    pre-existing semantics untouched: explicit vision=False still fails the
    capability pre-flight loudly — better feedback for a current-turn paste —
    and None still ships optimistically.

    `degrade_scope="all"` widens the SCOPE of that degrade (same trigger) to
    every message role. It exists for the compact path: the summarizer is a
    background call whose default flat projection never ships pixels anyway,
    and a loud pre-flight failure there wedges auto-compact instead of giving
    anyone feedback — so user-message images degrade to the omission marker
    too rather than tripping require_vision_capability.
    """
    degrade = capabilities is not None and capabilities.vision is not True
    return [
        _resolve_message(
            message,
            artifacts,
            degrade_tool_images=degrade,
            degrade_user_images=degrade and degrade_scope == "all",
        )
        for message in messages
    ]


def _resolve_message(
    message: LLMMessage,
    artifacts: ArtifactStore,
    *,
    degrade_tool_images: bool = False,
    degrade_user_images: bool = False,
) -> LLMMessage:
    tool_result = message.tool_result
    if tool_result is not None:
        # Tool messages: resolve the payload list once and mirror it onto the
        # message body. Every wire serializer reads tool_result.content for
        # role="tool"; resolving both lists independently would base64-encode
        # each image twice, and after byte-budget stripping the two lists can
        # diverge — tool_result.content is the authoritative one.
        if degrade_tool_images:
            resolved = _degrade_image_blocks(tool_result.content)
        else:
            resolved = _resolve_blocks(tool_result.content, artifacts)
        if resolved is tool_result.content and message.content is tool_result.content:
            return message
        return replace(message, content=resolved, tool_result=replace(tool_result, content=resolved))
    if degrade_user_images:
        content = _degrade_image_blocks(message.content)
    else:
        content = _resolve_blocks(message.content, artifacts)
    if content is message.content:
        return message
    return replace(message, content=content)


def _degrade_image_blocks(blocks: list[ContentBlock]) -> list[ContentBlock]:
    refs = [image_block_ref(block) for block in blocks if isinstance(block, ImageBlock)]
    if not refs:
        return blocks
    kept: list[ContentBlock] = [block for block in blocks if not isinstance(block, ImageBlock)]
    marker = f"[image omitted (the active model has no vision capability): {', '.join(refs)}]"
    return merge_marker_into_blocks(kept, marker)


def _resolve_blocks(blocks: list[ContentBlock], artifacts: ArtifactStore) -> list[ContentBlock]:
    kept: list[ContentBlock] = []
    failed_refs: list[str] = []
    changed = False
    for block in blocks:
        if not isinstance(block, ImageBlock) or block.source != "artifact":
            kept.append(block)
            continue
        changed = True
        try:
            kept.append(_materialize_artifact_block(block, artifacts))
        except Exception as error:
            ref = image_block_ref(block)
            _log_materialization_failure(ref, error)
            failed_refs.append(ref)
    if not changed:
        return blocks
    if failed_refs:
        kept = merge_marker_into_blocks(kept, f"[image unavailable: {', '.join(failed_refs)}]")
    return kept


# Refs that already logged a materialization warning in this process: a
# permanently broken historical image re-degrades on every context rebuild,
# so without dedup one bad artifact would log one warning per LLM request
# until compaction carries it out of the projection. First failure warns,
# repeats drop to debug. Refs are artifact UUIDs, so the set stays bounded
# by the number of distinct broken artifacts.
_WARNED_REFS: set[str] = set()


def _log_materialization_failure(ref: str, error: Exception) -> None:
    level = logging.DEBUG if ref in _WARNED_REFS else logging.WARNING
    _WARNED_REFS.add(ref)
    _LOG.log(level, "image artifact %s could not be materialized for the LLM request: %s", ref, error)


def _materialize_artifact_block(block: ImageBlock, artifacts: ArtifactStore) -> ImageBlock:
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
