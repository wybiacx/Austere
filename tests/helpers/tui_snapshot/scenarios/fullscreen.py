"""Full-screen viewport and embedded-modal grid snapshots."""

import asyncio

from austere.app.session import SessionStatus
from austere.app.views import ShellTaskRow, SubagentPanelRow
from austere.tui.adapter import TerminalAdapter
from austere.tui.console import get_console
from austere.tui.controls.select import build_select_panel
from austere.tui.markdown import CompactMarkdown
from tests.helpers.tui_input_app import _controller
from tests.helpers.tui_snapshot.harness import SizedDummyOutput, render_app_grid
from tests.helpers.tui_snapshot.registry import scenario


async def _grid(columns, rows, *, browsing=False, modal=False, selecting=False):
    controller = _controller(status_row=lambda: [("class:muted", "manual")])
    controller._app.output = SizedDummyOutput(columns, rows)
    console = get_console()
    previous = console.transcript
    console.transcript = controller.transcript
    try:
        for index in range(24):
            console.print(CompactMarkdown(f"Message {index}: 中文与 English 混排。"))
        console.print(CompactMarkdown("```python\nprint('hello')\n```\n\n**Final response**"))
        controller._buffer.text = "draft 草稿"
        if browsing:
            controller.viewport.home()
            console.print("background task finished")
        if modal:
            panel = build_select_panel(
                "Review",
                [("approve", "Approve"), ("deny", "Deny")],
                header="\n".join(f"preview line {index}" for index in range(80)),
            )
            controller.modal.panel = panel
            controller._app.layout.focus(panel.focus)
        if selecting:
            controller.viewport.home()
            render_app_grid(controller._app, columns=columns, rows=rows)
            controller.chat_selection.present(controller.chat_selection.window.render_info.ui_content)
            controller.chat_selection.pointer = (2, 0)
            controller.chat_selection.begin()
            selection = controller.chat_selection.selection
            selection.viewport.scroll(8)
            frame = selection.viewport.layout(columns, selection.viewport.height)
            frame.commit()
            selection.present(frame)
            selection.move(12, 3)
        return render_app_grid(controller._app, columns=columns, rows=rows)
    finally:
        console.transcript = previous


@scenario("chat", "fullscreen", kind="grid", width=80, height=24)
def _chat():
    return asyncio.run(_grid(80, 24))


@scenario("chat-narrow", "fullscreen", kind="grid", width=40, height=8)
def _chat_narrow():
    return asyncio.run(_grid(40, 8))


@scenario("chat-unread", "fullscreen", kind="grid", width=80, height=24)
def _chat_unread():
    return asyncio.run(_grid(80, 24, browsing=True))


@scenario("chat-selection", "fullscreen", kind="grid", width=40, height=12)
def _chat_selection():
    return asyncio.run(_grid(40, 12, selecting=True))


@scenario("approval-long", "fullscreen", kind="grid", width=60, height=12)
def _approval_long():
    return asyncio.run(_grid(60, 12, modal=True))


async def _status_grid(presentation=None):
    frontend = TerminalAdapter()
    frontend.apply_status(
        SessionStatus(
            mode="react-v2",
            model="demo-model",
            reasoning="high",
            mcp_enabled=False,
            context_tokens=500,
            context_limit_tokens=1000,
            context_overflow_tokens=0,
            tasks=(),
            plan_active=True,
        )
    )
    frontend.shell_rows_provider = lambda: (ShellTaskRow("s1", "npm run dev", 1.0),)
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("t1", "running", "inspect tests", "reading", 1.0),)
    controller = _controller(status_row=frontend._bottom_toolbar)
    frontend._controller = controller
    controller._app.output = SizedDummyOutput(100, 24)
    controller.transcript.append(("Review the command before running it.",), {})
    if presentation is not None:
        panel = build_select_panel(
            "",
            [("approve", "accept · run once"), ("cancel", "cancel · return to user")],
            header="Bash · output a test line · in sandbox\n\nprintf 'hello\\n'",
            presentation=presentation,
        )
        controller.modal.panel = panel
        controller.modal.fullscreen = presentation == "fullscreen"
        controller._app.layout.focus(panel.focus)
    return render_app_grid(controller._app, columns=100, rows=24)


@scenario("status-normal", "fullscreen", kind="grid", width=100, height=24)
def _status_normal():
    return asyncio.run(_status_grid())


@scenario("status-modal-docked", "fullscreen", kind="grid", width=100, height=24)
def _status_modal_docked():
    return asyncio.run(_status_grid("docked"))


@scenario("status-modal-fullscreen", "fullscreen", kind="grid", width=100, height=24)
def _status_modal_fullscreen():
    return asyncio.run(_status_grid("fullscreen"))
