import asyncio
from io import StringIO

import pytest

from core_v2.runtime.event import Event, EventKind
from tui.activity import ActivityCursor


def test_activity_cursor_renders_and_clears_transient_frame():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)

    cursor._render_frame()
    cursor.clear()

    assert stream.getvalue() == "\033[96;49m-\033[0m\b \b"


def test_activity_cursor_default_interval_is_deliberate():
    cursor = ActivityCursor(stream=StringIO(), enabled=True)

    assert cursor.interval == 0.22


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


def test_activity_cursor_thinking_status_renders_label_with_dynamic_color():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)

    cursor.set_thinking()
    cursor._render_frame()
    cursor.clear()
    cursor._render_frame()

    output = stream.getvalue()
    assert "Thinking" in output
    assert "\033[38;5;81m" in output
    assert "\033[38;5;111m" in output
    assert cursor._visible_width == len("Thinking")
    assert cursor._persistent is True


def test_activity_cursor_repeated_thinking_status_does_not_clear_label():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)

    cursor.set_thinking()
    cursor._render_frame()
    cursor.set_thinking()
    cursor._render_frame()

    output = stream.getvalue()
    assert "Thinking" in output
    assert "        \b\b\b\b\b\b\b\b" not in output
    assert "\033[38;5;81m" in output
    assert "\033[38;5;111m" in output


def test_activity_cursor_thinking_status_leaves_cursor_after_label_between_frames():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)

    cursor.set_thinking()
    cursor._render_frame()
    first = stream.getvalue()
    cursor._render_frame()
    second = stream.getvalue()[len(first):]
    cursor.clear()
    cleared = stream.getvalue()[len(first) + len(second):]

    assert first == "\033[38;5;81mThinking\033[0m"
    assert second == "\b" * len("Thinking") + "\033[38;5;111mThinking\033[0m"
    assert cleared == "\b" * len("Thinking") + " " * len("Thinking") + "\b" * len("Thinking")


def test_activity_cursor_wrap_event_uses_thinking_status_without_pausing():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)
    events = []

    wrapped = cursor.wrap_event(lambda *event: events.append(event))
    wrapped("React", "ReasoningDelta", "hidden reasoning")
    cursor._render_frame()

    assert events == [("React", "ReasoningDelta", "hidden reasoning")]
    assert "Thinking" in stream.getvalue()
    assert cursor._paused is False


def test_activity_cursor_wrap_event_v2_uses_thinking_status_without_pausing():
    stream = StringIO()
    cursor = ActivityCursor(stream=stream, enabled=True)
    events = []
    event = Event(
        run_id="run-1",
        step_id="step-1",
        node_id="llm",
        kind=EventKind.THINKING_DELTA,
        payload={"text": "hidden reasoning"},
    )

    wrapped = cursor.wrap_event_v2(lambda item: events.append(item))
    wrapped(event)
    cursor._render_frame()

    assert events == [event]
    assert "Thinking" in stream.getvalue()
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
