from __future__ import annotations

import html
import mimetypes
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from austere.core.artifacts import Artifact, ArtifactStore
from austere.core.context.history_metadata import HostContext
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock

AttachmentKind = Literal["image", "file"]


@dataclass(frozen=True)
class AttachmentSpec:
    # Either a filesystem path OR in-memory bytes (`data`, e.g. a clipboard
    # image). When `data` is set the path is ignored and `name` labels the
    # artifact; `mime_type` is then required and must be an image type.
    path: str | Path = ""
    kind: AttachmentKind | None = None
    mime_type: str | None = None
    data: bytes | None = None
    name: str | None = None


AttachmentInput = AttachmentSpec | str | Path


@dataclass(frozen=True)
class PromptSubmission:
    """One user prompt read from the UI: the text plus its bound attachments.

    Attachments pasted into the input box (Ctrl+V) belong to the specific
    message being typed — with type-ahead several submissions can queue, so the
    binding must travel with the text instead of a global "next message" list.
    """

    text: str
    attachments: tuple[AttachmentSpec, ...] = ()


def render_host_context(context: Sequence[HostContext]) -> str:
    """The model-facing text of a message's host context (one text block).

    Readers locate the block by re-rendering the items recorded in history
    metadata, so this must stay deterministic.
    """
    parts = []
    for item in context:
        attributes = f'label="{html.escape(item.label, quote=True)}"'
        if item.ref:
            attributes += f' ref="{html.escape(item.ref, quote=True)}"'
        parts.append(f"<host-context {attributes}>\n{item.content}\n</host-context>")
    return "\n\n".join(parts)


def ingest_user_attachments(
    prompt: str,
    attachments: Sequence[AttachmentInput] | None,
    artifact_store: ArtifactStore,
    *,
    context: Sequence[HostContext] = (),
) -> LLMMessage:
    specs = [_coerce_attachment_spec(attachment) for attachment in attachments or ()]
    blocks = [TextBlock(prompt)] if prompt else []
    if context:
        blocks.append(TextBlock(render_host_context(context)))
    if not specs:
        return LLMMessage(role="user", content=blocks)

    prepared = [_prepare_attachment(spec) for spec in specs]
    artifact_blocks: list[ImageBlock] = []
    summary_lines: list[str] = []
    for artifact, kind in prepared:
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
    message = LLMMessage(role="user", content=blocks)
    # Reading, validation, and message construction can all fail. Commit only
    # after they have succeeded for the entire batch.
    artifact_store.put_many(artifact for artifact, _kind in prepared)
    return message


def user_prompt_text(message: LLMMessage) -> str:
    """The prompt the user actually typed, without the generated summary.

    ``ingest_user_attachments`` lays a user message out as ``[prompt?]
    [host context?] [attachment summary] [attachment blocks...]`` and skips the prompt block
    entirely when the prompt is empty — so "the first text block" is the
    summary, not the prompt, for an attachment-only message. This reads that
    layout back; keeping it next to the writer is what stops the two from
    drifting apart.

    Detection is structural (a message carrying attachment blocks ends its
    text blocks with the summary), never a match on the summary's wording, so
    a prompt that happens to start with "Attachments:" survives intact.
    """
    texts = [block.text for block in message.content if isinstance(block, TextBlock)]
    if texts and len(message.content) > len(texts):
        texts.pop()
    return texts[0] if texts else ""


def _coerce_attachment_spec(attachment: AttachmentInput) -> AttachmentSpec:
    if isinstance(attachment, AttachmentSpec):
        return attachment
    return AttachmentSpec(path=attachment)


def validate_attachment_spec(spec: AttachmentSpec) -> AttachmentSpec:
    if spec.data is not None:
        return _validate_data_spec(spec)
    path = Path(spec.path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"attachment not found: {path}")
    if not path.is_file():
        raise ValueError(f"attachment is not a file: {path}")
    mime_type = spec.mime_type or mimetypes.guess_type(path.name)[0] or ""
    kind = spec.kind or ("image" if mime_type.startswith("image/") else "file")
    if kind != "image" or not mime_type.startswith("image/"):
        raise ValueError("file attachments are not supported yet; only image attachments are supported")
    size = path.stat().st_size
    if size == 0:
        raise ValueError(f"image attachment is empty: {path}")
    if size > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError(f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes")
    return AttachmentSpec(path=path, kind=kind, mime_type=mime_type)


def _validate_data_spec(spec: AttachmentSpec) -> AttachmentSpec:
    data = spec.data or b""
    mime_type = spec.mime_type or ""
    kind = spec.kind or ("image" if mime_type.startswith("image/") else "file")
    if kind != "image" or not mime_type.startswith("image/"):
        raise ValueError("file attachments are not supported yet; only image attachments are supported")
    if not data:
        # Fail fast: an empty image would enter run history as an artifact and
        # be re-sent (and rejected by the provider) on every following turn.
        raise ValueError("image attachment is empty")
    if len(data) > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError(f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes")
    return AttachmentSpec(data=data, name=spec.name, kind=kind, mime_type=mime_type)


def _prepare_attachment(spec: AttachmentSpec) -> tuple[Artifact, AttachmentKind]:
    spec = validate_attachment_spec(spec)
    if spec.data is not None:
        # In-memory attachment (clipboard image): no filesystem path exists, so
        # no local_path metadata — resolution always uses the stored bytes.
        artifact = Artifact(
            name=spec.name or "clipboard.png",
            kind=spec.kind or "image",
            mime_type=spec.mime_type or "",
            content=spec.data,
            metadata={
                "source": "user_attachment",
                "size_bytes": len(spec.data),
            },
        )
        return artifact, spec.kind or "image"
    path = Path(spec.path)

    data = path.read_bytes()
    # The file may have changed since stat() in validate_attachment_spec.
    # Validate the payload that will actually enter history and persistence.
    if not data:
        raise ValueError(f"image attachment is empty: {path}")
    if len(data) > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError(f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes")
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
    return artifact, kind


def _attachment_summary(artifact: Artifact, kind: AttachmentKind) -> str:
    mime = artifact.mime_type or "unknown"
    return f"- {artifact.name} ({kind}, {mime}, artifact_id={artifact.id})"
