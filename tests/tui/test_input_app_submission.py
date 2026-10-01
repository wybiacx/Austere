from __future__ import annotations

from types import SimpleNamespace

import pytest

from austere.app.attachments import PromptSubmission
from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter
from austere.tui.clipboard import ClipboardContent
from tests.helpers.tui_input_app import _controller, _patch_clipboard


@pytest.mark.asyncio
async def test_set_draft_replaces_the_current_draft(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()
    epoch = controller._buffer_epoch

    controller.set_draft("回填的原文\n第二行")

    assert controller._buffer.text == "回填的原文\n第二行"
    assert controller._buffer.cursor_position == len(controller._buffer.text)
    # The overwritten draft's pasted image must not re-bind to the new text.
    assert controller._draft_attachments == {}
    assert controller._buffer_epoch == epoch + 1


@pytest.mark.asyncio
async def test_conversation_reset_discards_input_and_transient_state(monkeypatch):
    controller = _controller()
    history = controller._buffer.history
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()
    controller._accept(controller._buffer)
    await controller._paste_from_clipboard()
    controller._arm_exit_confirm()
    controller._focused_chip = controller._expanded_chip = "shell"
    controller._panel_selected = 2
    controller._arm_kill_confirm("old-task")
    controller.chat_copy.hint = "copied"
    epoch = controller._buffer_epoch

    controller.reset_conversation()

    assert controller.pending() == []
    assert not controller._item_event.is_set()
    assert controller._buffer.text == ""
    assert controller._buffer.cursor_position == 0
    assert controller._draft_attachments == {}
    assert controller._buffer_epoch == epoch + 1
    assert controller._buffer.history is history
    assert controller._exit_confirm_timer is None
    assert not controller._exit_confirm_active
    assert controller._focused_chip is controller._expanded_chip is None
    assert controller._panel_selected == 0
    assert controller._kill_confirm is controller._kill_confirm_timer is None
    assert controller.chat_copy.hint == ""
    controller._submit("fresh input")
    assert await controller.next_submission() == PromptSubmission(text="fresh input")


@pytest.mark.asyncio
async def test_conversation_reset_preserves_pending_exit_signal():
    controller = _controller()
    controller._submit("discard")
    controller._signal_interrupt(EOFError())
    controller.reset_conversation()
    assert controller._item_event.is_set()
    assert controller.pending() == []
    with pytest.raises(EOFError):
        await controller.next_submission()


def test_accept_handler_queues_and_clears():
    controller = _controller()
    controller._buffer.text = "hello"
    keep = controller._accept(controller._buffer)
    assert keep is False  # buffer is cleared after accept
    assert controller.pending() == ["hello"]


def test_accept_handler_ignores_blank_input():
    controller = _controller()
    for blank in ("", "   ", "\n", "  \t "):
        controller._buffer.text = blank
        assert controller._accept(controller._buffer) is False
    assert controller.pending() == []  # nothing queued for blank Enter


@pytest.mark.asyncio
async def test_next_submission_returns_queued_text():
    controller = _controller()
    controller._submit("hello")
    assert (await controller.next_submission()) == PromptSubmission(text="hello")


@pytest.mark.asyncio
async def test_next_submission_drains_in_order_and_clears_pending():
    controller = _controller()
    controller._submit("one")
    controller._submit("two")
    assert (await controller.next_submission()).text == "one"
    assert controller.pending() == ["two"]
    assert (await controller.next_submission()).text == "two"
    assert controller.pending() == []


@pytest.mark.asyncio
async def test_next_submission_reraises_interrupt():
    controller = _controller()
    controller._signal_interrupt(EOFError())
    with pytest.raises(EOFError):
        await controller.next_submission()


def test_pending_fragments_render_indented_marker():
    controller = _controller()
    controller._submit("do a thing")
    text = "".join(fragment for _style, fragment in controller._pending_fragments())
    assert "  > do a thing" in text


def test_prefill_input_is_a_noop_without_a_running_input_owner():
    # Non-tty / modal one-shot reads have no draft to fill; must not crash.
    frontend = TerminalAdapter(PolicySet())
    assert frontend._controller is None

    frontend.prefill_input("rolled back text")


def test_prefill_input_sets_the_controller_draft():
    frontend = TerminalAdapter(PolicySet())
    controller = _controller()
    frontend._controller = controller
    controller._loop_task = SimpleNamespace(done=lambda: False)  # pretend it runs

    frontend.prefill_input("rolled back text")

    assert controller._buffer.text == "rolled back text"
