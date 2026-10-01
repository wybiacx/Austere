from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from austere.app.attachments import MAX_IMAGE_ATTACHMENT_BYTES, PromptSubmission
from austere.tui.clipboard import ClipboardContent
from austere.tui.controls import input_app as input_app_module
from tests.helpers.tui_input_app import _bindings, _controller, _patch_clipboard


@pytest.mark.asyncio
async def test_paste_image_inserts_placeholder_and_accept_binds_spec(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    controller._buffer.text = "describe "
    controller._buffer.cursor_position = len(controller._buffer.text)

    await controller._paste_from_clipboard()

    assert controller._buffer.text == "describe [image #1] "
    controller._accept(controller._buffer)
    submission = await controller.next_submission()
    assert submission.text == "describe [image #1] "
    assert len(submission.attachments) == 1
    spec = submission.attachments[0]
    assert spec.data == b"png bytes"
    assert spec.mime_type == "image/png"
    assert spec.name == "clipboard-image-1.png"
    assert controller._draft_attachments == {}  # drafts consumed by accept


@pytest.mark.asyncio
async def test_alt_v_pastes_without_triggering_escape(monkeypatch):
    controller = _controller()
    controller._submit("already queued")
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    binding = _bindings(controller)[("escape", "v")]
    invalidated: list[bool] = []

    await binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: invalidated.append(True))))

    assert controller.pending() == ["already queued"]
    assert not controller.stop_event.is_set()
    assert controller._buffer.text == "[image #1] "
    assert len(controller._draft_attachments) == 1
    assert invalidated == [True]


@pytest.mark.asyncio
async def test_alt_v_text_falls_back_to_plain_insert(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="text", text="pasted words"))
    binding = _bindings(controller)[("escape", "v")]

    await binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller._buffer.text == "pasted words"
    assert controller._draft_attachments == {}
    assert not controller.stop_event.is_set()


@pytest.mark.asyncio
async def test_deleting_placeholder_drops_the_attachment(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()

    controller._buffer.text = "no image after all"
    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert submission.attachments == ()
    assert controller._draft_attachments == {}  # deleted draft is discarded too


@pytest.mark.asyncio
async def test_paste_two_images_binds_in_order_of_appearance(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"first", mime_type="image/png"))
    await controller._paste_from_clipboard()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"second", mime_type="image/png"))
    await controller._paste_from_clipboard()

    # Reorder the placeholders: the bound attachments follow text order.
    controller._buffer.text = "[image #2] before [image #1]"
    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert [spec.data for spec in submission.attachments] == [b"second", b"first"]


@pytest.mark.asyncio
async def test_paste_placeholder_only_is_submittable(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()

    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert submission.text.strip() == "[image #1]"
    assert len(submission.attachments) == 1


@pytest.mark.asyncio
async def test_paste_oversized_image_notifies_and_leaves_buffer(monkeypatch):
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    oversized = b"x" * (MAX_IMAGE_ATTACHMENT_BYTES + 1)
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=oversized, mime_type="image/png"))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == ""
    assert controller._draft_attachments == {}
    assert notes and notes[0][1] is True  # error notification


@pytest.mark.asyncio
async def test_paste_image_file_reference_binds_path_spec(monkeypatch, tmp_path):
    image_path = tmp_path / "shot.png"
    image_path.write_bytes(b"png bytes")
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="file", path=str(image_path)))

    await controller._paste_from_clipboard()
    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert submission.text.strip() == "[image #1]"
    spec = submission.attachments[0]
    assert spec.data is None
    assert str(spec.path) == str(image_path)
    assert spec.mime_type == "image/png"


@pytest.mark.asyncio
async def test_paste_non_image_file_reference_notifies_error(monkeypatch, tmp_path):
    document = tmp_path / "notes.txt"
    document.write_text("hello")
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    _patch_clipboard(monkeypatch, ClipboardContent(kind="file", path=str(document)))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == ""
    assert notes and notes[0][1] is True


@pytest.mark.asyncio
async def test_paste_text_falls_back_to_plain_insert(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="text", text="pasted words"))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == "pasted words"
    assert controller._draft_attachments == {}


@pytest.mark.asyncio
async def test_clear_input_discards_pasted_drafts(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()
    assert controller._draft_attachments

    binding = _bindings(controller)[("c-l",)]
    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller._draft_attachments == {}
    # Re-typing (or history-recalling) the old placeholder must not re-bind
    # the abandoned image.
    controller._buffer.text = "look at [image #1]"
    controller._accept(controller._buffer)
    submission = await controller.next_submission()
    assert submission.attachments == ()


@pytest.mark.asyncio
async def test_ctrl_c_discards_pasted_drafts(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()
    assert controller._draft_attachments

    binding = _bindings(controller)[("c-c",)]
    binding.handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-c")],
            app=SimpleNamespace(exit=lambda **kw: None, invalidate=lambda: None),
        )
    )

    assert controller._draft_attachments == {}
    assert controller._buffer.text == ""


def _gated_clipboard(monkeypatch, content: ClipboardContent) -> threading.Event:
    """Patch read_clipboard to block until the returned event is set."""
    release = threading.Event()

    def slow_read() -> ClipboardContent:
        release.wait(2)
        return content

    monkeypatch.setattr(input_app_module, "read_clipboard", slow_read)
    return release


@pytest.mark.asyncio
async def test_paste_finishing_after_submit_is_discarded(monkeypatch):
    # An async clipboard read outliving the draft it was started in must NOT
    # insert its placeholder into the next message's buffer.
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    release = _gated_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    controller._buffer.text = "message A"

    task = asyncio.create_task(controller._paste_from_clipboard())
    await asyncio.sleep(0)  # the paste captured its epoch and awaits the read
    controller._accept(controller._buffer)  # user submits mid-read
    controller._buffer.reset()  # prompt_toolkit clears the buffer after accept
    release.set()
    await task

    submission = await controller.next_submission()
    assert submission == PromptSubmission(text="message A")  # no attachment
    assert controller._buffer.text == ""  # nothing leaked into the next draft
    assert controller._draft_attachments == {}
    assert any("discarded" in message for message, _error in notes)


@pytest.mark.asyncio
async def test_paste_finishing_after_clear_input_is_discarded(monkeypatch):
    controller = _controller()
    release = _gated_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    controller._buffer.text = "half typed"

    task = asyncio.create_task(controller._paste_from_clipboard())
    await asyncio.sleep(0)
    binding = _bindings(controller)[("c-l",)]
    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))
    release.set()
    await task

    assert controller._buffer.text == ""
    assert controller._draft_attachments == {}


@pytest.mark.asyncio
async def test_paste_finishing_after_conversation_reset_is_silent(monkeypatch):
    notes = []
    controller = _controller(notify=lambda *args: notes.append(args))
    release = _gated_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    task = asyncio.create_task(controller._paste_from_clipboard())
    await asyncio.sleep(0)
    controller.reset_conversation()
    controller._buffer.text = "new draft"
    release.set()
    await task
    assert controller._buffer.text == "new draft"
    assert controller._draft_attachments == {}
    assert notes == []


@pytest.mark.asyncio
async def test_paste_finishing_in_same_draft_still_attaches(monkeypatch):
    # Control case for the epoch guard: no submit/clear between start and
    # finish — the slow paste must still land in the current draft.
    controller = _controller()
    release = _gated_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    controller._buffer.text = "describe "
    controller._buffer.cursor_position = len(controller._buffer.text)

    task = asyncio.create_task(controller._paste_from_clipboard())
    await asyncio.sleep(0)
    release.set()
    await task

    assert controller._buffer.text == "describe [image #1] "
    assert len(controller._draft_attachments) == 1


@pytest.mark.asyncio
async def test_paste_empty_clipboard_notifies_hint(monkeypatch):
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    _patch_clipboard(monkeypatch, ClipboardContent(kind="empty"))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == ""
    assert notes and notes[0][1] is False  # hint, not an error
