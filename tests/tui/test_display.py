"""DisplayManager state transitions — streaming coordinator (no Rich Live)."""

from __future__ import annotations

from austere.tui import display as display_module
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.display import (
    _STREAM_STATUS_WORDS,
    _STREAM_TRANSCRIPT_FLUSH_INTERVAL,
    _TOOL_OUTPUT_REDRAW_INTERVAL,
    _TOOL_TAIL_LINES,
    DisplayManager,
    _choose_stream_status_word,
    _stream_status_text,
    get_display,
)

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def test_initial_mode_is_idle():
    dm = DisplayManager()
    assert dm.mode == "idle"


def test_hide_when_idle_is_noop():
    dm = DisplayManager()
    dm.hide()
    assert dm.mode == "idle"


def test_feed_markdown_transitions_to_streaming(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("hello")
    assert dm.mode == "streaming"
    assert dm._stream_status_word in _STREAM_STATUS_WORDS
    dm.hide()
    assert dm.mode == "idle"


def test_feed_markdown_accumulates_buffer(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("hello ")
    dm.feed_markdown("world")
    assert dm._md_buffer == "hello world"
    dm.hide()


def test_streaming_then_thinking_keeps_streaming(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("partial")
    dm.show_thinking()
    assert dm.mode == "streaming"
    assert dm._md_buffer == "partial"
    dm.hide()
    assert dm.mode == "idle"


def test_thinking_after_streaming_does_not_drop_markdown_buffer(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("first")
    dm.show_thinking()
    dm.feed_markdown(" second")

    assert dm.mode == "streaming"
    assert dm._md_buffer == "first second"
    dm.hide()
    assert "first second" in recording_console.export_text()


def test_show_thinking_idempotent(recording_console):
    dm = DisplayManager()
    dm.show_thinking()
    assert dm.mode == "thinking"
    dm.show_thinking()
    assert dm.mode == "thinking"


def test_reset_clears_buffer(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("partial output")
    dm.reset()
    assert dm.mode == "idle"
    assert dm._md_buffer == ""


def test_get_display_returns_singleton():
    a = get_display()
    b = get_display()
    assert a is b


def test_feed_markdown_empty_delta_is_noop(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("")
    assert dm.mode == "idle"


# ── status accessors (toolbar feed) ──────────────────────────────────────────


def test_status_line_idle_is_none():
    dm = DisplayManager()
    assert dm.status_line() is None


def test_status_line_reports_thinking():
    dm = DisplayManager()
    dm.show_thinking()
    status = dm.status_line()
    assert status is not None
    assert status.kind == "thinking"
    assert status.label == "thinking"
    assert status.elapsed >= 0.0


def test_status_line_reports_streaming(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("hi")
    status = dm.status_line()
    assert status is not None
    assert status.kind == "streaming"
    assert status.label in _STREAM_STATUS_WORDS
    dm.hide()


def test_tool_output_lines_status_and_tail():
    dm = DisplayManager()
    lines = [("stdout", f"line {i}") for i in range(_TOOL_TAIL_LINES + 5)]
    lines.append(("stderr", "boom"))
    dm.show_tool_output_lines("bash", lines)

    assert dm.mode == "tool_output"
    status = dm.status_line()
    assert status is not None
    assert status.kind == "tool_output"
    assert status.label == "running"

    tail = dm.tool_tail()
    assert tail is not None
    assert tail.name == "bash"
    assert len(tail.lines) == _TOOL_TAIL_LINES
    assert tail.lines[-1] == ("stderr", "boom")

    dm.hide()
    assert dm.tool_tail() is None
    assert dm.status_line() is None


def test_tool_output_redraw_hook_is_throttled(monkeypatch):
    dm = DisplayManager()
    calls: list[int] = []
    dm.set_redraw_hook(lambda: calls.append(1))

    clock = {"now": 100.0}
    monkeypatch.setattr(display_module.time, "monotonic", lambda: clock["now"])

    # First delta always redraws; rapid follow-ups inside the window are coalesced.
    dm.show_tool_output_lines("bash", [("stdout", "a")])
    dm.show_tool_output_lines("bash", [("stdout", "ab")])
    clock["now"] += _TOOL_OUTPUT_REDRAW_INTERVAL / 2
    dm.show_tool_output_lines("bash", [("stdout", "abc")])
    assert len(calls) == 1

    # Past the throttle window the next delta redraws again.
    clock["now"] += _TOOL_OUTPUT_REDRAW_INTERVAL
    dm.show_tool_output_lines("bash", [("stdout", "abcd")])
    assert len(calls) == 2


def test_tool_output_redraw_hook_noop_without_hook():
    dm = DisplayManager()
    # No hook registered: updating the tail must not raise.
    dm.show_tool_output_lines("bash", [("stdout", "a")])
    assert dm.mode == "tool_output"


def test_stream_status_does_not_include_raw_markdown_body(recording_console):
    dm = DisplayManager()
    text = "# Title\n\n- item\n\nend"
    dm.feed_markdown(text)

    status = _stream_status_text("composing", 1.2)
    assert "composing" in status.plain
    assert "1.2s" in status.plain
    assert "chars" not in status.plain
    assert dm._md_buffer == "- item\n\nend"
    dm.hide()
    out = recording_console.export_text()
    assert "Title" in out
    assert "item" in out
    assert "end" in out


def test_stream_status_word_rotates_after_ten_seconds(monkeypatch):
    calls = iter(["composing", "weaving"])
    monkeypatch.setattr("austere.tui.display.random.choice", lambda choices: next(calls))

    dm = DisplayManager()
    dm._reset_stream_status(100.0)

    assert dm._stream_status_label(109.9) == "composing"
    assert dm._stream_status_label(110.0) == "weaving"
    assert dm._stream_status_next_rotate == 120.0


def test_choose_stream_status_word_avoids_current(monkeypatch):
    captured = []

    def fake_choice(choices):
        captured.extend(choices)
        return choices[0]

    monkeypatch.setattr("austere.tui.display.random.choice", fake_choice)
    word = _choose_stream_status_word("composing")

    assert word in _STREAM_STATUS_WORDS
    assert "composing" not in captured


# ── streaming markdown finalization ──────────────────────────────────────────


def test_feed_markdown_keeps_full_buffer_until_hide(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("First paragraph.\n\nSecond ")
    assert dm._md_buffer == "Second "
    dm.hide()
    out = recording_console.export_text()
    assert "First paragraph" in out
    assert "Second" in out


def test_feed_markdown_defers_stable_blocks_until_ticker_flush(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("First paragraph.\n\n")

    assert "First paragraph" not in recording_console.export_text()
    assert dm._deferred_markdown_chunks

    assert dm.flush_deferred_markdown(now=100.0) is True

    assert "First paragraph" in recording_console.export_text()
    assert dm._deferred_markdown_chunks == []


def test_stable_markdown_blocks_are_batched_until_flush_interval(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("First paragraph.\n\n")
    assert dm.flush_deferred_markdown(now=100.0) is True

    dm.feed_markdown("Second paragraph.\n\n")

    assert "Second paragraph" not in recording_console.export_text()
    assert dm._deferred_markdown_chunks

    assert dm.flush_deferred_markdown(now=100.0 + _STREAM_TRANSCRIPT_FLUSH_INTERVAL - 0.01) is False
    assert dm.flush_deferred_markdown(now=100.0 + _STREAM_TRANSCRIPT_FLUSH_INTERVAL + 0.001) is True

    assert "Second paragraph" in recording_console.export_text()
    assert dm._deferred_markdown_chunks == []


def test_hide_force_flushes_deferred_markdown_with_final_tail(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("First paragraph.\n\n")
    dm.feed_markdown("Second paragraph.\n\nTail in progress")

    assert "First paragraph" not in recording_console.export_text()
    assert "Second paragraph" not in recording_console.export_text()
    dm.hide()

    out = recording_console.export_text()
    assert "First paragraph" in out
    assert "Second paragraph" in out
    assert "Tail in progress" in out


def test_feed_markdown_preserves_spacing_between_committed_paragraphs(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("First paragraph.\n\n")
    dm.feed_markdown("Second paragraph.\n\n")
    dm.hide()

    out = recording_console.export_text()
    lines = [line.rstrip() for line in out.splitlines()]
    first = next(i for i, line in enumerate(lines) if line == f"{_MARGIN}First paragraph.")
    second = next(i for i, line in enumerate(lines) if line == f"{_MARGIN}Second paragraph.")
    assert any(line.strip() == "" for line in lines[first + 1 : second])


def test_feed_markdown_preserves_single_pending_blank_before_streamed_table(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("Intro paragraph.\n\n")
    dm.feed_markdown("| File | Size |\n| --- | ---: |\n| quicksort | 35.7 KB |\n\nTail")
    dm.hide()

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    table_start = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌"))
    assert lines[table_start - 2] == f"{_MARGIN}Intro paragraph."
    assert lines[table_start - 1].strip() == ""


def test_feed_markdown_preserves_spacing_after_streamed_list_before_paragraph(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("- one\n- two\n\n")
    dm.feed_markdown("Tail paragraph.\n\n")
    dm.hide()

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    paragraph = next(index for index, line in enumerate(lines) if line == f"{_MARGIN}Tail paragraph.")
    assert lines[paragraph - 1].strip() == ""


def test_feed_markdown_keeps_code_block_intact(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("Intro line.\n\n```python\ndef f():\n\n    return 1\n")
    assert "```" in dm._md_buffer
    assert "Intro line" not in dm._md_buffer
    dm.feed_markdown("```\n\ntrailing in progress")
    assert dm._md_buffer == "trailing in progress"
    dm.hide()


def test_hide_commits_remaining_tail(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("Just a single line without trailing blank.")
    assert dm._md_buffer == "Just a single line without trailing blank."
    dm.hide()
    out = recording_console.export_text()
    assert "Just a single line" in out
    assert dm._md_buffer == ""


def test_hide_renders_loose_list_as_one_markdown_document(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("1. item title\n\n   continuation paragraph\n\n2. next item\n")
    dm.hide()

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    continuation = next(line for line in lines if "continuation paragraph" in line)
    assert continuation.startswith("   ")


def test_streaming_markdown_uses_compact_block_spacing(recording_console):
    dm = DisplayManager()
    dm.feed_markdown(
        "Project analysis\n\n"
        "---\n\n"
        "## Files\n\n"
        "| File | Purpose |\n"
        "|---|---|\n"
        "| sha256.cpp | implementation |\n\n"
        "---\n\n"
        "## API\n\n"
        "- one-shot hash\n"
        "- streaming hash\n"
    )
    dm.hide()

    out = recording_console.export_text()
    lines = [line.rstrip() for line in out.splitlines()]
    assert "\n\n\n" not in out
    assert "" not in lines[:3]
    assert f"{_MARGIN}Project analysis" in lines
    assert f"{_MARGIN}Files" in lines
    table_start = next(
        index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌") and line.endswith("┐")
    )
    assert lines[table_start - 2] == f"{_MARGIN}Files"
    assert lines[table_start - 1].strip() == ""
    assert f"{_MARGIN}│ File       │ Purpose        │" in lines
    assert f"{_MARGIN}│ sha256.cpp │ implementation │" in lines
    assert any(line.startswith(f"{_MARGIN}└") and line.endswith("┘") for line in lines)
    assert f"{_MARGIN}API" in lines
    assert f"{_MARGIN} • one-shot hash" in lines
