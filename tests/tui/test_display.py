"""DisplayManager state transitions — single-Live coordinator."""

from __future__ import annotations

from rich.text import Text

from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.display import (
    _STREAM_STATUS_WORDS,
    DisplayManager,
    _choose_stream_status_word,
    _live_renderable,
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
    assert dm._spinner is not None
    assert dm._stream_status_word in _STREAM_STATUS_WORDS
    dm.hide()
    assert dm.mode == "idle"


def test_live_renderable_uses_transcript_margin(recording_console):
    lines = recording_console.render_lines(_live_renderable(Text("live body")))

    assert lines[0][0].text == _MARGIN


def test_thinking_spinner_is_not_transcript_margin_wrapped(recording_console):
    dm = DisplayManager()
    dm.show_thinking()

    assert dm._live is not None
    assert dm._live.renderable.renderables == [dm._spinner]
    dm.hide()


def test_show_tool_output_adds_spinner_footer(recording_console):
    dm = DisplayManager()
    dm.show_tool_output(Text("line"))

    renderable = dm._tool_output_live_renderable()
    lines = recording_console.render_lines(renderable)
    text = "".join(segment.text for line in lines for segment in line)

    assert lines[0][0].text == _MARGIN
    assert "".join(segment.text for segment in lines[-2]).strip() == ""
    assert lines[-1][0].text != _MARGIN
    assert "line" in text
    assert "running" in text
    assert "Esc stop" in text
    dm.hide()


def test_show_tool_output_throttles_live_updates(recording_console):
    dm = DisplayManager()
    dm.show_tool_output(Text("first"))

    calls = []

    class FakeLive:
        def update(self, renderable):
            calls.append(renderable)

    dm._live = FakeLive()
    dm.show_tool_output(Text("second"))

    assert calls == []
    assert dm._tool_output_update_pending is True
    dm.hide()


def test_feed_markdown_accumulates_buffer(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("hello ")
    dm.feed_markdown("world")
    assert dm._md_buffer == "hello world"
    dm.hide()


def test_streaming_then_thinking_swaps_live(recording_console):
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
    live_first = dm._live
    dm.show_thinking()
    assert dm._live is live_first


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
