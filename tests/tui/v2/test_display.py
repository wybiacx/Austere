"""DisplayManager state transitions — single-Live coordinator."""

from __future__ import annotations

import pytest

from tui.v2.display import DisplayManager, _find_last_safe_commit_pos, get_display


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
    dm.hide()
    assert dm.mode == "idle"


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
    assert dm.mode == "thinking"
    dm.hide()
    assert dm.mode == "idle"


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


def test_print_compact_text_hides_first(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("streaming")
    dm.print_compact_text("compact says")
    assert dm.mode == "compact"


def test_get_display_returns_singleton():
    a = get_display()
    b = get_display()
    assert a is b


def test_feed_markdown_empty_delta_is_noop(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("")
    assert dm.mode == "idle"


# ── streaming commit boundary (the scrollback-duplication bugfix) ────────────


def test_commit_pos_returns_zero_without_paragraph_break():
    assert _find_last_safe_commit_pos("just one line\nwithout blank") == 0


def test_commit_pos_finds_blank_line():
    text = "First paragraph.\n\nSecond para in progress"
    pos = _find_last_safe_commit_pos(text)
    assert pos > 0
    assert text[:pos].endswith("\n\n")
    assert text[pos:] == "Second para in progress"


def test_commit_pos_keeps_returning_latest_boundary():
    text = "a\n\nb\n\nc in progress"
    pos = _find_last_safe_commit_pos(text)
    assert text[:pos] == "a\n\nb\n\n"


def test_commit_pos_skips_blank_lines_inside_code_block():
    text = "Here:\n\n```python\ndef f():\n\n    pass\n```\n\ntrailing"
    pos = _find_last_safe_commit_pos(text)
    # The \n\n INSIDE the code fence must not split; safe boundary is after ```
    assert "trailing" in text[pos:]
    assert "```" not in text[pos:]


def test_commit_pos_handles_unclosed_code_fence():
    # Open fence with no closing — must not commit anything past the fence
    text = "Intro.\n\n```python\nstill writing\n\nmore code"
    pos = _find_last_safe_commit_pos(text)
    # Can commit "Intro.\n\n" but nothing else (we're inside open fence)
    assert text[:pos] == "Intro.\n\n"


def test_feed_markdown_commits_completed_paragraph(recording_console):
    """Completed paragraph should land in scrollback; tail stays in Live buffer."""
    dm = DisplayManager()
    dm.feed_markdown("First paragraph.\n\nSecond ")
    # First paragraph was committed → not in buffer anymore
    assert "First paragraph" not in dm._md_buffer
    assert dm._md_buffer == "Second "
    # And it was printed (to recording console)
    out = recording_console.export_text()
    assert "First paragraph" in out
    dm.hide()


def test_feed_markdown_keeps_code_block_intact(recording_console):
    """A streaming code block must not be split by interior blank lines."""
    dm = DisplayManager()
    dm.feed_markdown("Intro line.\n\n```python\ndef f():\n\n    return 1\n")
    # Code block still open — nothing inside ``` should be committed.
    assert "```" in dm._md_buffer
    dm.feed_markdown("```\n\ntrailing in progress")
    # Now code block is closed; the whole code section + the \n\n boundary
    # after it should have been committed, leaving only the trailing tail.
    assert dm._md_buffer == "trailing in progress"
    assert "```" not in dm._md_buffer
    dm.hide()


def test_hide_commits_remaining_tail(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("Just a single line without trailing blank.")
    assert dm._md_buffer == "Just a single line without trailing blank."
    dm.hide()
    out = recording_console.export_text()
    assert "Just a single line" in out
    assert dm._md_buffer == ""
