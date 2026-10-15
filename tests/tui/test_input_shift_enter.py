import asyncio
from collections import deque
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.application.current import set_app
from prompt_toolkit.completion import Completion
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from austere.app.attachments import AttachmentSpec
from austere.tui.controls.input_app import ReplInputController
from austere.tui.controls.input_compat import NativeShiftEnter, compatible_input
from austere.tui.controls.modal import input_panel
from austere.tui.controls.select import build_select_panel
from tests.helpers.tui_input_app import _controller

SEQUENCES = ("\x1b[27;2;13~", "\x1b[13;2u")
SHIFT_INPUTS = (*SEQUENCES, NativeShiftEnter(Keys.ControlM, "\r"))


def _feed(controller, text):
    parser = Vt100Parser(controller._app.key_processor.feed)
    with set_app(controller._app), compatible_input(SimpleNamespace(vt100_parser=parser)):
        if isinstance(text, KeyPress):
            controller._app.key_processor.feed(text)
        else:
            parser.feed(text)
            parser.flush()
        controller._app.key_processor.process_keys()


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", SHIFT_INPUTS)
async def test_shift_enter_preserves_draft_and_attachments(sequence):
    controller = _controller()
    attachment = AttachmentSpec(path="draft.png", mime_type="image/png")
    controller._buffer.text = "ab [image #1]"
    controller._buffer.cursor_position = 1
    controller._draft_attachments["[image #1]"] = attachment
    epoch = controller._buffer_epoch
    _feed(controller, sequence)
    assert controller._buffer.text == "a\nb [image #1]"
    assert controller.pending() == []
    assert controller._draft_attachments == {"[image #1]": attachment}
    assert controller._buffer_epoch == epoch


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", SEQUENCES)
async def test_pipe_shift_enter_then_default_enter(sequence):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        controller = ReplInputController(
            status_row=lambda: [], exec_region=lambda: [], cycle_approval_mode=lambda: None
        )
        rendered = asyncio.Event()
        controller._app.after_render += lambda app: rendered.set()
        controller.start()
        try:
            await asyncio.wait_for(rendered.wait(), 2)
            controller._buffer.text = "draft"
            controller._buffer.cursor_position = 5
            handled = asyncio.Event()
            controller._app.key_processor.after_key_press += lambda processor: handled.set()
            pipe.send_text(sequence)
            await asyncio.wait_for(handled.wait(), 2)
            assert controller._buffer.text == "draft\n"
            assert controller.pending() == []
            pipe.send_text("\r")
            submission = await asyncio.wait_for(controller.next_submission(), 2)
            assert submission.text == "draft\n"
            assert controller._buffer.text == ""
        finally:
            await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "   ", "\n", " \t "])
async def test_default_enter_ignores_blank_input(text):
    controller = _controller()
    controller._buffer.text = text
    _feed(controller, "\r")
    assert controller.pending() == []
    assert controller._buffer.text == ""


@pytest.mark.asyncio
async def test_shift_enter_and_ctrl_j_share_completion_behavior():
    results = []
    for sequence in (*SHIFT_INPUTS, "\n"):
        controller = _controller()
        controller._buffer.text = "/he"
        controller._buffer.cursor_position = 3
        controller._buffer._set_completions([Completion("/help", start_position=-3)])
        _feed(controller, sequence)
        results.append((controller._buffer.text, controller._buffer.complete_state, controller.pending()))
    assert results == [("/he\n", None, [])] * len(results)


@pytest.mark.asyncio
async def test_default_enter_with_completion_still_submits():
    controller = _controller()
    controller._buffer.text = "/he"
    controller._buffer.cursor_position = 3
    controller._buffer._set_completions([Completion("/help", start_position=-3)])
    _feed(controller, "\r")
    assert controller.pending() == ["/he"]
    assert controller._buffer.text == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", SHIFT_INPUTS)
async def test_consecutive_shift_enter_only_inserts_newlines(sequence):
    controller = _controller()
    for _ in range(3):
        _feed(controller, sequence)
    assert controller._buffer.text == "\n\n\n"
    assert controller.pending() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", (*SHIFT_INPUTS, "\r"))
async def test_task_chips_and_panel_keep_enter_ownership(sequence):
    controller = _controller(nav_chips=lambda: ("shell",), panel_task_ids=lambda key: ("s0",))
    controller._focused_chip = "shell"
    _feed(controller, sequence)
    assert controller._panel_open()
    assert controller._buffer.text == ""
    # Inside the panel Enter is the row's primary action (the detail page),
    # then the way back out of it — never a submit of the hidden buffer.
    _feed(controller, sequence)
    assert controller.panel_state().detail_task_id == "s0"
    _feed(controller, sequence)
    assert controller.panel_state().detail_task_id is None
    assert controller._panel_open()
    assert controller._chip_focused()
    assert controller._buffer.text == ""
    assert controller.pending() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", (*SHIFT_INPUTS, "\r"))
@pytest.mark.parametrize("kind", ["selection", "input"])
async def test_modal_owns_enter_without_changing_hidden_draft(sequence, kind):
    controller = _controller()
    controller._buffer.text = "hidden draft"
    if kind == "selection":
        panel = build_select_panel("pick", [("a", "A"), ("b", "B")])
        expected = "a"
    else:
        panel = input_panel("answer", allow_rollback_shortcut=False)
        panel.focus.buffer.text = "answer"
        expected = "answer"
    modal = asyncio.create_task(controller.show_modal(panel))
    await asyncio.sleep(0)
    try:
        _feed(controller, sequence)
        assert await asyncio.wait_for(modal, 2) == expected
        assert controller._buffer.text == "hidden draft"
        assert controller.pending() == []
        assert controller._app.layout.current_buffer is controller._buffer
    finally:
        controller.modal.cancel()


@pytest.mark.asyncio
async def test_stopping_and_restarting_app_restores_parser():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        controller = ReplInputController(
            status_row=lambda: [], exec_region=lambda: [], cycle_approval_mode=lambda: None
        )
        parser = pipe.vt100_parser
        original = parser._get_match
        rendered = asyncio.Event()
        controller._app.after_render += lambda app: rendered.set()
        for _ in range(2):
            rendered.clear()
            controller.start()
            try:
                await asyncio.wait_for(rendered.wait(), 2)
                assert parser._get_match != original
                controller._loop_task.cancel()
            finally:
                await controller.stop()
            assert parser._get_match == original
            assert "_get_match" not in vars(parser)


@pytest.mark.asyncio
async def test_extended_control_and_alt_keys_dispatch_like_legacy():
    controller = _controller()
    controller._buffer.text = "one two"
    controller._buffer.cursor_position = 7
    _feed(controller, "\x1b[98;3u")  # Alt+B: move back a word, no protocol text.
    assert controller._buffer.cursor_position == 4
    _feed(controller, "\x1b[106;5u")
    assert controller._buffer.text == "one \ntwo"
    _feed(controller, "\x1b[108;5u")  # Ctrl+L keeps its draft-reset semantics.
    assert controller._buffer.text == ""
    _feed(controller, "\x1b[99;5u")
    assert controller._exit_confirm_active
    # Esc still uses the existing key-processor ambiguity timer.
    _feed(controller, "\x1b[27u")
    await asyncio.sleep(controller._app.timeoutlen + 0.03)
    assert not controller._exit_confirm_active
    _feed(controller, "\x1b[99;5u\x1b[99;5u")
    assert controller._interrupt_pending
    assert isinstance(controller._interrupt, KeyboardInterrupt)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sequence,expected_index",
    [("\x1b[44;4u", 0), ("\x1b[46;4u", 2), ("\x1b[44:60;4u", 0), ("\x1b[46:62;4u", 2)],
)
async def test_shifted_alt_punctuation_navigates_history_without_editing(sequence, expected_index):
    controller = _controller()
    lines = ["oldest", "middle", "draft"]
    controller._buffer._working_lines = deque(lines)
    controller._buffer.working_index = 1
    _feed(controller, sequence)
    assert controller._buffer.working_index == expected_index
    assert controller._buffer.text == lines[expected_index]
    assert list(controller._buffer._working_lines) == lines
    assert controller.pending() == []
