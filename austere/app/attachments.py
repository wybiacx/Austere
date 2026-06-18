from __future__ import annotations

import mimetypes
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from austere.core.artifacts import Artifact, ArtifactStore
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock

AttachmentKind = Literal["image", "file"]


@dataclass(frozen=True)
class AttachmentSpec:
    path: str | Path
    kind: AttachmentKind | None = None
    mime_type: str | None = None


AttachmentInput = AttachmentSpec | str | Path


def ingest_user_attachments(
    prompt: str,
    attachments: Sequence[AttachmentInput] | None,
    artifact_store: ArtifactStore,
) -> LLMMessage:
    specs = [_coerce_attachment_spec(attachment) for attachment in attachments or ()]
    blocks = [TextBlock(prompt)] if prompt else []
    if not specs:
        return LLMMessage(role="user", content=blocks)

    artifact_blocks: list[ImageBlock] = []
    summary_lines: list[str] = []
    for spec in specs:
        artifact, kind = _ingest_attachment(spec, artifact_store)
        summary_lines.append(_attachment_summary(artifact, kind))
        if kind == "image":
            artifact_blocks.append(
                ImageBlock(
                    source="artifact",
                    artifact_id=artifact.id,
                    mime_type=artifact.mime_type,
                    metadata={"size_bytes": artifact.metadata.get("size_bytes", 0)},
                )
            )

    if summary_lines:
        blocks.append(TextBlock("Attachments:\n" + "\n".join(summary_lines)))
    blocks.extend(artifact_blocks)
    return LLMMessage(role="user", content=blocks)


def _coerce_attachment_spec(attachment: AttachmentInput) -> AttachmentSpec:
    if isinstance(attachment, AttachmentSpec):
        return attachment
    return AttachmentSpec(path=attachment)


def validate_attachment_spec(spec: AttachmentSpec) -> AttachmentSpec:
    path = Path(spec.path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"attachment not found: {path}")
    if not path.is_file():
        raise ValueError(f"attachment is not a file: {path}")
    mime_type = spec.mime_type or mimetypes.guess_type(path.name)[0] or ""
    kind = spec.kind or ("image" if mime_type.startswith("image/") else "file")
    if kind != "image" or not mime_type.startswith("image/"):
        raise ValueError("file attachments are not supported yet; only image attachments are supported")
    if path.stat().st_size > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError(f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes")
    return AttachmentSpec(path=path, kind=kind, mime_type=mime_type)


def _ingest_attachment(spec: AttachmentSpec, artifact_store: ArtifactStore) -> tuple[Artifact, AttachmentKind]:
    spec = validate_attachment_spec(spec)
    path = Path(spec.path)

    data = path.read_bytes()
    mime_type = spec.mime_type or ""
    kind = spec.kind or "image"
    artifact = Artifact(
        name=path.name,
        kind=kind,
        mime_type=mime_type,
        content=data,
        metadata={
            "source": "user_attachment",
            "local_path": str(path.resolve(strict=False)),
            "size_bytes": len(data),
        },
    )
    return artifact_store.put(artifact), kind


def _attachment_summary(artifact: Artifact, kind: AttachmentKind) -> str:
    mime = artifact.mime_type or "unknown"
    return f"- {artifact.name} ({kind}, {mime}, artifact_id={artifact.id})"
