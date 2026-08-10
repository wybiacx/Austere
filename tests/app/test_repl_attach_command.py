from __future__ import annotations

import pytest

from austere.app.attachments import (
    MAX_IMAGE_ATTACHMENT_BYTES,
)
from austere.app.repl import (
    _parse_attach_path_arg,
)
from tests.helpers.repl_commands import (
    RecordingReplUI,
    _handle_command,
    _runtime,
)


@pytest.mark.asyncio
async def test_attach_command_adds_pending_attachment_and_clear_removes_it(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    pending = []

    await _handle_command(f"/attach {image_path}", runtime, frontend, pending_attachments=pending)
    await _handle_command("/clear", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.info_messages[0] == "attached: image.png"
    assert frontend.info_messages[1] == "conversation cleared."


@pytest.mark.asyncio
async def test_attach_command_accepts_double_quoted_path_with_spaces(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_dir = tmp_path / "image dir"
    image_dir.mkdir()
    image_path = image_dir / "image file.png"
    image_path.write_bytes(b"png bytes")
    pending = []

    await _handle_command(f'/attach "{image_path}"', runtime, frontend, pending_attachments=pending)

    assert len(pending) == 1
    assert pending[0].path == image_path
    assert frontend.info_messages[0] == "attached: image file.png"
    assert frontend.error_messages == []


@pytest.mark.asyncio
async def test_attach_command_accepts_single_quoted_path_with_spaces(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_dir = tmp_path / "image dir"
    image_dir.mkdir()
    image_path = image_dir / "single quoted.png"
    image_path.write_bytes(b"png bytes")
    pending = []

    await _handle_command(f"/attach '{image_path}'", runtime, frontend, pending_attachments=pending)

    assert len(pending) == 1
    assert pending[0].path == image_path
    assert frontend.info_messages[0] == "attached: single quoted.png"
    assert frontend.error_messages == []


@pytest.mark.asyncio
async def test_attach_command_reports_usage_when_path_missing(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    pending = []

    await _handle_command("/attach", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert "usage: /attach <path>" in frontend.info_messages
    assert frontend.error_messages == []


@pytest.mark.asyncio
async def test_attach_command_rejects_unmatched_quote(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    pending = []

    await _handle_command('/attach "unterminated image.png', runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.error_messages == ["No closing quotation"]
    assert frontend.info_messages == []


def test_parse_attach_path_arg_preserves_windows_backslashes():
    assert _parse_attach_path_arg(r"/attach C:\Users\me\image.png") == r"C:\Users\me\image.png"
    assert (
        _parse_attach_path_arg(r'/attach "C:\Users\me\My Images\image file.png"')
        == r"C:\Users\me\My Images\image file.png"
    )


@pytest.mark.asyncio
async def test_attach_command_rejects_non_image_without_pending_attachment(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    document_path = tmp_path / "doc.txt"
    document_path.write_text("hello", encoding="utf-8")
    pending = []

    await _handle_command(f"/attach {document_path}", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.error_messages == ["file attachments are not supported yet; only image attachments are supported"]


@pytest.mark.asyncio
async def test_attach_command_rejects_oversized_image_without_pending_attachment(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_path = tmp_path / "large.png"
    image_path.write_bytes(b"x" * (MAX_IMAGE_ATTACHMENT_BYTES + 1))
    pending = []

    await _handle_command(f"/attach {image_path}", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.error_messages == [
        f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes"
    ]
