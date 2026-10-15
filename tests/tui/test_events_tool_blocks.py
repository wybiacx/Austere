from __future__ import annotations

from austere.core.runtime.event import EventKind
from austere.tui.stream import get_event_stream_state, on_event_v2
from tests.helpers.tui_events import _event


def _stream_then_complete_bash(command: str, streamed: str, text: str) -> None:
    """Drive a full streamed bash call: deltas while running, then completion."""
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_9",
            tool_call_id="call_9",
            stream="stdout",
            text=streamed,
            sequence=1,
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            invocation_id="invocation_9",
            tool_call_id="call_9",
            arguments={"command": command},
            status="ok",
            text=text,
        )
    )


def test_streamed_completion_commits_the_output_head_not_the_streamed_tail(recording_console):
    # The live window tails the output while the command runs, but the
    # committed block folds from the END — it keeps the first lines and reports
    # the rest in a footer below them. The window is dropped, not rendered.
    body = "\n".join(f"line {index}" for index in range(20))
    _stream_then_complete_bash("make test", f"{body}\n", f"{body}\n[exit code: 0]")

    out = recording_console.export_text()
    assert "line 0" in out
    assert "line 19" not in out
    assert "16 more lines" in out
    assert out.index("line 3") < out.index("16 more lines")
    # Still ONE merged block, and the window did not leak.
    assert out.count("Bash") == 1
    assert "Bash · output" not in out
    assert "invocation:invocation_9" not in get_event_stream_state().tool_output_windows


def test_streamed_completion_of_a_failure_commits_the_diagnosis(recording_console):
    # The whole point of the tail direction: a red block must carry the reason.
    # _format_output puts stderr last, so the diagnosis is structurally at the
    # end — folding from the head would commit nothing but the banner.
    body = "\n".join(
        ["=== test session starts ===", "platform darwin", *[f"tests/foo_{i}.py ." for i in range(20)]]
        + ["E   AssertionError: expected 4 got 5", "[stderr]", "RuntimeError: teardown exploded"]
    )
    _stream_then_complete_bash("uv run pytest", f"{body}\n", f"{body}\n[exit code: 1]")

    out = recording_console.export_text()
    assert "Bash · error · exit 1" in out
    assert "RuntimeError: teardown exploded" in out
    assert "=== test session starts ===" not in out
    assert out.index("21 earlier lines omitted") < out.index("RuntimeError")


def test_streamed_completion_clamps_a_single_long_line_to_the_visual_budget(recording_console):
    # Mirrors test_tool_output_rendered_box_caps_wrapped_visual_lines for the
    # committed path: one 1000-char line must not blow the block open.
    recording_console.width = 40
    long_line = "x" * 1000
    _stream_then_complete_bash("curl api", f"{long_line}\n", f"{long_line}\n[exit code: 0]")

    out = recording_console.export_text()
    # head + command + 4 wrapped body lines.
    assert len([line for line in out.splitlines() if line.strip()]) == 6
    assert "…" in out


def test_enter_plan_mode_commits_one_block(recording_console):

    args = {"task": "重构 TUI 渲染层"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="enter_plan_mode", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="enter_plan_mode",
            arguments=args,
            status="ok",
            text="Entered plan mode.",
        )
    )
    out = recording_console.export_text(clear=False)
    assert out.count("EnterPlanMode") == 1


def test_repeated_enter_plan_mode_displays_current_mode_without_new_task(recording_console):

    args = {"task": "Replace the current task"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="enter_plan_mode", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="enter_plan_mode",
            arguments=args,
            status="ok",
            text="Already in plan mode. Continue the current plan.",
            display_metadata={"plan_entry": "already_active"},
        )
    )

    out = recording_console.export_text(clear=False)
    assert out.count("EnterPlanMode") == 1
    assert "already in plan mode; continue the current plan" in out
    assert "Replace the current task" not in out


def test_web_search_commits_one_block(recording_console):

    args = {"query": "latest news", "max_results": 10}
    text = "[Answer]\nX.\n\n[Results]\n1. First\n   URL: https://example.com/1"
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="web_search", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED, node_id="tools", name="web_search", arguments=args, status="ok", text=text
        )
    )
    out = recording_console.export_text(clear=False)
    assert out.count("WebSearch") == 1


def test_web_search_shows_and_clears_live_shimmer(recording_console):
    import austere.tui.display as v2_display

    args = {"query": "latest news"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="web_search", arguments=args))
    view = v2_display.get_display().web_activity_view()
    assert view is not None
    assert view.label == 'Searching · "latest news"'

    on_event_v2(
        _event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name="web_search", arguments=args, status="ok", text="")
    )
    assert v2_display.get_display().web_activity_view() is None


def test_web_fetch_live_shimmer_shows_domain(recording_console):
    import austere.tui.display as v2_display

    args = {"url": "https://www.example.com/docs/page"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="web_fetch", arguments=args))
    assert v2_display.get_display().web_activity_view().label == "Fetching · www.example.com"
    on_event_v2(_event(EventKind.TOOL_DENIED, node_id="tools", name="web_fetch", arguments=args, reason="denied"))
    assert v2_display.get_display().web_activity_view() is None


def test_web_fetch_with_a_malformed_url_still_starts_its_shimmer(recording_console):
    # `urlparse` raises on `https://[broken`; naming an in-flight call must
    # not be what takes the event stream down, live or in a replay.
    import austere.tui.display as v2_display

    args = {"url": "https://[broken"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="web_fetch", arguments=args))
    assert v2_display.get_display().web_activity_view().label == "Fetching · https://[broken"


def test_web_fetch_live_shimmer_shows_question(recording_console):
    import austere.tui.display as v2_display

    args = {"url": "https://example.com/docs", "query": "Which conditions apply?"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="web_fetch", arguments=args))
    assert v2_display.get_display().web_activity_view().label == 'Fetching · example.com · "Which conditions apply?"'
    on_event_v2(_event(EventKind.TOOL_DENIED, node_id="tools", name="web_fetch", arguments=args, reason="denied"))
    assert v2_display.get_display().web_activity_view() is None
