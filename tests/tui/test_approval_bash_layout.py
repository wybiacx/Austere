"""Bash approval sizing and wrapping through the real modal render path."""

import asyncio
from contextlib import asynccontextmanager, suppress

import pytest
from prompt_toolkit.application.current import set_app
from prompt_toolkit.formatted_text import to_plain_text
from prompt_toolkit.layout import walk
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.output.base import Size

from austere.tui.controls.frame import FRAME_INSET, frame_mode
from austere.tui.controls.transcript import ScrollableTextControl
from austere.tui.theme import GLYPHS
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin
from tests.helpers.tui_input_app import _controller
from tests.helpers.tui_snapshot.harness import SizedDummyOutput, render_app_grid


def _frame_top(lines: list[str]) -> int:
    """The row of the docked frame's top border (the panel boundary, D47)."""
    corner, rule = GLYPHS["frame_top_left"], GLYPHS["section_rule"] * 2 + " "
    return next(index for index, line in enumerate(lines) if line.startswith(corner) or line.startswith(rule))


def _unframe(line: str, boxed: bool) -> str:
    """A body row without the box frame's border and padding columns."""
    return line[2:].rstrip().removesuffix(GLYPHS["frame_side"]).rstrip() if boxed else line


@asynccontextmanager
async def _approval(recording_console, monkeypatch, command, *, tool="bash"):
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    frontend = _frontend()
    controller = _controller(transcript=frontend.presentation.store)
    controller._app.output = SizedDummyOutput(80, 24)
    frontend._controller = controller
    monkeypatch.setattr(recording_console, "transcript", controller.transcript)
    controller.transcript.append(("CHAT_CONTEXT",), {})
    task = asyncio.create_task(frontend.request_tool_approval(_invocation(tool, {"command": command})))
    await asyncio.sleep(0)
    try:
        yield controller
        controller.modal.future.set_result("cancel_to_human")
        result = await task
        assert not result.approved and result.continue_graph and not result.continue_batch
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["bash", "shell"])
@pytest.mark.parametrize("command_lines", [1, 6, 13, 14, 15, 35])
async def test_bash_approval_height_tracks_rendered_content(recording_console, monkeypatch, tool, command_lines):
    command = "\n".join(f"echo item_{index}" for index in range(command_lines))
    async with _approval(recording_console, monkeypatch, command, tool=tool) as controller:
        recording_console.width = 80
        for rows in (24, 12, 40, 24):
            controller._app.output._size = Size(rows=rows, columns=80)
            lines = render_app_grid(controller._app, columns=80, rows=rows)
            grid = "\n".join(lines)
            # Frame: top border (carrying the title, D53), the blank row under
            # it (D54), command padding, gap, two-action menu and the bottom
            # border carrying the legend. A docked frame keeps one spacer row
            # between it and the chat (D54); a full-screen one has no chat.
            frame_height = command_lines + 8
            fullscreen = frame_height >= rows
            spacer = 0 if fullscreen or rows < 10 else 1
            chat_height = max(0, rows - frame_height - spacer)
            assert _frame_top(lines) == chat_height + spacer
            if spacer:
                assert lines[chat_height].strip() == ""
            assert ("CHAT_CONTEXT" in grid) is (chat_height > 0)
            assert controller.modal.fullscreen is fullscreen
            assert "1. accept" in grid and "2. cancel" in grid
            assert "Window too small" not in grid
            if frame_height <= rows:
                assert f"echo item_{command_lines - 1}" in grid


@pytest.mark.asyncio
@pytest.mark.parametrize("console_tracks_viewport", [True, False])
@pytest.mark.parametrize(
    "command",
    [
        "echo " + " ".join(f"item_{i}" for i in range(30)),
        "echo " + "x" * 240 + "END_MARKER",
        'echo "' + "中文参数" * 40 + '"',
        "\n".join(f"echo row_{i}" for i in range(40)),
    ],
    ids=["spaced", "unbroken", "wide-characters", "script"],
)
async def test_bash_command_reflows_without_losing_content(
    recording_console, monkeypatch, command, console_tracks_viewport
):
    async with _approval(recording_console, monkeypatch, command) as controller:
        panel = controller.modal.panel
        preview = next(
            window.content
            for window in walk(panel.container)
            if isinstance(window, Window) and isinstance(window.content, ScrollableTextControl)
        )
        for columns, rows in ((80, 24), (36, 12), (100, 40), (60, 24)):
            controller._app.output._size = Size(rows=rows, columns=columns)
            if console_tracks_viewport:
                recording_console.width = columns
            preview.offset = 0
            grid = render_app_grid(controller._app, columns=columns, rows=rows)
            with set_app(controller._app):
                # The preview renders at the width between the frame's borders.
                boxed = frame_mode() == "box"
                inner = columns - FRAME_INSET if boxed else columns
                expected = to_plain_text(preview.text.at_width(inner)).splitlines()
            # The title sits on the frame's top border (D53): every preview row
            # is command data (the code block's padding rows are blank).
            assert "".join("".join(expected).split()) == "".join(command.split())
            for offset in range(0, len(expected), preview.height):
                preview.scroll(offset - preview.offset)
                grid = render_app_grid(controller._app, columns=columns, rows=rows)
                start = _frame_top(grid) + 1
                visible = [_unframe(line, boxed) for line in grid[start : start + preview.height]]
                assert visible == [line.rstrip() for line in expected[preview.offset : preview.offset + preview.height]]
                assert "1. accept" in "\n".join(grid) and "2. cancel" in "\n".join(grid)
                assert controller._app.layout.current_control is panel.focus
            assert preview.offset == max(0, len(expected) - preview.height)
