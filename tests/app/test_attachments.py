"""In-memory (bytes) attachment specs — the clipboard-image ingestion branch."""

from __future__ import annotations

import base64

import pytest

from austere.app.attachments import (
    AttachmentSpec,
    ingest_user_attachments,
    validate_attachment_spec,
)
from austere.core.artifacts import InMemoryArtifactStore
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import ImageBlock


def test_validate_data_spec_normalizes_kind_and_mime():
    spec = validate_attachment_spec(AttachmentSpec(data=b"png bytes", mime_type="image/png"))

    assert spec.kind == "image"
    assert spec.mime_type == "image/png"
    assert spec.data == b"png bytes"


def test_validate_data_spec_rejects_non_image_mime():
    with pytest.raises(ValueError, match="only image attachments are supported"):
        validate_attachment_spec(AttachmentSpec(data=b"text", mime_type="text/plain"))


def test_validate_data_spec_rejects_missing_mime():
    with pytest.raises(ValueError, match="only image attachments are supported"):
        validate_attachment_spec(AttachmentSpec(data=b"payload"))


def test_validate_data_spec_rejects_empty_payload():
    with pytest.raises(ValueError, match="image attachment is empty"):
        validate_attachment_spec(AttachmentSpec(data=b"", mime_type="image/png"))


def test_validate_path_spec_rejects_empty_file(tmp_path):
    empty = tmp_path / "empty.png"
    empty.touch()
    with pytest.raises(ValueError, match="image attachment is empty"):
        validate_attachment_spec(AttachmentSpec(path=empty))


def test_ingest_empty_payload_creates_no_artifact():
    store = InMemoryArtifactStore()
    with pytest.raises(ValueError, match="image attachment is empty"):
        ingest_user_attachments("describe", [AttachmentSpec(data=b"", mime_type="image/png")], store)
    assert store.list() == []  # nothing entered the store (or, later, history)


def test_validate_data_spec_rejects_oversized_payload():
    oversized = b"x" * (MAX_IMAGE_ATTACHMENT_BYTES + 1)
    with pytest.raises(ValueError, match="exceeds maximum size"):
        validate_attachment_spec(AttachmentSpec(data=oversized, mime_type="image/png"))


def test_ingest_bytes_spec_creates_artifact_without_local_path():
    store = InMemoryArtifactStore()
    spec = AttachmentSpec(data=b"png bytes", mime_type="image/png", name="clipboard-image-1.png")

    message = ingest_user_attachments("describe", [spec], store)

    artifacts = store.list()
    assert len(artifacts) == 1
    artifact = artifacts[0]
    assert artifact.name == "clipboard-image-1.png"
    assert artifact.kind == "image"
    assert artifact.content == b"png bytes"
    assert artifact.metadata["source"] == "user_attachment"
    assert artifact.metadata["size_bytes"] == len(b"png bytes")
    assert "local_path" not in artifact.metadata

    image_blocks = [block for block in message.content if isinstance(block, ImageBlock)]
    assert len(image_blocks) == 1
    assert image_blocks[0].source == "artifact"
    assert image_blocks[0].artifact_id == artifact.id
    summary = message.content[1].text
    assert "clipboard-image-1.png" in summary


def test_ingest_bytes_spec_defaults_artifact_name():
    store = InMemoryArtifactStore()

    ingest_user_attachments("describe", [AttachmentSpec(data=b"png bytes", mime_type="image/png")], store)

    assert store.list()[0].name == "clipboard.png"


def test_bytes_attachment_resolves_to_base64_for_llm():
    store = InMemoryArtifactStore()
    message = ingest_user_attachments(
        "describe",
        [AttachmentSpec(data=b"png bytes", mime_type="image/png", name="clipboard-image-1.png")],
        store,
    )

    resolved = resolve_artifact_images_for_llm([message], store)

    image_blocks = [block for block in resolved[0].content if isinstance(block, ImageBlock)]
    assert image_blocks[0].source == "base64"
    assert image_blocks[0].mime_type == "image/png"
    assert base64.b64decode(image_blocks[0].data) == b"png bytes"
