"""In-memory (bytes) attachment specs — the clipboard-image ingestion branch."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from austere.app.attachments import (
    AttachmentSpec,
    ingest_user_attachments,
    validate_attachment_spec,
)
from austere.core.artifacts import Artifact, InMemoryArtifactStore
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


@pytest.mark.parametrize("failure", ["empty", "missing", "mime", "oversized", "read"])
def test_batch_failure_preserves_existing_artifacts(tmp_path, monkeypatch, failure):
    store = InMemoryArtifactStore()
    existing = store.put(Artifact(name="existing.png", content=b"existing"))
    good = AttachmentSpec(data=b"first image", mime_type="image/png")
    path = tmp_path / "second.png"
    bad = AttachmentSpec(path=path)
    expected_error = ValueError
    if failure == "empty":
        bad = AttachmentSpec(data=b"", mime_type="image/png")
    elif failure == "missing":
        expected_error = FileNotFoundError
    elif failure == "mime":
        bad = AttachmentSpec(data=b"second image", mime_type="text/plain")
    elif failure == "oversized":
        bad = AttachmentSpec(data=b"x" * (MAX_IMAGE_ATTACHMENT_BYTES + 1), mime_type="image/png")
    else:
        path.write_bytes(b"second image")

        def fail_read(_path):
            raise OSError("attachment read failed")

        monkeypatch.setattr(Path, "read_bytes", fail_read)
        expected_error = OSError

    with pytest.raises(expected_error):
        ingest_user_attachments("describe", [good, bad], store)

    assert store.list() == [existing]


@pytest.mark.parametrize("payload", [b"", b"x" * (MAX_IMAGE_ATTACHMENT_BYTES + 1)], ids=["empty", "oversized"])
def test_batch_validates_actual_file_bytes_before_commit(tmp_path, monkeypatch, payload):
    path = tmp_path / "changed.png"
    path.write_bytes(b"initial image")
    store = InMemoryArtifactStore()
    monkeypatch.setattr(Path, "read_bytes", lambda _path: payload)

    with pytest.raises(ValueError, match="image attachment"):
        ingest_user_attachments(
            "describe", [AttachmentSpec(data=b"first image", mime_type="image/png"), path], store
        )

    assert store.list() == []


def test_successful_mixed_batch_preserves_metadata_and_message_references(tmp_path):
    path = tmp_path / "file.png"
    path.write_bytes(b"same image")
    store = InMemoryArtifactStore()

    message = ingest_user_attachments(
        "describe", [path, AttachmentSpec(data=b"same image", mime_type="image/png")], store
    )

    first, second = store.list()
    assert first.id != second.id
    assert first.name == "file.png"
    assert second.name == "clipboard.png"
    assert first.metadata == {
        "source": "user_attachment",
        "size_bytes": len(b"same image"),
        "local_path": str(path.resolve()),
    }
    assert second.metadata == {"source": "user_attachment", "size_bytes": len(b"same image")}
    assert first.content == second.content == b"same image"
    assert [block.artifact_id for block in message.content if isinstance(block, ImageBlock)] == [first.id, second.id]
