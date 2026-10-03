"""DisplayManager state transitions — streaming coordinator (no Rich Live)."""

from __future__ import annotations

import pytest
from rich.cells import cell_len

from austere.tui import display as display_module
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.display import (
    _STREAM_TRANSCRIPT_FLUSH_INTERVAL,
    _TOOL_OUTPUT_REDRAW_INTERVAL,
    _TOOL_TAIL_LINES,
    DisplayManager,
    _stream_status_words,
    get_display,
)
from austere.tui.markdown import CompactMarkdown
from austere.tui.theme import GLYPHS

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS
# The first block of an assistant text segment carries the ● bullet in the gutter.
_FIRST_MARGIN = GLYPHS["response_prefix"] + " " * (OUTPUT_MARGIN_COLUMNS - cell_len(GLYPHS["response_prefix"]))


def test_assistant_response_marker_is_neutral(recording_console):
    from tests.helpers.tui_styles import fg_sgr

    dm = DisplayManager()
    dm.feed_markdown("Plain response.")
    dm.hide()
    output = recording_console.export_text(styles=True)

    assert fg_sgr("muted") + GLYPHS["response_prefix"] in output
    assert fg_sgr("tool") not in output


def test_response_prefix_is_u25cf_black_circle():
    assert GLYPHS["response_prefix"] == "●"
    assert ord(GLYPHS["response_prefix"]) == 0x25CF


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
    assert dm._stream_status_word in _stream_status_words()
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
    assert status.label in _stream_status_words()
    dm.hide()


def test_status_line_reports_safety_review():
    dm = DisplayManager()
    dm.show_safety_review("bash")
    status = dm.status_line()
    assert status is not None
    assert status.kind == "safety_review"
    assert status.label == "safety · Bash"
    assert status.elapsed >= 0.0

    dm.clear_safety_review()
    assert dm.status_line() is None


def test_clear_safety_review_leaves_other_modes_alone():
    dm = DisplayManager()
    dm.show_thinking()
    dm.clear_safety_review()
    assert dm.mode == "thinking"


def test_tool_output_lines_status_and_tail():
    dm = DisplayManager()
    lines = [f"line {i}" for i in range(_TOOL_TAIL_LINES + 5)]
    lines.append("boom")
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
    assert tail.lines[-1] == "boom"

    dm.hide()
    assert dm.tool_tail() is None
    assert dm.status_line() is None


def test_tool_output_command_survives_line_updates_and_clears_on_hide():
    dm = DisplayManager()
    # The hold path enters tool_output mode with the command and no lines yet.
    dm.show_tool_output_lines("bash", [], command="uv run pytest")
    tail = dm.tool_tail()
    assert tail is not None
    assert tail.command == "uv run pytest"
    # Later delta updates without a command must not clobber it.
    dm.show_tool_output_lines("bash", ["collecting..."])
    tail = dm.tool_tail()
    assert tail is not None
    assert tail.command == "uv run pytest"
    assert tail.lines == ("collecting...",)

    dm.hide()
    # A fresh tool_output session starts with a clean command.
    dm.show_tool_output_lines("bash", ["x"])
    tail = dm.tool_tail()
    assert tail is not None
    assert tail.command == ""


def test_tool_output_redraw_hook_is_throttled(monkeypatch):
    dm = DisplayManager()
    calls: list[int] = []
    dm.set_redraw_hook(lambda: calls.append(1))

    clock = {"now": 100.0}
    monkeypatch.setattr(display_module.time, "monotonic", lambda: clock["now"])

    # First delta always redraws; rapid follow-ups inside the window are coalesced.
    dm.show_tool_output_lines("bash", ["a"])
    dm.show_tool_output_lines("bash", ["ab"])
    clock["now"] += _TOOL_OUTPUT_REDRAW_INTERVAL / 2
    dm.show_tool_output_lines("bash", ["abc"])
    assert len(calls) == 1

    # Past the throttle window the next delta redraws again.
    clock["now"] += _TOOL_OUTPUT_REDRAW_INTERVAL
    dm.show_tool_output_lines("bash", ["abcd"])
    assert len(calls) == 2


def test_tool_output_redraw_hook_noop_without_hook():
    dm = DisplayManager()
    # No hook registered: updating the tail must not raise.
    dm.show_tool_output_lines("bash", ["a"])
    assert dm.mode == "tool_output"


def test_turn_boundary_reset_keeps_the_redraw_hook_alive(recording_console):
    # interactive_session registers the hook ONCE against the instance live at
    # the time and never re-registers. A turn boundary that swaps the singleton
    # would leave _request_tool_redraw a silent no-op for the rest of the
    # session, dropping the tool-output tail back to ticker cadence alone.
    calls: list[int] = []
    display_module.get_display().set_redraw_hook(lambda: calls.append(1))
    before = display_module.get_display()

    display_module.reset_display_for_turn()

    after = display_module.get_display()
    assert after is before
    after.show_tool_output_lines("bash", ["a"])
    assert calls == [1]


def test_turn_boundary_reset_does_not_re_owe_a_gap_the_stream_already_paid(recording_console):
    # hide() (inside reset) commits the stream tail and prints the separating
    # blank itself, settling the debt. Carrying a tail captured BEFORE that
    # would re-owe it and the next static print would stack a second blank.
    display = display_module.get_display()
    display.feed_markdown("para one\n\npara two\n\n")
    display.flush_deferred_markdown(force=True)
    assert display.owes_transcript_gap()

    display_module.reset_display_for_turn()

    assert recording_console.export_text().endswith("\n")
    assert not display_module.get_display().owes_transcript_gap()


@pytest.mark.parametrize("compact", [True, False])
def test_tool_settles_static_text_gap_once(compact):
    dm = DisplayManager()
    dm.end_screen()

    assert dm.transcript_gap_before_tool(compact)
    assert dm.transcript_gap_before_tool(compact=True) is (not compact)


def test_turn_boundary_reset_carries_a_blank_less_marker_tail(recording_console):
    # The debt the turn marker leaves behind is the one that MUST survive.
    display_module.get_display().note_transcript_text()
    display_module.reset_display_for_turn()
    assert display_module.get_display().owes_transcript_gap()


def test_feed_markdown_holds_incomplete_block_until_hide(recording_console):
    dm = DisplayManager()
    text = "# Title\n\n- item\n\nend"
    dm.feed_markdown(text)

    assert dm._md_buffer == "- item\n\nend"
    dm.hide()
    out = recording_console.export_text()
    assert "Title" in out
    assert "item" in out
    assert "end" in out


def test_stream_status_word_rotates_after_ten_seconds(monkeypatch):
    calls = iter(["composing", "weaving"])
    # 轮换规则住在 layout.text.rotate_word（D8 单一实现）；这里只钉扎 display
    # 自己的记账：何时换词、下次换词的时刻。
    monkeypatch.setattr("austere.tui.layout.text.random.choice", lambda choices: next(calls))

    dm = DisplayManager()
    dm._reset_stream_status(100.0)

    assert dm._stream_status_label(109.9) == "composing"
    assert dm._stream_status_label(110.0) == "weaving"
    assert dm._stream_status_next_rotate == 120.0


def test_stream_status_word_avoids_the_current_one(monkeypatch):
    captured = []

    def fake_choice(choices):
        captured.extend(choices)
        return choices[0]

    monkeypatch.setattr("austere.tui.layout.text.random.choice", fake_choice)
    dm = DisplayManager()
    dm._stream_status_word = "composing"
    dm._stream_status_next_rotate = 0.0
    word = dm._stream_status_label(1.0)

    assert word in _stream_status_words()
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


def test_feed_markdown_preserves_paragraph_separator(recording_console):
    # A source paragraph boundary remains visible, independent of model style.
    dm = DisplayManager()
    dm.feed_markdown("First paragraph.\n\n")
    dm.feed_markdown("Second paragraph.\n\n")
    dm.hide()

    out = recording_console.export_text()
    lines = [line.rstrip() for line in out.splitlines()]
    first = lines.index(f"{_FIRST_MARGIN}First paragraph.")
    assert lines[first + 1] == ""
    assert lines[first + 2] == f"{_MARGIN}Second paragraph."


def test_streamed_spacing_is_independent_of_chunk_rhythm(recording_console):
    source = "第一句。\n\n第二句。\n\n## 标题\n\n- 条目一\n- 条目二\n\n结尾段落。\n"

    def render(step: int) -> str:
        dm = DisplayManager()
        for index in range(0, len(source), step):
            dm.feed_markdown(source[index : index + step])
            dm.flush_deferred_markdown(force=True)
        dm.hide()
        return recording_console.export_text(clear=True)

    assert render(3) == render(len(source))


@pytest.mark.parametrize("width", [24, 60, 100])
@pytest.mark.parametrize(
    "source",
    [
        "\n\n**小标题**\n\n这是第一段说明。\n\n\n这是第二段说明。\n\n",
        "## Heading\nParagraph with **strong** and `code`.\n\nNext paragraph.",
        "Soft\nbreak.\n\nHard  \nbreak.\n\nEnd.",
        "Intro.\n\n- one\n  - nested\n- two\n\nEnd.",
        "Intro.\n\n1. title\n\n   continuation\n\n2. next\n\nEnd.",
        "Intro.\n\n> one\n>\n> two\n\nEnd.",
        "Intro.\n\n```text\nfirst\n\nsecond\n```\n\nEnd.",
        "Intro.\n\n| A | B |\n| --- | --- |\n| one | two |\n\nEnd.",
        "Intro.\n\n---\n\nEnd.",
    ],
)
def test_streamed_paragraph_spacing_matches_static_rendering(recording_console, source, width):
    recording_console.width = width
    recording_console.print(CompactMarkdown(source))
    expected = [line.rstrip() for line in recording_console.export_text(clear=True).splitlines()]

    for step in (1, 3, len(source)):
        for flush_each in (False, True):
            dm = DisplayManager()
            for index in range(0, len(source), step):
                dm.feed_markdown(source[index : index + step])
                if flush_each:
                    dm.flush_deferred_markdown(force=True)
            dm.hide()
            lines = [line.rstrip() for line in recording_console.export_text(clear=True).splitlines()]
            # Streaming adds the assistant marker and its existing turn-end gap.
            assert lines[0].startswith(_FIRST_MARGIN)
            lines[0] = _MARGIN + lines[0][len(_FIRST_MARGIN) :]
            assert lines[-1] == ""
            assert lines[:-1] == expected, (step, flush_each)


def test_streamed_cjk_wrapping_is_independent_of_chunk_rhythm(recording_console):
    source = (
        "**austere/core/prompts/catalog.py:** 在 Communication "
        "部分新增了一条指引，确保中英文混排能够自然填满终端宽度。\n"
    )
    recording_console.width = 40

    def render(step: int) -> str:
        dm = DisplayManager()
        for index in range(0, len(source), step):
            dm.feed_markdown(source[index : index + step])
            dm.flush_deferred_markdown(force=True)
        dm.hide()
        return recording_console.export_text(clear=True)

    assert render(3) == render(len(source))


def test_feed_markdown_preserves_single_pending_blank_before_streamed_table(recording_console):
    dm = DisplayManager()
    dm.feed_markdown("Intro paragraph.\n\n")
    dm.feed_markdown("| File | Size |\n| --- | ---: |\n| quicksort | 35.7 KB |\n\nTail")
    dm.hide()

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    table_start = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌"))
    assert lines[table_start - 2] == f"{_FIRST_MARGIN}Intro paragraph."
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
    assert lines[0] == f"{_FIRST_MARGIN}Project analysis"  # no leading blank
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
    assert f"{_MARGIN} - one-shot hash" in lines
