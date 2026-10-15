import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import walk
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size

from austere.app.attachments import AttachmentSpec, PromptSubmission
from austere.app.session import SessionStatus
from austere.app.views import (
    ModelRow,
    ModelsView,
    ReasoningOptionsView,
    RollbackPreviewView,
    ShellTaskRow,
    TaskPanelRow,
)
from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.flow.policy import ApprovalMode
from austere.core.tools.implementations.filesystem.provider import build_filesystem_provider
from austere.tui.controls.input_app import ReplInputController
from austere.tui.controls.modal import docked_modal_height, input_panel
from austere.tui.controls.select import ChoiceLabel, build_select_panel
from austere.tui.controls.transcript import ScrollableChoiceControl, ScrollableTextControl
from austere.tui.controls.wizard import build_question_wizard_panel
from austere.tui.theme import GLYPHS
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin, outside_approval_cases
from tests.helpers.tui_snapshot.harness import SizedDummyOutput, render_app_grid


def _controller(status_row=None, cycle_approval_mode=None, transcript=None):
    return ReplInputController(
        status_row=status_row or (lambda: [("", "status")]),
        exec_region=lambda: [],
        cycle_approval_mode=cycle_approval_mode or (lambda: None),
        transcript=transcript,
    )


async def _start(controller):
    rendered = asyncio.Event()
    controller._app.after_render += lambda _app: rendered.set()
    controller.start()
    await asyncio.wait_for(rendered.wait(), 2)


async def _send(controller, pipe, text, *, key_count=1):
    handled = asyncio.Event()
    remaining = key_count

    def after_key(_processor):
        nonlocal remaining
        remaining -= 1
        if remaining == 0:
            handled.set()

    controller._app.key_processor.after_key_press += after_key
    try:
        pipe.send_text(text)
        await asyncio.wait_for(handled.wait(), 2)
        controller._app._redraw()
    finally:
        controller._app.key_processor.after_key_press -= after_key


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["confirm", "escape", "cancel_task"])
async def test_modal_selection_uses_main_app_and_restores_draft(finish):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        controller = _controller()
        attachment = AttachmentSpec(path="draft.png", mime_type="image/png")
        controller._buffer.text = "draft [image #1]"
        controller._draft_attachments["[image #1]"] = attachment
        controller._submit(PromptSubmission("queued", attachments=(attachment,)))
        await _start(controller)
        loop_task = controller._loop_task
        try:
            panel = build_select_panel("pick", [("a", "A"), ("b", "B")])
            task = asyncio.create_task(controller.show_modal(panel))
            await asyncio.sleep(0)
            controller.transcript.append(("background notice",), {})
            if finish == "cancel_task":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                pipe.send_text("2" if finish == "confirm" else "\x1b")
                assert await asyncio.wait_for(task, 2) == ("b" if finish == "confirm" else None)
            assert controller._loop_task is loop_task and controller._app.is_running
            assert controller._buffer.text == "draft [image #1]"
            assert controller._draft_attachments == {"[image #1]": attachment}
            assert controller._pending == [PromptSubmission("queued", attachments=(attachment,))]
            assert controller._app.layout.current_buffer is controller._buffer
            assert len(controller.transcript.blocks) == 1
        finally:
            await controller.stop()


@pytest.mark.asyncio
async def test_wizard_and_labeled_input_share_main_app():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        controller = _controller()
        await _start(controller)
        try:
            panel = build_question_wizard_panel(
                [{"title": "question", "why": "", "multiple": False, "options": [("a", "A")]}]
            )
            task = asyncio.create_task(controller.show_modal(panel))
            await asyncio.sleep(0)
            pipe.send_text("1\r")
            assert await asyncio.wait_for(task, 2) == [(["a"], "")]
            panel = input_panel("feedback", allow_rollback_shortcut=False)
            task = asyncio.create_task(controller.show_modal(panel))
            await asyncio.sleep(0)
            pipe.send_text("answer\r")
            assert await asyncio.wait_for(task, 2) == "answer"
            assert controller._app.is_running
            assert not controller._pending
        finally:
            await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("navigation", ["keyboard", "mouse"])
async def test_wizard_long_question_can_be_read_without_moving_selection(navigation):
    title = "TITLE_BEGIN".ljust(76 * 6 - len("TITLE_END"), "t") + "TITLE_END"
    why = "WHY_BEGIN".ljust(76 * 4 - len("WHY_END"), "w") + "WHY_END"
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(80, 24)):
        controller = _controller()
        controller.transcript.append(("CHAT_CONTEXT",), {})
        await _start(controller)
        panel = build_question_wizard_panel(
            [{"title": title, "why": why, "multiple": False, "options": [("a", "Option A"), ("b", "Option B")]}]
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            lines = render_app_grid(controller._app, columns=80, rows=24)
            assert "TITLE_BEGIN" in "\n".join(lines)
            title_y = next(i for i, line in enumerate(lines) if "TITLE_BEGIN" in line) + 1
            down = "\x1b[6~" if navigation == "keyboard" else f"\x1b[<65;3;{title_y}M"
            up = "\x1b[5~" if navigation == "keyboard" else f"\x1b[<64;3;{title_y}M"
            await _send(controller, pipe, "\x1b[B")
            seen = "\n".join(lines)
            for _ in range(15):
                await _send(controller, pipe, down)
                grid = "\n".join(render_app_grid(controller._app, columns=80, rows=24))
                seen += grid
                assert "Option A" in grid and "Option B" in grid
                assert "CHAT_CONTEXT" in grid
                assert controller._app.layout.current_control is panel.focus
            for marker in ("TITLE_BEGIN", "TITLE_END", "WHY_BEGIN", "WHY_END"):
                assert marker in seen
            await _send(controller, pipe, up * 15)
            assert "TITLE_BEGIN" in "\n".join(render_app_grid(controller._app, columns=80, rows=24))
            pipe.send_text("\r\r")
            assert await asyncio.wait_for(task, 2) == [(["b"], "")]
        finally:
            await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("navigation", ["keyboard", "mouse"])
@pytest.mark.parametrize(("rows", "option_height"), [(12, 3), (6, 3), (4, 2), (3, 1)])
@pytest.mark.parametrize("padding", ["." * 16, "中" * 8], ids=["ascii", "cjk"])
async def test_wizard_long_option_all_lines_are_readable_without_changing_answer(
    navigation, rows, option_height, padding
):
    markers = [f"OPT_LINE_{i}" for i in range(1, 8)]
    label = "".join(marker + padding for marker in markers)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(36, rows)):
        controller = _controller()
        controller.transcript.append(("CHAT_CONTEXT",), {})
        await _start(controller)
        panel = build_question_wizard_panel(
            [{"title": "Question", "why": "", "multiple": False, "options": [("a", label), ("b", "SECOND_OPTION")]}]
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            controller._app._redraw()
            window = controller._app.layout.current_window
            assert window.render_info.window_height == option_height
            position = controller._app.renderer._last_screen.visible_windows_to_write_positions[window]
            down = "\x1b[6;5~" if navigation == "keyboard" else f"\x1b[<65;12;{position.ypos + 1}M"
            up = "\x1b[5;5~" if navigation == "keyboard" else f"\x1b[<64;12;{position.ypos + 1}M"
            lines = render_app_grid(controller._app, columns=36, rows=rows)
            header = lines[: position.ypos]
            seen = "\n".join(lines)
            for _ in range(12):
                await _send(controller, pipe, down)
                lines = render_app_grid(controller._app, columns=36, rows=rows)
                seen += "\n".join(lines)
                assert lines[: position.ypos] == header
                assert controller._app.layout.current_control is panel.focus
            for marker in markers:
                assert marker in seen
            reading_offset = window.vertical_scroll
            await _send(controller, pipe, "\x1b[6~")
            assert window.vertical_scroll == reading_offset
            await _send(controller, pipe, up * 12)
            assert markers[0] in "\n".join(render_app_grid(controller._app, columns=36, rows=rows))
            await _send(controller, pipe, down * 12)
            await _send(controller, pipe, "\x1b[B")
            assert "SECOND_OPTION" in "\n".join(render_app_grid(controller._app, columns=36, rows=rows))
            await _send(controller, pipe, "\x1b[A")
            assert markers[0] in "\n".join(render_app_grid(controller._app, columns=36, rows=rows))
            pipe.send_text("\r\r")
            assert await asyncio.wait_for(task, 2) == [(["a"], "")]
        finally:
            await controller.stop()


def test_choice_reading_does_not_mutate_cached_selection_cursor():
    control = ScrollableChoiceControl([("", "first\n"), ("[SetCursorPosition]", ""), ("", "selected\nlast")])
    original = control.create_content(36, 3)
    assert original.cursor_position.y == 1
    control._read_line = 100
    reading = control.create_content(36, 1)
    assert reading.cursor_position.y == 2
    assert original.cursor_position.y == 1
    control.follow_cursor()
    assert control.create_content(36, 3) is original
    assert original.cursor_position.y == 1


@pytest.mark.asyncio
async def test_wizard_option_reading_resets_for_selection_editing_and_question_changes():
    output = SizedDummyOutput(36, 12)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = _controller()
        controller._buffer.text = "main draft"
        await _start(controller)
        label = "OPTION_START " + "long option " * 40 + "OPTION_END"
        panel = build_question_wizard_panel(
            [
                {"title": "First", "why": "", "multiple": True, "options": [("a", label), ("b", "SECOND_OPTION")]},
                {"title": "Next", "why": "", "multiple": False, "options": [("x", "NEXT_OPTION"), ("y", "Another")]},
            ]
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            controller._app._redraw()
            await _send(controller, pipe, "\x1b[6;5~" * 30)
            await _send(controller, pipe, " ")
            assert "OPTION_START" in "\n".join(render_app_grid(controller._app, columns=36, rows=12))
            await _send(controller, pipe, "\x1b[6;5~" * 30)
            for columns, rows in [(80, 24), (30, 8), (36, 12)]:
                output._size = Size(rows=rows, columns=columns)
                grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
                assert "Window too small" not in grid
                await _send(controller, pipe, "\x1b[5;5~" * 30)
                assert "OPTION_START" in "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
            answer = "custom text " * 20 + "END_MARKER"
            await _send(controller, pipe, "\x1b[6;5~" * 30 + "3" + answer)
            await _send(controller, pipe, "\x1b[6;5~\x1b[5;5~")
            grid = "\n".join(render_app_grid(controller._app, columns=36, rows=12))
            assert "END_MARKER" in grid
            assert panel.focus._read_line is None
            await _send(controller, pipe, "\r\x1b[6;5~\x1b[C")
            assert "NEXT_OPTION" in "\n".join(render_app_grid(controller._app, columns=36, rows=12))
            pipe.send_text("1\r")
            assert await asyncio.wait_for(task, 2) == [(["a"], answer), (["x"], "")]
            assert controller._buffer.text == "main draft"
            assert not controller._pending
        finally:
            await controller.stop()


@pytest.mark.asyncio
async def test_wizard_question_scroll_resets_on_switch_and_keeps_answers():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(80, 24)):
        controller = _controller()
        await _start(controller)
        panel = build_question_wizard_panel(
            [
                {
                    "title": "FIRST_BEGIN " + "word " * 100 + "FIRST_END",
                    "why": "",
                    "multiple": True,
                    "options": [("a", "Option A"), ("b", "Option B")],
                },
                {
                    "title": "SECOND_QUESTION",
                    "why": "",
                    "multiple": False,
                    "options": [("x", "Option X"), ("y", "Option Y")],
                },
            ]
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            controller._app._redraw()
            await _send(controller, pipe, " " + "\x1b[6~" * 15)
            assert "FIRST_END" in "\n".join(render_app_grid(controller._app, columns=80, rows=24))
            await _send(controller, pipe, "\x1b[C")
            assert "SECOND_QUESTION" in "\n".join(render_app_grid(controller._app, columns=80, rows=24))
            await _send(controller, pipe, "2")
            assert "FIRST_END" not in "\n".join(render_app_grid(controller._app, columns=80, rows=24))
            await _send(controller, pipe, "\x1b[D\x1b[D")
            assert "FIRST_BEGIN" in "\n".join(render_app_grid(controller._app, columns=80, rows=24))
            pipe.send_text("\x1b[C\r\r")
            assert await asyncio.wait_for(task, 2) == [(["a"], ""), (["y"], "")]
        finally:
            await controller.stop()


@pytest.mark.asyncio
async def test_cancelled_dialog_restores_focus_and_does_not_leave_pending_future():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        controller = _controller()
        await _start(controller)
        try:
            task = asyncio.create_task(controller.show_modal(build_select_panel("pick", [("a", "A")])))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not controller.modal.active
            assert controller.modal.future is None
            assert controller._app.layout.current_buffer is controller._buffer
            assert controller._app.is_running
        finally:
            await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("presentation", ["docked", "fullscreen", "auto"])
@pytest.mark.parametrize(("columns", "rows"), [(80, 24), (60, 12), (36, 8)])
async def test_long_preview_scrolls_without_hiding_approval_choices(presentation, columns, rows):
    output = SizedDummyOutput(columns, rows)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = _controller()
        await _start(controller)
        panel = build_select_panel(
            "",
            [("approve", "Approve"), ("deny", "Deny")],
            header="\n".join(f"preview {index}" for index in range(100)),
            presentation=presentation,
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
            assert "Approve" in grid and "Deny" in grid
            assert "preview 0" in grid
            await _send(controller, pipe, "\x1b[6~" * 100)
            grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
            assert "preview 99" in grid
            assert "Approve" in grid and "Deny" in grid
            output._size = Size(rows=40, columns=100)
            grid = "\n".join(render_app_grid(controller._app, columns=100, rows=40))
            assert "preview 99" in grid
            await _send(controller, pipe, "\x1b[5~" * 100)
            grid = "\n".join(render_app_grid(controller._app, columns=100, rows=40))
            assert "preview 0" in grid
            pipe.send_text("\x1b")
            assert await asyncio.wait_for(task, 2) is None
            assert controller._app.is_running
        finally:
            await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(("columns", "rows"), [(80, 24), (60, 12), (36, 8), (24, 4), (24, 2)])
@pytest.mark.parametrize("framed", [False, True])
@pytest.mark.parametrize("presentation", ["docked", "auto"])
async def test_action_menu_gap_yields_to_selected_action_in_small_windows(columns, rows, framed, presentation):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(columns, rows)):
        controller = _controller()
        await _start(controller)
        panel = build_select_panel(
            "",
            [
                ("approve", ChoiceLabel("approve", "execute the tool")),
                ("cancel", ChoiceLabel("cancel", "return to user")),
            ],
            header="SHORT_PREVIEW",
            presentation=presentation,
            framed=framed,
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            lines = render_app_grid(controller._app, columns=columns, rows=rows)
            grid = "\n".join(lines)
            assert "1. approve" in grid
            assert "Window too small" not in grid
            if rows >= 12:
                preview_row = next(i for i, line in enumerate(lines) if "SHORT_PREVIEW" in line)
                action_row = next(i for i, line in enumerate(lines) if "1. approve" in line)
                assert action_row == preview_row + 2
                # The gap is blank between the frame's side borders.
                assert not lines[preview_row + 1].strip(f" {GLYPHS['frame_side']}")
            await _send(controller, pipe, "\x1b[B")
            assert "2. cancel" in "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
            pipe.send_text("\r")
            assert await asyncio.wait_for(task, 2) == "cancel"
        finally:
            await controller.stop()


@pytest.mark.asyncio
async def test_short_modal_keeps_chat_and_shrinks_to_content():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(80, 24)):
        controller = _controller()
        controller.transcript.append(("CHAT_CONTEXT",), {})
        controller._buffer.text = "HIDDEN_DRAFT"
        await _start(controller)
        panel = build_select_panel("", [("approve", "Approve"), ("deny", "Deny")], header="SHORT_PREVIEW")
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            lines = render_app_grid(controller._app, columns=80, rows=24)
            grid = "\n".join(lines)
            assert "CHAT_CONTEXT" in grid
            assert "HIDDEN_DRAFT" not in grid
            assert controller.chat_selection.window.bounds.height >= 12
            preview_row = next(i for i, row in enumerate(lines) if "SHORT_PREVIEW" in row)
            approve_row = next(i for i, row in enumerate(lines) if "Approve" in row)
            assert approve_row == preview_row + 1
            assert "status" not in grid
            assert len(lines) == 24
            assert lines[-1].endswith("esc cancel")
            pipe.send_text("2")
            assert await asyncio.wait_for(task, 2) == "deny"
            assert controller._buffer.text == "HIDDEN_DRAFT"
        finally:
            await controller.stop()


@pytest.mark.parametrize(("rows", "height"), [(0, 1), (1, 1), (2, 1), (8, 6), (12, 6), (24, 12), (40, 20)])
def test_docked_modal_height_uses_space_without_status_row(rows, height):
    assert docked_modal_height(rows) == height


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("presentation", "preview_lines", "fullscreen"),
    [("docked", 100, False), ("fullscreen", 1, True)],
)
async def test_explicit_modal_presentation_is_stable_on_resize(presentation, preview_lines, fullscreen):
    output = SizedDummyOutput(80, 24)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = _controller()
        controller.transcript.append(("CHAT_CONTEXT",), {})
        await _start(controller)
        panel = build_select_panel(
            "",
            [("approve", "Approve"), ("deny", "Deny")],
            header="\n".join(f"preview {index}" for index in range(preview_lines)),
            show_hint=False,
            presentation=presentation,
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            for columns, rows in [(80, 24), (60, 12), (100, 40)]:
                output._size = Size(rows=rows, columns=columns)
                grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
                assert controller.modal.fullscreen is fullscreen
                assert ("CHAT_CONTEXT" in grid) is not fullscreen
                assert "Approve" in grid and "Deny" in grid
                assert "Window too small" not in grid
            pipe.send_text("\x1b")
            assert await asyncio.wait_for(task, 2) is None
            assert not controller.modal.fullscreen
        finally:
            await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("preview_lines", [8, 9, 10, 20, 21, 22, 100])
async def test_auto_modal_height_tracks_content_and_available_rows(preview_lines):
    output = SizedDummyOutput(80, 24)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = _controller()
        controller.transcript.append(("CHAT_CONTEXT",), {})
        await _start(controller)
        panel = build_select_panel(
            "",
            [("approve", "Approve"), ("deny", "Deny")],
            header="\n".join(f"preview {index}" for index in range(preview_lines)),
            show_hint=False,
            presentation="auto",
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            for rows in (24, 12, 40, 24):
                output._size = Size(rows=rows, columns=80)
                lines = render_app_grid(controller._app, columns=80, rows=rows)
                grid = "\n".join(lines)
                # Two choices and their trailing line accompany the preview; a
                # docked modal keeps one spacer row below the chat (D54).
                modal_height = preview_lines + 3
                spacer = 0 if modal_height >= rows or rows < 10 else 1
                chat_height = max(0, rows - modal_height - spacer)
                assert next(i for i, line in enumerate(lines) if "preview 0" in line) == chat_height + spacer
                assert ("CHAT_CONTEXT" in grid) is (chat_height > 0)
                assert "Approve" in grid and "Deny" in grid
                assert "Window too small" not in grid
            pipe.send_text("\x1b")
            assert await asyncio.wait_for(task, 2) is None
        finally:
            await controller.stop()


@pytest.mark.asyncio
async def test_docked_menu_pages_without_resetting_detached_chat():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(60, 12)):
        controller = _controller()
        for index in range(100):
            controller.transcript.append((f"history {index}",), {})
        controller.viewport.home()
        await _start(controller)
        anchor = controller.viewport.anchor
        panel = build_select_panel("models", [(str(i), f"model {i}") for i in range(20)], page_size=7)
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            controller.transcript.append(("BACKGROUND_NOTICE",), {})
            await _send(controller, pipe, "\x1b[C\x1b[B")
            grid = "\n".join(render_app_grid(controller._app, columns=60, rows=12))
            assert "history 0" in grid and "model 8" in grid
            assert controller.viewport.anchor == anchor
            assert not controller.viewport.following
            assert controller._app.layout.current_control is panel.focus
            pipe.send_text("\r")
            assert await asyncio.wait_for(task, 2) == "8"
            render_app_grid(controller._app, columns=60, rows=12)
            assert controller.viewport.anchor == anchor
            assert not controller.viewport.following
        finally:
            await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "presentation", "spaced"),
    [(24, "docked", True), (9, "docked", False), (24, "fullscreen", False)],
    ids=["docked", "short-terminal", "fullscreen"],
)
async def test_a_docked_modal_keeps_one_blank_row_below_the_chat(rows, presentation, spaced):
    # D54: the last chat block (often the same call's pending placeholder) never
    # butts against a docked frame. A chat full to the bottom tells the spacer
    # row apart from the chat's own blank filler.
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(60, rows)):
        controller = _controller()
        for index in range(100):
            controller.transcript.append((f"history {index}",), {})
        await _start(controller)
        panel = build_select_panel(
            "", [("approve", "Approve"), ("deny", "Deny")], header="PREVIEW_TOP", presentation=presentation
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            lines = render_app_grid(controller._app, columns=60, rows=rows)
            top = next(index for index, line in enumerate(lines) if "PREVIEW_TOP" in line)
            if presentation == "fullscreen":
                assert not any("history" in line for line in lines)
            elif spaced:
                assert lines[top - 1].strip() == ""
                assert "history 99" in lines[top - 2]
            else:
                assert "history 99" in lines[top - 1]
            pipe.send_text("\x1b")
            assert await asyncio.wait_for(task, 2) is None
        finally:
            await controller.stop()


@asynccontextmanager
async def _approval_frontend(recording_console, monkeypatch):
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    recording_console.width = 80
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(80, 40)):
        frontend = _frontend()
        frontend.apply_status(
            SessionStatus(
                mode="react-v2",
                model="status-model",
                reasoning="high",
                mcp_enabled=False,
                context_tokens=500,
                context_limit_tokens=1000,
                context_overflow_tokens=0,
                tasks=(TaskPanelRow("1", "in_progress", "LIVE_TODO"),),
                plan_active=True,
            )
        )
        frontend.shell_rows_provider = lambda: (ShellTaskRow("s1", "npm run dev", 1.0),)
        controller = _controller(
            status_row=frontend._bottom_toolbar,
            cycle_approval_mode=frontend.cycle_approval_mode,
            transcript=frontend.presentation.store,
        )
        frontend._controller = controller
        recording_console.transcript = controller.transcript
        controller.transcript.append(("CHAT_CONTEXT",), {})
        frontend._begin_turn()
        frontend.reset_run_events()
        await _start(controller)
        try:
            yield frontend, controller, pipe
        finally:
            frontend._end_turn()
            await controller.stop()
            recording_console.transcript = None


def _frame_tops(lines: list[str]) -> list[int]:
    """Rows that are a docked frame's top border: the boundary that replaced
    the full-width top rule (D47). A box frame opens with its corner, the
    title-only frame with a short rule and its title."""
    corner = GLYPHS["frame_top_left"]
    rule = GLYPHS["section_rule"] * 2 + " "
    return [index for index, line in enumerate(lines) if line.startswith(corner) or line.startswith(rule)]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["read", "write-create", "update-long"])
@pytest.mark.parametrize("approved", [True, False])
async def test_outside_approval_scroll_resize_and_decision(recording_console, monkeypatch, case, approved):
    invocation = outside_approval_cases()[case]
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        task = asyncio.create_task(frontend.request_tool_approval(invocation))
        await asyncio.sleep(0)
        try:
            grid = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
            assert "outside workspace" in grid
            grid_lines = grid.splitlines()
            (top,) = _frame_tops(grid_lines)
            # The head rides the frame's top border (D53), not the first body row.
            assert "outside workspace" in grid_lines[top]
            assert "outside workspace" not in grid_lines[top + 1]
            assert "offset:" not in grid and "limit:" not in grid
            fullscreen = case == "update-long"
            assert controller.modal.fullscreen is fullscreen
            for columns, rows in ((36, 8), (60, 12), (80, 24)):
                controller._app.output._size = Size(rows=rows, columns=columns)
                recording_console.width = columns
                grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
                assert "1. approve" in grid and "2. cancel" in grid
                # write-create's twelve rows (the blank under the title, D54,
                # included) fill a 12-row terminal: auto goes full screen.
                expected_fullscreen = case == "update-long" or (case == "write-create" and rows in (8, 12))
                assert controller.modal.fullscreen is expected_fullscreen
                assert ("CHAT_CONTEXT" in grid) is not expected_fullscreen
                assert len(_frame_tops(grid.splitlines())) == 1
                if case == "update-long":
                    preview = next(
                        window.content
                        for window in walk(controller.modal.panel.container)
                        if isinstance(window, Window) and isinstance(window.content, ScrollableTextControl)
                    )
                    (rule_row,) = _frame_tops(grid.splitlines())
                    await _send(controller, pipe, "\x1b[6~" * preview.line_count, key_count=preview.line_count)
                    grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
                    assert "port_79" in grid
                    assert _frame_tops(grid.splitlines()) == [rule_row]
                    await _send(controller, pipe, "\x1b[5~" * preview.line_count, key_count=preview.line_count)
            pipe.send_text("\r" if approved else "2")
            result = await asyncio.wait_for(task, 2)
            assert result.approved is approved
            assert not controller.modal.active
            restored = "\n".join(render_app_grid(controller._app, columns=80, rows=24))
            assert "outside workspace" not in restored
        finally:
            if not task.done():
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


@pytest.mark.asyncio
async def test_bash_approval_rule_yields_to_actions_and_returns_after_resize(recording_console, monkeypatch):
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        task = asyncio.create_task(frontend.request_tool_approval(_invocation("bash", {"command": "echo hi"})))
        await asyncio.sleep(0)
        try:

            def resize(columns, rows):
                controller._app.output._size = Size(rows=rows, columns=columns)
                recording_console.width = columns
                return render_app_grid(controller._app, columns=columns, rows=rows)

            assert not controller.modal.fullscreen
            assert len(_frame_tops(resize(80, 24))) == 1
            # A short terminal keeps the title rule while it can; too short for
            # even that, the frame steps aside and the actions keep the rows.
            assert len(_frame_tops(resize(24, 6))) == 1
            for rows in (2, 1):
                lines = resize(24, rows)
                assert "1. accept" in "\n".join(lines)
                assert "Window too small" not in "\n".join(lines)
                assert _frame_tops(lines) == []
            await _send(controller, pipe, "\x1b[B")
            assert "2. cancel" in "\n".join(resize(24, 1))
            lines = resize(80, 24)
            assert len(_frame_tops(lines)) == 1
            assert f"{GLYPHS['menu_cursor']} 2. cancel" in "\n".join(lines)
            pipe.send_text("\r")
            assert not (await asyncio.wait_for(task, 2)).approved
            assert not controller.modal.active
        finally:
            if not task.done():
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["bash", "update_file"])
@pytest.mark.parametrize("scroll_input", ["keyboard", "mouse"])
async def test_approval_top_rule_stays_fixed_while_scrolling(recording_console, monkeypatch, tool, scroll_input):
    invocation = (
        _invocation("bash", {"command": "\n".join(f"echo preview_{index}" for index in range(80))})
        if tool == "bash"
        else outside_approval_cases()["update-long"]
    )
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        task = asyncio.create_task(frontend.request_tool_approval(invocation))
        await asyncio.sleep(0)
        try:
            assert controller.modal.fullscreen
            preview_window = next(
                window
                for window in walk(controller.modal.panel.container)
                if isinstance(window, Window) and isinstance(window.content, ScrollableTextControl)
            )
            preview = preview_window.content

            async def scroll(down, *, to_end=False):
                if scroll_input == "keyboard":
                    sequence = "\x1b[6~" if down else "\x1b[5~"
                else:
                    controller._app._redraw()
                    screen = controller._app.renderer._last_screen
                    position = screen.visible_windows_to_write_positions[preview_window]
                    # Over the preview itself: inside a frame column 1 is the border.
                    sequence = f"\x1b[<{65 if down else 64};{position.xpos + 1};{position.ypos + 1}M"
                count = preview.line_count if to_end else 1
                await _send(controller, pipe, sequence * count, key_count=count)

            def assert_rule(columns, rows, expected_row=None):
                grid = render_app_grid(controller._app, columns=columns, rows=rows)
                (row,) = _frame_tops(grid)
                if expected_row is not None:
                    assert row == expected_row
                assert "1. " in "\n".join(grid) and "2. cancel" in "\n".join(grid)
                return row

            rule_row = assert_rule(80, 40)
            await scroll(True)
            assert preview.offset > 0
            assert_rule(80, 40, rule_row)
            await scroll(True, to_end=True)
            assert preview.offset == preview.line_count - preview.height
            assert_rule(80, 40, rule_row)
            for columns, rows in ((36, 8), (60, 12), (80, 24)):
                controller._app.output._size = Size(rows=rows, columns=columns)
                recording_console.width = columns
                rule_row = assert_rule(columns, rows)
                await scroll(False, to_end=True)
                assert preview.offset == 0
                assert_rule(columns, rows, rule_row)
                await scroll(True, to_end=True)
                assert_rule(columns, rows, rule_row)
            pipe.send_text("2")
            assert not (await asyncio.wait_for(task, 2)).approved
            assert not controller.modal.active
            assert GLYPHS["section_rule"] * 80 not in recording_console.export_text()
        finally:
            if not task.done():
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["confirm", "escape", "cancel_task", "error"])
@pytest.mark.parametrize("presentation", ["docked", "fullscreen"])
async def test_modal_restores_latest_retained_tail(recording_console, monkeypatch, finish, presentation):
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        store = controller.transcript
        tail_ids = [block.id for block in store.blocks[store.body_count :]]
        before = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        assert "esc stop" in before and "LIVE_TODO" in before
        task = asyncio.create_task(
            frontend._select_prompt("Review", [("approve", "Approve")], presentation=presentation)
        )
        await asyncio.sleep(0)
        frontend.presentation.update_tasks((TaskPanelRow("1", "completed", "LATEST_TODO"),))
        frontend._refresh_transcript()
        grid = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        assert "esc stop" not in grid and "LATEST_TODO" not in grid
        assert ("CHAT_CONTEXT" in grid) is (presentation == "docked")
        if finish == "cancel_task":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif finish == "error":
            controller.modal.future.set_exception(RuntimeError("dialog failed"))
            with pytest.raises(RuntimeError, match="dialog failed"):
                await task
        else:
            pipe.send_text("\r" if finish == "confirm" else "\x1b")
            await asyncio.wait_for(task, 2)
        restored = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        assert "esc stop" in restored and "LATEST_TODO" in restored and "LIVE_TODO" not in restored
        assert [block.id for block in store.blocks[store.body_count :]] == tail_ids


@pytest.mark.asyncio
async def test_modal_does_not_restore_finished_or_removed_tail(recording_console, monkeypatch):
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        task = asyncio.create_task(frontend._select_prompt("Review", [("approve", "Approve")]))
        await asyncio.sleep(0)
        frontend.presentation.update_tasks(())
        frontend._end_turn()
        store = controller.transcript
        assert store.body_count == len(store.blocks)
        pipe.send_text("\x1b")
        await asyncio.wait_for(task, 2)
        grid = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        assert "LIVE_TODO" not in grid and "esc stop" not in grid
        assert "CHAT_CONTEXT" in grid


def _assert_modal_status(controller, *, columns=80, rows=40):
    assert controller.modal.active
    assert not any(
        isinstance(container, Window) and container.style == "class:bottom-toolbar"
        for container in walk(controller._app.layout.container, skip_hidden=True)
    )
    grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
    for value in (
        "status-model",
        "updated-model",
        "manual",
        "copied",
        "press ctrl+c",
        "50%",
        "80%",
        "esc stop",
        "LIVE_TODO",
    ):
        assert value not in grid


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["confirm", "escape", "cancel_task", "error"])
@pytest.mark.parametrize(
    ("presentation", "columns", "rows"), [("docked", 80, 40), ("fullscreen", 40, 12), ("auto", 60, 12)]
)
async def test_modal_status_restores_latest_state(recording_console, monkeypatch, finish, presentation, columns, rows):
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        controller._app.output = SizedDummyOutput(columns, rows)
        controller._buffer.text = "kept draft"
        original = "".join(text for _style, text in controller._status_fragments())
        for value in ("status-model", "high", "plan", "1 shell", "50%"):
            assert value in original
        task = asyncio.create_task(
            frontend._select_prompt("Review", [("approve", "Approve")], presentation=presentation)
        )
        await asyncio.sleep(0)
        _assert_modal_status(controller, columns=columns, rows=rows)
        frontend.apply_status(
            SessionStatus(
                mode="react-v2",
                model="updated-model",
                reasoning="low",
                mcp_enabled=False,
                context_tokens=800,
                context_limit_tokens=1000,
                context_overflow_tokens=0,
                tasks=(),
            )
        )
        frontend.shell_rows_provider = lambda: ()
        controller.transcript.append(("background task finished",), {})
        _assert_modal_status(controller, columns=columns, rows=rows)
        if finish == "cancel_task":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif finish == "error":
            controller.modal.future.set_exception(RuntimeError("dialog failed"))
            with pytest.raises(RuntimeError, match="dialog failed"):
                await task
        else:
            pipe.send_text("\r" if finish == "confirm" else "\x1b")
            assert await asyncio.wait_for(task, 2) == ("approve" if finish == "confirm" else None)
        assert not controller.modal.active
        assert controller.modal.future is None
        assert controller._buffer.text == "kept draft"
        restored = "".join(text for _style, text in controller._status_fragments())
        assert "updated-model · low" in restored and "80%" in restored
        for value in ("status-model", "high", "plan", "shell"):
            assert value not in restored
        assert "background task finished" in "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,cancel_at",
    [
        ("/effort", ""),
        ("/effort high", ""),
        ("/effort", "reasoning"),
        ("/model", ""),
        ("/model", "model"),
        ("/model", "reasoning"),
        ("/model", "confirm"),
    ],
)
async def test_model_commands_leave_only_updated_status(recording_console, monkeypatch, tmp_path, command, cancel_at):
    from austere.app.repl import _handle_command
    from tests.helpers.model_switch import _session

    session, _ = _session(tmp_path, monkeypatch)
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        frontend._turn_executed = False
        frontend._end_turn()
        frontend.bind_session(session)
        before = tuple(controller.transcript.blocks)
        for _ in range(2):
            read = asyncio.create_task(frontend.read_submission())
            pipe.send_text(command + "\r")
            submission = await asyncio.wait_for(read, 2)
            task = asyncio.create_task(_handle_command(submission.text, session, frontend))
            stages = [("model", "select model", "2")] if command == "/model" else []
            if command in {"/model", "/effort"}:
                stages.append(("reasoning", "select reasoning", "4" if command == "/model" else "2"))
            if command == "/model":
                stages.append(("confirm", "confirm model", "1"))
            for stage, title, answer in stages:
                await asyncio.sleep(0)
                grid = "\n".join(render_app_grid(controller._app, columns=80, rows=30))
                assert title in grid
                lines = grid.splitlines()
                # The menu title sits on the frame's top border (D47).
                (top,) = _frame_tops(lines)
                assert title in lines[top]
                assert tuple(controller.transcript.blocks) == before
                await _send(controller, pipe, "\x1b" if stage == cancel_at else answer)
                if stage == cancel_at:
                    break
            await asyncio.wait_for(task, 2)
            frontend._end_turn()
            assert tuple(controller.transcript.blocks) == before
            expected_model = "small" if command == "/model" and not cancel_at else "large"
            expected_reasoning = "medium" if cancel_at else "high"
            status = "".join(text for _style, text in controller._status_fragments())
            assert expected_model in status and expected_reasoning in status
            assert (session.model, session.reasoning) == (expected_model, expected_reasoning)
            assert not controller.modal.active
        assert command in controller._buffer.history.get_strings()
        # Buffer.reset reloads history asynchronously on the next input repaint.
        render_app_grid(controller._app, columns=80, rows=30)
        assert controller._buffer._load_history_task is not None
        await controller._buffer._load_history_task
        await _send(controller, pipe, "\x1b[A")
        assert controller._buffer.text == command
    await session.runtime.models.llm.close()


@pytest.mark.asyncio
async def test_effort_panel_wraps_and_scrolls_without_transcript_fallback(recording_console, monkeypatch):
    from austere.tui import messages

    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        # Layout assertions must not race the approval fixture's live turn clock.
        frontend._turn_executed = False
        frontend._end_turn()
        before = tuple(controller.transcript.blocks)
        view = ReasoningOptionsView(
            model=ModelRow("provider", "alias", "very-long-model-" * 8),
            options=("default", "low", "medium", "high", "xhigh", "custom-a", "custom-b", "custom-c"),
            selected="high",
            source="protocol",
            accepts_native=True,
        )
        task = asyncio.create_task(frontend.select_reasoning(view))
        await asyncio.sleep(0)
        for width, height in [(80, 30), (36, 12), (100, 30)]:
            controller._app.output = controller._app.renderer.output = SizedDummyOutput(width, height)
            grid = "\n".join(render_app_grid(controller._app, columns=width, rows=height))
            assert "high" in grid
            assert len(_frame_tops(grid.splitlines())) == 1
            if height == 30:
                # Wrapped across rows, so compare without whitespace and the
                # frame's side borders between them.
                unframed = "".join(grid.replace(GLYPHS["frame_side"], "").split())
                assert "".join(messages.text("adapter.model.protocol_effort").split()) in unframed
                # The fixed boundary consumes a row; long context remains scrollable below it.
                (rule_row,) = _frame_tops(grid.splitlines())
                await _send(controller, pipe, "\x1b[6~")
                scrolled = "\n".join(render_app_grid(controller._app, columns=width, rows=height))
                assert "/effort <value>" in scrolled
                assert _frame_tops(scrolled.splitlines()) == [rule_row]
                await _send(controller, pipe, "\x1b[5~")
            assert tuple(controller.transcript.blocks) == before
        await _send(controller, pipe, "\x1b[C")
        grid = "\n".join(render_app_grid(controller._app, columns=36, rows=12))
        assert "custom-c" in grid
        await _send(controller, pipe, "\r")
        assert await asyncio.wait_for(task, 2) == "custom-c"
        assert tuple(controller.transcript.blocks) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_mode", [ApprovalMode.MANUAL, ApprovalMode.AUTO_EDITS])
@pytest.mark.parametrize("kind", ["model", "reasoning", "rollback", "question", "input"])
async def test_adapter_modals_hide_status_and_do_not_switch_mode(recording_console, monkeypatch, kind, initial_mode):
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        frontend.policy.approval_mode = initial_mode
        model = ModelRow("provider", "alias", "choice-model")
        if kind == "model":
            interaction = frontend.select_model(ModelsView(models=(model,)))
        elif kind == "reasoning":
            interaction = frontend.select_reasoning(
                ReasoningOptionsView(
                    model=model, options=("default", "low"), selected="default", default_reasoning="high"
                )
            )
        elif kind == "rollback":
            interaction = frontend.select_rollback_scope(RollbackPreviewView(target_label="checkpoint"))
        elif kind == "question":
            interaction = frontend.request_user_questions(
                _invocation("ask_user_question", {"questions": [{"text": "Pick one", "choices": ["A", "B"]}]})
            )
        else:
            interaction = frontend.read_prompt("feedback")
        task = asyncio.create_task(interaction)
        await asyncio.sleep(0)
        _assert_modal_status(controller)
        focus = controller._app.layout.current_control
        for _ in range(2):
            await _send(controller, pipe, "\x1b[Z")
            _assert_modal_status(controller)
            assert frontend.policy.approval_mode is initial_mode
            assert not task.done()
            assert controller._app.layout.current_control is focus
        assert "shift+tab" not in "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        pipe.send_text("1\r\r" if kind == "question" else "done\r" if kind == "input" else "1")
        result = await asyncio.wait_for(task, 2)
        if kind == "question":
            assert result.answered
        elif kind == "input":
            assert result == "done"
        else:
            assert result is not None
        assert not controller.modal.active
        assert "status-model" in "".join(text for _style, text in controller._status_fragments())
        restored = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        assert "esc stop" in restored and "LIVE_TODO" in restored
        await _send(controller, pipe, "\x1b[Z")
        expected_mode = ApprovalMode.AUTO_EDITS if initial_mode is ApprovalMode.MANUAL else ApprovalMode.AUTO
        assert frontend.policy.approval_mode is expected_mode
        assert frontend.approval_mode_label() in "".join(text for _style, text in controller._status_fragments())


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_mode", [ApprovalMode.MANUAL, ApprovalMode.AUTO_EDITS])
@pytest.mark.parametrize("tool", ["bash", "write_file", "update_file", "exit_plan_mode"])
async def test_approval_modal_shift_tab_neither_switches_mode_nor_approves(
    recording_console, monkeypatch, initial_mode, tool
):
    arguments = {
        "bash": {"command": "printf hello"},
        "write_file": {"file_path": "example.txt", "content": "new"},
        "update_file": {"file_path": "example.txt", "old_string": "old", "new_string": "new"},
        "exit_plan_mode": {},
    }[tool]
    invocation = replace(
        _invocation(tool, arguments), risk=RiskLevel.RUNS_CODE if tool == "bash" else RiskLevel.WRITES_FS
    )
    if tool == "exit_plan_mode":
        invocation = replace(
            invocation, preview=ToolPreview(tool=tool, path="plan.md", kind="plan", content="Short plan")
        )
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        frontend.policy.approval_mode = initial_mode
        task = asyncio.create_task(frontend.request_tool_approval(invocation))
        await asyncio.sleep(0)
        focus = controller._app.layout.current_control
        for _ in range(2):
            await _send(controller, pipe, "\x1b[Z")
            assert frontend.policy.approval_mode is initial_mode
            assert not task.done()
            assert controller._app.layout.current_control is focus
            _assert_modal_status(controller)
        assert "shift+tab" not in "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        pipe.send_text("\r")
        assert (await asyncio.wait_for(task, 2)).approved
        assert not controller.modal.active
        assert frontend.policy.approval_mode is initial_mode


@pytest.mark.asyncio
async def test_plan_modal_keeps_explicit_auto_edits_option(recording_console, monkeypatch):
    invocation = replace(
        _invocation("exit_plan_mode", {}),
        preview=ToolPreview(tool="exit_plan_mode", path="plan.md", kind="plan", content="Short plan"),
    )
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        task = asyncio.create_task(frontend.request_tool_approval(invocation))
        await asyncio.sleep(0)
        _assert_modal_status(controller)
        assert "approve + auto edits" in "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        pipe.send_text("2")
        result = await asyncio.wait_for(task, 2)
        assert result.approved and result.continue_batch and result.continue_graph
        assert frontend.policy.approval_mode is ApprovalMode.AUTO_EDITS
        assert not controller.modal.active
        restored = "".join(text for _style, text in controller._status_fragments())
        assert "auto edits" in restored and "status-model" in restored


@pytest.mark.asyncio
@pytest.mark.parametrize("hint", ["copy", "exit"])
async def test_modal_hides_status_without_clearing_transient_hints(recording_console, monkeypatch, hint):
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        if hint == "copy":
            controller.chat_copy.hint = "copied"
        else:
            controller._exit_confirm_active = True
        before = controller._status_fragments()
        task = asyncio.create_task(frontend._select_prompt("Review", [("approve", "Approve")]))
        await asyncio.sleep(0)
        _assert_modal_status(controller)
        pipe.send_text("\x1b")
        assert await asyncio.wait_for(task, 2) is None
        assert controller._status_fragments() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "change", "fullscreen"),
    [
        ("write_file", "create_short", False),
        ("write_file", "create_medium", False),
        ("write_file", "create_long", True),
        ("write_file", "create_large", True),
        ("write_file", "edit_short", False),
        ("write_file", "edit_medium", False),
        ("write_file", "edit_long", True),
        ("update_file", "edit_short", False),
        ("update_file", "edit_medium", False),
        ("update_file", "edit_long", True),
    ],
)
async def test_file_approval_mode_uses_rendered_changes_not_file_size(
    tmp_path, recording_console, monkeypatch, tool, change, fullscreen
):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    target = tmp_path / "file.txt"
    before = "\n".join(f"line {i}" for i in range(1000))
    if change.startswith("edit"):
        target.write_text(before, encoding="utf-8")
    old = "line 500" if change == "edit_short" else before
    count = 3000 if change == "create_large" else 100
    if change == "edit_medium":
        old = "\n".join(f"line {i}" for i in range(500, 508))
        count = 8
    elif change == "create_medium":
        count = 24
    new = "changed" if change.endswith("short") else "\n".join(f"new {i}" for i in range(count))
    arguments = (
        {"file_path": str(target), "content": before.replace(old, new) if change.startswith("edit") else new}
        if tool == "write_file"
        else {"file_path": str(target), "old_string": old, "new_string": new}
    )
    invocation = replace(_invocation(tool, arguments), preview=await provider.preview(tool, arguments))
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        task = asyncio.create_task(frontend.request_tool_approval(invocation))
        await asyncio.sleep(0)
        grid = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        assert controller.modal.fullscreen is fullscreen
        _assert_modal_status(controller)
        assert ("CHAT_CONTEXT" in grid) is not fullscreen
        assert "cancel" in grid
        if change.endswith("medium"):
            chat_height = controller.chat_selection.window.bounds.height
            assert 0 < chat_height < 20
            assert "new 0" in grid and f"new {count - 1}" in grid
        if fullscreen:
            await _send(controller, pipe, "\x1b[6~" * 150)
            grid = "\n".join(render_app_grid(controller._app, columns=80, rows=40))
            assert f"new {count - 1}" in grid
            assert "cancel" in grid
        pipe.send_text("\x1b")
        assert not (await asyncio.wait_for(task, 2)).approved


@pytest.mark.asyncio
async def test_plan_review_stays_fullscreen_and_empty_feedback_returns_to_it(recording_console, monkeypatch):
    invocation = replace(
        _invocation("exit_plan_mode", {}),
        preview=ToolPreview(tool="exit_plan_mode", path="plan.md", kind="plan", content="Short plan"),
    )
    async with _approval_frontend(recording_console, monkeypatch) as (frontend, controller, pipe):
        task = asyncio.create_task(frontend.request_tool_approval(invocation))
        await asyncio.sleep(0)
        assert controller.modal.fullscreen
        _assert_modal_status(controller)
        assert "CHAT_CONTEXT" not in "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        await _send(controller, pipe, "3")
        assert controller.modal.active and not controller.modal.fullscreen
        _assert_modal_status(controller)
        assert "CHAT_CONTEXT" in "\n".join(render_app_grid(controller._app, columns=80, rows=40))
        restored = asyncio.Event()

        def after_render(_app):
            if controller.modal.fullscreen:
                restored.set()

        controller._app.after_render += after_render
        try:
            await _send(controller, pipe, "\x1b")
            await asyncio.wait_for(restored.wait(), 2)
        finally:
            controller._app.after_render -= after_render
        assert controller.modal.fullscreen
        _assert_modal_status(controller)
        pipe.send_text("4")
        assert not (await asyncio.wait_for(task, 2)).approved
        assert "status-model" in "".join(text for _style, text in controller._status_fragments())


@pytest.mark.asyncio
@pytest.mark.parametrize(("columns", "rows"), [(80, 24), (36, 12), (36, 6)])
@pytest.mark.parametrize("kind", ["select", "wizard", "input"])
async def test_docked_controls_keep_active_row_visible_in_small_windows(kind, columns, rows):
    output = SizedDummyOutput(columns, rows)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = _controller()
        controller.transcript.append(("CHAT_CONTEXT",), {})
        controller._buffer.text = "draft"
        await _start(controller)
        if kind == "select":
            panel = build_select_panel("pick", [(str(i), f"choice {i}") for i in range(20)])
            keys, expected = "\x1b[B" * 19, "choice 19"
        elif kind == "wizard":
            panel = build_question_wizard_panel(
                [
                    {
                        "title": "中文标题需要换行，仍然可以选择",
                        "why": "",
                        "multiple": False,
                        "options": [(str(i), "中文选项" * 12) for i in range(4)],
                    }
                ]
            )
            keys, expected = "5" + "long answer " * 20 + "END_MARKER", "END_MARKER"
        else:
            panel = input_panel("feedback", allow_rollback_shortcut=False)
            keys, expected = "line\x0a" * 20 + "END_MARKER", "END_MARKER"
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            await _send(controller, pipe, keys)
            grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
            assert expected in grid
            assert "CHAT_CONTEXT" in grid
            assert "Window too small" not in grid
            assert controller._buffer.text == "draft"
            assert not controller._pending
            assert controller._app.layout.current_control is panel.focus
            output._size = Size(rows=40, columns=100)
            grid = "\n".join(render_app_grid(controller._app, columns=100, rows=40))
            assert expected in grid
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert controller._app.layout.current_buffer is controller._buffer
        finally:
            await controller.stop()
