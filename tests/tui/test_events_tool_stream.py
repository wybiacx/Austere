from __future__ import annotations

import pytest

from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.audit_events import ToolAuditEventFactory
from austere.tui import display as v2_display
from austere.tui.stream import get_event_stream_state, on_event_v2
from austere.tui.stream import tool_output as tool_output_module
from austere.tui.stream.state import _ToolOutputWindow
from tests.helpers.tui_events import _event


def test_tool_call_started_hides_display_and_defers_until_policy(recording_console):
    # A SAFE tool resolves to "allow" and flushes its held call block there;
    # write/execution tools stay held for their merged completion instead.
    on_event_v2(_event(EventKind.TEXT_DELTA, text="streaming…"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            name="calculator",
            arguments={"expression": "1+1"},
        )
    )
    assert v2_display.get_display().mode == "idle"
    # The call block waits for the authorization outcome.
    assert "Calculator" not in recording_console.export_text()
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="calculator"))
    out = recording_console.export_text()
    assert "Calculator" in out
    assert "1+1" in out


def test_task_tools_render_nothing_on_ok(recording_console):
    # Task tools surface in the pinned live task panel, so a successful call
    # leaves no trace in the transcript at all.
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            name="task_update",
            arguments={"taskId": "2", "status": "in_progress"},
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="task_update",
            arguments={"taskId": "2", "status": "in_progress"},
            status="ok",
            text="[2] 设计数据库 schema (in_progress)\ndescription: 设计字段\nblocks: ['3']",
            provider_metadata={"tasks": [{"id": "2", "status": "in_progress", "subject": "设计数据库 schema"}]},
        )
    )
    assert recording_console.export_text() == ""


def test_task_tool_errors_still_reach_the_transcript(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="task_update",
            arguments={"taskId": "99"},
            status="error",
            text="Error: unknown task id 99",
        )
    )
    out = recording_console.export_text()
    assert "TaskUpdate" in out
    assert "unknown task id 99" in out


def test_tool_call_started_prefers_display_arguments(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            name="mystery_tool",
            arguments={"file_path": "/tmp/runs/run_1/tool_outputs/bash.txt"},
            display_arguments={"file_path": "austere://tool-output/bash.txt"},
        )
    )
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="mystery_tool"))

    out = recording_console.export_text()
    assert "austere://tool-output/bash.txt" in out
    assert "/tmp/runs/run_1/tool_outputs/bash.txt" not in out


def test_tool_call_completed_is_quiet_for_read_file_ok(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="read_file",
            arguments={"file_path": "x.py"},
            status="ok",
            text="file contents",
        )
    )
    out = recording_console.export_text()
    assert "file contents" not in out


def test_tool_output_delta_renders_latest_lines(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_1",
            tool_call_id="call_1",
            stream="stdout",
            text="".join(f"line {index}\n" for index in range(1, 13)),
            sequence=1,
        )
    )

    out = recording_console.export_text()
    assert out == ""
    assert v2_display.get_display().mode == "tool_output"
    window = get_event_stream_state().tool_output_windows["invocation:invocation_1"]
    assert window.omitted == 0
    assert window.lines == [f"line {index}" for index in range(1, 13)]

    lines = recording_console.render_lines(tool_output_module._render_tool_output_window(window))
    rendered = "\n".join("".join(segment.text for segment in line) for line in lines)
    # head + ⎿ branch (omitted notice + 4 output lines); no blank line, no │ rail.
    # The omitted notice is extra chrome, not one of the 4 body lines: the head
    # promises "latest 4 lines" and exactly 4 output lines are shown. The notice
    # carries the exact count now (D19) — 12 buffered lines, 4 on screen.
    assert len(lines) == 6
    assert "Bash · output · latest 4 lines" in rendered
    assert "⎿ … 8 earlier lines omitted" in rendered
    assert "│" not in rendered
    assert "line 8" not in rendered
    assert "line 9" in rendered
    assert "line 12" in rendered


def test_tool_output_window_branch_is_indented_and_unfilled(recording_console):
    # The window's branch takes the block constructor's OTHER indent route:
    # shifted two cells under the command column, and NOT padded out to the
    # right edge (the box redraws in the live region, where filling would
    # repaint empty cells). Neither end shows up in a substring assertion, and
    # both are values the 8B pass has to settle — so they are asserted on the
    # wiring, not only on the constructor.
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_1",
            tool_call_id="call_1",
            stream="stdout",
            text="short\n",
            sequence=1,
        )
    )
    window = get_event_stream_state().tool_output_windows["invocation:invocation_1"]

    lines = recording_console.render_lines(tool_output_module._render_tool_output_window(window), pad=False)
    rows = ["".join(segment.text for segment in line) for line in lines]
    assert rows[1].startswith("  ⎿ ")
    assert not any(row.endswith(" ") for row in rows)


def test_tool_output_delta_marks_stderr(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_1",
            stream="stderr",
            text="warning\n",
            sequence=1,
        )
    )

    out = recording_console.export_text()
    assert out == ""
    window = get_event_stream_state().tool_output_windows["invocation:invocation_1"]
    assert window.lines == ["warning"]


@pytest.mark.parametrize("omitted_lines,counted", [(7, 7), (0, 1)])
def test_tool_output_delta_counts_lines_the_producer_dropped(recording_console, omitted_lines, counted):
    def delta(text, **extra):
        on_event_v2(
            _event(
                EventKind.TOOL_OUTPUT_DELTA,
                node_id="tools",
                name="bash",
                invocation_id="invocation_1",
                stream="stdout",
                text=text,
                sequence=1,
                **extra,
            )
        )

    delta("head\npartial")
    delta("tail 1\ntail 2\n", omitted_chars=500, omitted_lines=omitted_lines)

    window = get_event_stream_state().tool_output_windows["invocation:invocation_1"]
    # The unterminated line cannot continue across the gap, so it is closed.
    assert window.lines == ["head", "partial", "tail 1", "tail 2"]
    assert window.pending_text == ""
    assert window.omitted == counted


@pytest.mark.parametrize("name,label", [("bash", "Bash"), ("run_bash", "RunBash"), ("shell", "Shell")])
@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("status,exit_code", [("ok", 0), ("error", 1)])
def test_execution_duration_reaches_tui_from_completed_event(
    recording_console, name, label, streamed, status, exit_code
):
    invocation = ToolInvocation(
        tool_name=name,
        arguments={"command": "test-command", "explanation": "check", "timeout": 300},
        run_id="duration",
        node_id="tools",
        tool_call_id="duration-call",
    )
    factory = ToolAuditEventFactory(lambda _name, arguments: arguments)
    result = ToolResult(status=status, text=f"done\n[exit code: {exit_code}]", duration_ms=912)
    completed = factory.completed(invocation, result, invocation_id="duration-invocation")
    if streamed:
        on_event_v2(
            _event(
                EventKind.TOOL_OUTPUT_DELTA,
                name=name,
                invocation_id="duration-invocation",
                tool_call_id="duration-call",
                stream="stdout",
                text="done\n",
                sequence=1,
            )
        )
    on_event_v2(_event(EventKind.TOOL_CALL_COMPLETED, **completed.payload))
    out = recording_console.export_text()
    failure = " · error" if status == "error" else ""
    assert f"{label} · check{failure} · exit {exit_code} · 912ms" in out
    assert out.count("912ms") == 1
    assert "timeout=" not in out
    assert out.count("done") == 1


@pytest.mark.parametrize("duration", [None, 0, -1])
def test_execution_without_positive_duration_does_not_invent_one(recording_console, duration):
    payload = dict(
        name="bash",
        arguments={"command": "true", "timeout": 300},
        status="ok",
        text="[exit code: 0]",
    )
    if duration is not None:
        payload["duration_ms"] = duration
    on_event_v2(_event(EventKind.TOOL_CALL_COMPLETED, **payload))
    assert recording_console.export_text().strip().splitlines()[0] == "● Bash · exit 0"


def test_streamed_tool_completion_does_not_repeat_full_output(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_1",
            tool_call_id="call_1",
            stream="stdout",
            text="hello\n",
            sequence=1,
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            invocation_id="invocation_1",
            tool_call_id="call_1",
            arguments={"command": "echo hello"},
            status="ok",
            text="hello\n[exit code: 0]",
            duration_ms=12,
        )
    )

    out = recording_console.export_text()
    # The completion is ONE merged block: exit + duration on the command head,
    # command above the streamed tail, no separate `Bash · output` neighbor.
    assert "Bash · exit 0 · 12ms" in out
    assert "echo hello" in out
    assert "⎿ hello" in out
    assert "│" not in out
    assert "Bash · output" not in out
    assert "latest 10 lines" not in out
    assert out.count("Bash") == 1
    # Command and streamed tail each show once (the command contains "hello" too).
    assert out.count("hello") == 2
    assert "invocation:invocation_1" not in get_event_stream_state().tool_output_windows


def test_streamed_tool_completion_failure_stays_loud_in_merged_head(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_2",
            tool_call_id="call_2",
            stream="stdout",
            text="boom\n",
            sequence=1,
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            invocation_id="invocation_2",
            tool_call_id="call_2",
            arguments={"command": "false"},
            status="ok",
            text="boom\n[exit code: 1]",
            duration_ms=5,
        )
    )
    out = recording_console.export_text()
    # A non-zero exit folded into the merged head reads as "error", never "ok".
    assert "Bash · error · exit 1 · 5ms" in out
    assert "false" in out
    assert "⎿ boom" in out
    assert "│" not in out
    assert out.count("Bash") == 1


def test_tool_output_rendered_box_caps_wrapped_visual_lines(recording_console):
    window = _ToolOutputWindow(name="bash", lines=["x" * 1000])

    lines = recording_console.render_lines(tool_output_module._render_tool_output_window(window))
    rendered = "\n".join("".join(segment.text for segment in line) for line in lines)

    # head + 4 wrapped body lines = 5 (no blank, no │). One 1000-char source
    # line cannot blow the box open — the budget counts VISUAL lines (D18).
    # No footer: the line IS on screen, just cropped, and the … at the cut says
    # so. The footer counts lines with nothing on screen, which is the shared
    # clamp's rule now rather than the window's own "anything was cut" verdict.
    assert len(lines) == 5
    assert "Bash · output" in rendered
    assert "latest 4 lines" not in rendered
    assert "omitted" not in rendered
    assert "⎿ …" in rendered
    assert "│" not in rendered


def test_tool_output_window_keeps_the_streams_own_line_boundaries(recording_console):
    # The buffer's line ends are the ones the stream drew (\n only), while
    # `str.splitlines` also breaks on \f: re-splitting would cut "two\fthree"
    # in two, push "two" off the 4-line tail window, and report 2 omitted lines
    # where the buffer only ever dropped 1.
    window = _ToolOutputWindow(
        name="bash",
        lines=[line for line in ("one", "two\fthree", "four", "five", "six")],
    )

    lines = recording_console.render_lines(tool_output_module._render_tool_output_window(window))
    rendered = "\n".join("".join(segment.text for segment in line) for line in lines)

    assert "… 1 earlier line omitted" in rendered
    assert "two" in rendered
    assert "one" not in rendered


def test_tool_output_rendering_reads_from_tail(recording_console, monkeypatch):
    window = _ToolOutputWindow(
        name="bash",
        lines=[f"line {index}" for index in range(500)],
    )
    original_render_lines = recording_console.render_lines
    calls = 0

    def counted_render_lines(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original_render_lines(*args, **kwargs)

    monkeypatch.setattr(recording_console, "render_lines", counted_render_lines)

    recording_console.render_lines(tool_output_module._render_tool_output_window(window))

    assert calls < 20


def test_tool_output_delta_updates_live_without_scrollback_blocks(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_1",
            stream="stdout",
            text="one\n",
            sequence=1,
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash",
            invocation_id="invocation_1",
            stream="stdout",
            text="two\n",
            sequence=2,
        )
    )

    assert recording_console.export_text() == ""
    assert v2_display.get_display().mode == "tool_output"
    window = get_event_stream_state().tool_output_windows["invocation:invocation_1"]
    assert window.lines == ["one", "two"]
