import asyncio

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from austere.tui.controls.input_app import ReplInputController
from austere.tui.controls.modal import input_panel
from austere.tui.controls.select import build_select_panel
from austere.tui.controls.wizard import build_question_wizard_panel
from tests.helpers.tui_snapshot.harness import render_app_grid


def _controller():
    return ReplInputController(
        status_row=lambda: [("", "status")], exec_region=lambda: [], cycle_approval_mode=lambda: None
    )


async def _start(controller):
    rendered = asyncio.Event()
    controller._app.after_render += lambda _app: rendered.set()
    controller.start()
    await asyncio.wait_for(rendered.wait(), 2)


@pytest.mark.asyncio
async def test_modal_selection_uses_main_app_and_restores_draft():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        controller = _controller()
        controller._buffer.text = "draft"
        controller._submit("queued")
        await _start(controller)
        loop_task = controller._loop_task
        try:
            panel = build_select_panel("pick", [("a", "A"), ("b", "B")])
            task = asyncio.create_task(controller.show_modal(panel))
            await asyncio.sleep(0)
            controller.transcript.append(("background notice",), {})
            pipe.send_text("2")
            assert await asyncio.wait_for(task, 2) == "b"
            assert controller._loop_task is loop_task and controller._app.is_running
            assert controller._buffer.text == "draft"
            assert controller._pending[0].text == "queued"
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
            panel = input_panel("feedback", allow_rollback_shortcut=False, cycle_approval_mode=lambda: None)
            task = asyncio.create_task(controller.show_modal(panel))
            await asyncio.sleep(0)
            pipe.send_text("answer\r")
            assert await asyncio.wait_for(task, 2) == "answer"
            assert controller._app.is_running
            assert not controller._pending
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
async def test_long_preview_scrolls_without_hiding_approval_choices():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        controller = _controller()
        await _start(controller)
        panel = build_select_panel(
            "",
            [("approve", "Approve"), ("deny", "Deny")],
            header="\n".join(f"preview {index}" for index in range(100)),
        )
        task = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            grid = "\n".join(render_app_grid(controller._app, columns=60, rows=12))
            assert "Approve" in grid and "Deny" in grid
            assert "preview 0" in grid
            pipe.send_text("\x1b")
            assert await asyncio.wait_for(task, 2) is None
            assert controller._app.is_running
        finally:
            await controller.stop()
