import asyncio
from io import StringIO

import pytest

from tui.activity import ActivityCursor


def test_activity_cursor_renders_and_clears_transient_frame():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)

    cursor._render_frame()
    cursor.clear()

    assert stream.getvalue() == "\033[96;49m-\033[0m\b \b"


def test_activity_cursor_wrap_event_clears_before_output_and_resumes():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)
    events = []

    cursor._render_frame()
    wrapped = cursor.wrap_event(lambda *event: events.append(event))
    wrapped("React", "Tool Call", "calculator({})")

    assert events == [("React", "Tool Call", "calculator({})")]
    assert stream.getvalue() == "\033[96;49m-\033[0m\b \b"
    assert cursor._visible is False
    assert cursor._paused is False


@pytest.mark.asyncio
async def test_activity_cursor_wrap_async_callback_pauses_while_awaiting():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)
    states = []

    cursor._render_frame()

    async def callback():
        states.append((cursor._paused, cursor._visible))
        await asyncio.sleep(0)
        states.append((cursor._paused, cursor._visible))
        return "done"

    result = await cursor.wrap_async_callback(callback)()

    assert result == "done"
    assert states == [(True, False), (True, False)]
    assert cursor._paused is False


@pytest.mark.asyncio
async def test_activity_cursor_context_stops_and_clears_frame():
    stream = StringIO()

    async with ActivityCursor(stream=stream, enabled=True, interval=0.01):
        await asyncio.sleep(0.02)

    assert stream.getvalue().startswith("\033[?25l")
    assert stream.getvalue().endswith(" \b\033[?25h")


@pytest.mark.asyncio
async def test_activity_cursor_pause_and_resume_toggle_terminal_cursor():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)

    cursor.start()
    cursor.pause()
    cursor.resume()
    await cursor.stop()

    assert "\033[?25l" in stream.getvalue()
    assert "\033[?25h" in stream.getvalue()
    assert cursor._cursor_hidden is False
