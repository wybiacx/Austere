from __future__ import annotations

import pytest

from austere.core.runtime.event import Event, EventKind
from austere.tui import display as v2_display
from austere.tui.stream import on_event_v2, reset_event_stream_v2
from tests.helpers.tui_events import _event


def test_text_delta_feeds_display(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="hello"))
    dm = v2_display.get_display()
    assert dm._md_buffer == "hello"
    assert dm.mode == "streaming"


def test_compact_text_delta_is_hidden(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, node_id="compact", text="abc"))
    dm = v2_display.get_display()
    assert dm.mode == "idle"
    assert dm._md_buffer == ""
    assert "abc" not in recording_console.export_text()


def test_thinking_delta_switches_to_thinking_mode(recording_console):
    on_event_v2(_event(EventKind.THINKING_DELTA, text="reasoning"))
    assert v2_display.get_display().mode == "thinking"


def test_thinking_delta_does_not_print_reasoning_text(recording_console):
    on_event_v2(_event(EventKind.THINKING_DELTA, text="secret reasoning"))
    assert v2_display.get_display().mode == "thinking"
    assert "secret reasoning" not in recording_console.export_text()


def test_node_started_silent_for_non_compact(recording_console):
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="llm"))
    assert recording_console.export_text() == ""


def test_node_started_renders_for_compact(recording_console):
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="compact"))
    out = recording_console.export_text()
    assert "compact" in out
    assert "summarizing" in out


def test_node_failed_renders_error(recording_console):
    on_event_v2(_event(EventKind.NODE_FAILED, node_id="tools", error="boom"))
    from rich.text import Text

    from austere.tui.theme import PALETTE

    text = Text.from_ansi(recording_console.export_text(styles=True))
    assert "tools" in text.plain
    assert "failed" in text.plain
    assert "boom" in text.plain
    assert text.get_style_at_offset(recording_console, text.plain.index("boom")).color.name == "default"
    assert text.get_style_at_offset(recording_console, text.plain.index("failed")).color.name == PALETTE["danger"]
    assert text.get_style_at_offset(recording_console, text.plain.index("tools")).color.name == PALETTE["tool_text"]


def test_llm_retrying_renders_network_retry_notice(recording_console):
    on_event_v2(
        _event(
            EventKind.LLM_RETRYING,
            attempt=1,
            max_retries=2,
            next_attempt=2,
            delay_seconds=1.0,
            error_type="SSLError",
            phase="stream_setup_or_pre_delta",
        )
    )

    out = recording_console.export_text()
    assert "llm" in out
    assert "retry" in out
    assert "network unstable" in out
    assert "SSLError" in out


def test_llm_retrying_mid_stream_discards_pending_tail_and_renders_notice(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="pending tail"))
    on_event_v2(
        _event(
            EventKind.LLM_RETRYING,
            attempt=3,
            max_retries=9,
            next_attempt=4,
            delay_seconds=5.0,
            error_type="LLMProviderStreamError",
            phase="mid_stream_after_delta",
        )
    )

    out = recording_console.export_text()
    assert "stream failed mid-response" in out
    assert "restarting in 5s" in out
    # Nothing reached scrollback, so the notice must not blame text above.
    assert "discarded attempt" not in out
    dm = v2_display.get_display()
    assert dm.mode == "idle"
    assert dm._md_buffer == ""
    # The unflushed tail is dropped, not committed to scrollback as if final.
    assert "pending tail" not in out


def test_llm_retrying_mid_stream_owns_up_to_flushed_scrollback_text(recording_console):
    # Two structural paragraphs: the first becomes committable, and a forced
    # ticker flush lands it in scrollback before the failure arrives.
    # export_text() clears the recording buffer, so capture in two segments.
    on_event_v2(_event(EventKind.TEXT_DELTA, text="Intro paragraph.\n\nSecond paragraph tail"))
    v2_display.get_display().flush_deferred_markdown(force=True)
    before_retry = recording_console.export_text()
    assert "Intro paragraph." in before_retry

    on_event_v2(
        _event(
            EventKind.LLM_RETRYING,
            attempt=1,
            max_retries=9,
            next_attempt=2,
            delay_seconds=5.0,
            error_type="LLMProviderStreamError",
            phase="mid_stream_after_delta",
        )
    )

    # Normalize whitespace: the notice line wraps at the console width.
    after_retry = " ".join(recording_console.export_text().split())
    # Scrollback text is irrevocable: nothing gets unprinted, and the notice
    # says whose text it is instead of claiming a full discard.
    assert "text above is from a discarded attempt" in after_retry
    assert "restarting in 5s" in after_retry
    # The unflushed tail was still dropped.
    assert "Second paragraph tail" not in before_retry + after_retry


def test_llm_stream_interrupted_renders_notice(recording_console):
    on_event_v2(
        _event(
            EventKind.LLM_STREAM_INTERRUPTED,
            partial=True,
            reason="peer closed connection",
            message="[Assistant response interrupted because the model stream closed before completion.]",
        )
    )

    out = recording_console.export_text()
    assert "llm" in out
    assert "interrupted" in out
    assert "model stream closed before" in out


def test_content_event_is_silent(recording_console):
    """CONTENT is intentionally NOT dispatched — TEXT_DELTA already rendered it."""
    on_event_v2(_event(EventKind.TEXT_DELTA, text="hello"))
    on_event_v2(_event(EventKind.CONTENT, text="hello"))
    v2_display.get_display().hide()
    out = recording_console.export_text()
    assert out.count("hello") <= 1


def test_run_completed_hides_display(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="streaming…"))
    on_event_v2(_event(EventKind.RUN_COMPLETED, node_id=""))
    assert v2_display.get_display().mode == "idle"


def test_run_paused_hides_display(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="streaming…"))
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="human"))
    assert v2_display.get_display().mode == "idle"


def test_turn_finished_renders_ok_marker(recording_console):
    from austere.tui.stream.turn import _done_words

    event = Event(
        run_id="run-1",
        step_id="",
        node_id="",
        kind=EventKind.TURN_FINISHED,
        payload={"duration_ms": 87000, "outcome": "ok"},
    )
    on_event_v2(event)
    out = recording_console.export_text()
    assert any(f"✓ {word}" in out for word in _done_words())
    assert "1m 27s" in out


@pytest.mark.parametrize("outcome", ["stopped", "canceled", "error"])
def test_turn_finished_renders_non_ok_marker(recording_console, outcome):
    event = Event(
        run_id="run-1",
        step_id="",
        node_id="",
        kind=EventKind.TURN_FINISHED,
        payload={"duration_ms": 5000, "outcome": outcome},
    )
    on_event_v2(event)
    out = recording_console.export_text()
    assert f"✕ {outcome}" in out
    assert "5s" in out


def test_turn_finished_hides_streaming_display(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="streaming…"))
    on_event_v2(
        Event(
            run_id="run-1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 0, "outcome": "ok"},
        )
    )
    assert v2_display.get_display().mode == "idle"


def test_reset_event_stream_clears_display(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="partial"))
    reset_event_stream_v2()
    dm = v2_display.get_display()
    assert dm.mode == "idle"
    assert dm._md_buffer == ""


def test_flush_event_stream_safe_on_fresh_import():
    """模块级状态必须完整初始化——autouse 的 reset 夹具会掩盖缺失的全局名。"""
    import subprocess
    import sys

    subprocess.run(
        [sys.executable, "-c", "from austere.tui.stream import flush_event_stream_v2; flush_event_stream_v2()"],
        check=True,
        capture_output=True,
    )
