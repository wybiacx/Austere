from __future__ import annotations

import base64

from austere.core.artifacts import Artifact, InMemoryArtifactStore
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolResult, TextBlock


def _store_with_image() -> tuple[InMemoryArtifactStore, Artifact]:
    store = InMemoryArtifactStore()
    artifact = store.put(Artifact(name="shot.png", kind="image", mime_type="image/png", content=b"png bytes"))
    return store, artifact


def _artifact_block(artifact: Artifact) -> ImageBlock:
    return ImageBlock(source="artifact", artifact_id=artifact.id, mime_type="image/png", metadata={"size_bytes": 9})


def test_tool_message_resolves_payload_once_and_mirrors_content():
    # The projection mirrors tool_result.content onto message.content as the
    # SAME list; resolution must materialize the payload once and keep the
    # mirror — resolving both lists independently would base64-encode each
    # image twice per build.
    store, artifact = _store_with_image()
    shared: list = [TextBlock("read"), _artifact_block(artifact)]
    message = LLMMessage(
        role="tool",
        content=shared,
        tool_result=LLMToolResult(tool_call_id="call_1", content=shared),
    )

    [resolved] = resolve_artifact_images_for_llm([message], store)

    assert resolved.tool_result is not None
    assert resolved.content is resolved.tool_result.content
    image_block = resolved.tool_result.content[1]
    assert isinstance(image_block, ImageBlock)
    assert image_block.source == "base64"
    assert image_block.data == base64.b64encode(b"png bytes").decode("ascii")


def test_tool_message_mirror_follows_stripped_payload():
    # After byte-budget stripping the two lists can diverge in a hand-built
    # message; tool_result.content is the authoritative payload and resolution
    # re-mirrors it, so nothing stripped can ride back in via message.content.
    store, artifact = _store_with_image()
    message = LLMMessage(
        role="tool",
        content=[TextBlock("stale mirror"), _artifact_block(artifact)],
        tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("read")]),
    )

    [resolved] = resolve_artifact_images_for_llm([message], store)

    assert resolved.content == resolved.tool_result.content == [TextBlock("read")]


def test_text_only_tool_message_is_returned_unchanged():
    store, _ = _store_with_image()
    shared: list = [TextBlock("read")]
    message = LLMMessage(
        role="tool",
        content=shared,
        tool_result=LLMToolResult(tool_call_id="call_1", content=shared),
    )

    [resolved] = resolve_artifact_images_for_llm([message], store)

    assert resolved is message


def test_missing_artifact_degrades_to_merged_placeholder_instead_of_raising():
    # A raise here would re-fire on every context rebuild with no self-heal:
    # the request must always build, with the failure visible as a marker.
    # The marker merges into the last text block (same discipline as the
    # byte-budget strip) so the tool message keeps its single-block shape —
    # strict chat gateways may only accept string tool content.
    store = InMemoryArtifactStore()
    shared: list = [
        TextBlock("read"),
        ImageBlock(source="artifact", artifact_id="gone", mime_type="image/png"),
    ]
    message = LLMMessage(
        role="tool",
        content=shared,
        tool_result=LLMToolResult(tool_call_id="call_1", content=shared),
    )

    [resolved] = resolve_artifact_images_for_llm([message], store)

    assert resolved.tool_result.content == [TextBlock("read\n[image unavailable: gone]")]

    from austere.core.llm.messages import serialize_llm_messages_to_openai_chat

    [serialized] = serialize_llm_messages_to_openai_chat([resolved])
    assert serialized["content"] == "read\n[image unavailable: gone]"


def test_partial_materialization_keeps_resolved_images_and_merges_failed_refs():
    store, artifact = _store_with_image()
    blocks: list = [
        TextBlock("read"),
        ImageBlock(source="artifact", artifact_id="gone_a", mime_type="image/png"),
        _artifact_block(artifact),
        ImageBlock(source="artifact", artifact_id="gone_b", mime_type="image/png"),
    ]
    message = LLMMessage(role="user", content=blocks)

    [resolved] = resolve_artifact_images_for_llm([message], store)

    text_block, image_block = resolved.content
    assert isinstance(image_block, ImageBlock)
    assert image_block.source == "base64"
    assert isinstance(text_block, TextBlock)
    assert text_block.text == "read\n[image unavailable: gone_a, gone_b]"


def test_unreadable_local_path_fallback_degrades_to_placeholder(tmp_path):
    store = InMemoryArtifactStore()
    artifact = store.put(
        Artifact(
            name="shot.png",
            kind="image",
            mime_type="image/png",
            content=None,
            metadata={"size_bytes": 9, "local_path": str(tmp_path / "gone.png")},
        )
    )
    message = LLMMessage(role="user", content=[_artifact_block(artifact)])

    [resolved] = resolve_artifact_images_for_llm([message], store)

    assert resolved.content == [TextBlock(f"[image unavailable: {artifact.id}]")]


def test_content_less_artifact_materializes_from_local_path(tmp_path):
    image_path = tmp_path / "shot.png"
    image_path.write_bytes(b"png bytes")
    store = InMemoryArtifactStore()
    artifact = store.put(
        Artifact(
            name="shot.png",
            kind="image",
            mime_type="image/png",
            content=None,
            metadata={"size_bytes": 9, "local_path": str(image_path)},
        )
    )
    message = LLMMessage(role="user", content=[_artifact_block(artifact)])

    [resolved] = resolve_artifact_images_for_llm([message], store)

    [block] = resolved.content
    assert isinstance(block, ImageBlock)
    assert block.source == "base64"
    assert block.data == base64.b64encode(b"png bytes").decode("ascii")


def _capabilities(vision):
    from austere.core.llm.capabilities import ModelCapabilities

    return ModelCapabilities(vision=vision)


def test_tool_images_degrade_when_model_vision_is_not_explicitly_true():
    # Cross-config resume: tool images were minted under an explicit
    # vision=True gate; a current model that is not explicitly True gets a
    # merged omission marker instead of an image that would either fail the
    # pre-flight check (False) or be rejected by the provider (None).
    store, artifact = _store_with_image()
    for vision in (False, None):
        shared: list = [TextBlock("read"), _artifact_block(artifact)]
        message = LLMMessage(
            role="tool",
            content=shared,
            tool_result=LLMToolResult(tool_call_id="call_1", content=shared),
        )

        [resolved] = resolve_artifact_images_for_llm([message], store, capabilities=_capabilities(vision))

        expected = TextBlock(f"read\n[image omitted (the active model has no vision capability): {artifact.id}]")
        assert resolved.tool_result.content == [expected]
        assert resolved.content == [expected]


def test_tool_images_materialize_when_model_vision_is_true():
    store, artifact = _store_with_image()
    shared: list = [TextBlock("read"), _artifact_block(artifact)]
    message = LLMMessage(
        role="tool",
        content=shared,
        tool_result=LLMToolResult(tool_call_id="call_1", content=shared),
    )

    [resolved] = resolve_artifact_images_for_llm([message], store, capabilities=_capabilities(True))

    image_block = resolved.tool_result.content[1]
    assert isinstance(image_block, ImageBlock)
    assert image_block.source == "base64"


def test_user_attachment_images_are_untouched_by_capability_degrade():
    # User attachments keep their pre-existing semantics: resolution
    # materializes them regardless of vision, and an explicit vision=False
    # still fails loudly at the capability pre-flight — better feedback for a
    # current-turn paste than a silent omission.
    store, artifact = _store_with_image()
    message = LLMMessage(role="user", content=[_artifact_block(artifact)])

    [resolved] = resolve_artifact_images_for_llm([message], store, capabilities=_capabilities(False))

    [block] = resolved.content
    assert isinstance(block, ImageBlock)
    assert block.source == "base64"


def test_degrade_scope_all_covers_user_message_images():
    # The compact path's scope: same vision trigger, but user-message images
    # degrade to the omission marker too instead of materializing into a
    # payload that trips require_vision_capability and wedges auto-compact.
    store, artifact = _store_with_image()
    for vision in (False, None):
        message = LLMMessage(role="user", content=[TextBlock("paste"), _artifact_block(artifact)])

        [resolved] = resolve_artifact_images_for_llm(
            [message], store, capabilities=_capabilities(vision), degrade_scope="all"
        )

        expected = TextBlock(f"paste\n[image omitted (the active model has no vision capability): {artifact.id}]")
        assert resolved.content == [expected]


def test_degrade_scope_all_still_materializes_under_explicit_vision():
    # Scope widens WHERE the degrade applies, never WHEN: an explicitly
    # vision=True model materializes user images on the compact path too.
    store, artifact = _store_with_image()
    message = LLMMessage(role="user", content=[_artifact_block(artifact)])

    [resolved] = resolve_artifact_images_for_llm(
        [message], store, capabilities=_capabilities(True), degrade_scope="all"
    )

    [block] = resolved.content
    assert isinstance(block, ImageBlock)
    assert block.source == "base64"
