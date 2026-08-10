from __future__ import annotations

from austere.core.runtime.event import EventKind
from austere.tui import display as v2_display
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.events import on_event_v2
from tests.helpers.tui_events import _event

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def test_compact_completed_does_not_glue_to_stream_text(recording_console):
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="compact"))
    on_event_v2(_event(EventKind.TEXT_DELTA, node_id="compact", text="summary text"))
    on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="compact"))

    out = recording_console.export_text()
    assert "summary text" not in out
    assert "compact" in out
    assert "done" in out


def test_tool_call_after_content_uses_single_blank_separator(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="confirm result:"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            name="list_directory",
            arguments={"path": "."},
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="list_directory",
            arguments={"path": "."},
            status="ok",
            text=".",
        )
    )
    on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="tools"))
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    assert "\n\n\nList" not in out
    assert f"\n{_MARGIN}\n{_MARGIN}List" in out


def test_tool_call_after_committed_paragraph_uses_single_blank_separator(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="confirm result:\n\n"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            name="list_directory",
            arguments={"path": "."},
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="list_directory",
            arguments={"path": "."},
            status="ok",
            text=".",
        )
    )
    on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="tools"))
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    assert "\n\n\nList" not in out
    assert f"\n{_MARGIN}\n{_MARGIN}List" in out


def test_compact_tool_lines_pack_in_normal_mode_too(recording_console):
    # A read-only batch commits as one compact 2b line; a following compact tool
    # line (here a non-read calculator, which seals the batch) packs against it
    # with no blank separator.
    read_args = {"file_path": "/ws/a.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=read_args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=read_args,
            status="ok",
            text="ok",
        )
    )
    calc_args = {"expression": "6*7"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="calculator", arguments=calc_args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="calculator"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="calculator",
            arguments=calc_args,
            status="ok",
            text="42",
        )
    )

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    first = next(i for i, line in enumerate(lines) if "Read 1 file" in line)
    second = next(i for i, line in enumerate(lines) if "Calculator" in line)
    assert second == first + 1  # no blank between consecutive compact tool lines


def test_tool_line_then_text_keeps_single_blank_separator(recording_console):
    args = {"file_path": "/ws/a.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=args,
            status="ok",
            text="ok",
        )
    )
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="llm"))  # flushes the batch
    on_event_v2(_event(EventKind.TEXT_DELTA, text="看完了，下面是结论。\n\n"))
    v2_display.get_display().hide()

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    tool_line = next(i for i, line in enumerate(lines) if "Read" in line)
    text_line = next(i for i, line in enumerate(lines) if "看完了" in line)
    assert lines[tool_line + 1] == ""  # exactly one blank between tool and text
    assert text_line == tool_line + 2


def test_compact_tool_line_then_block_gets_a_blank(recording_console):
    args = {"file_path": "/ws/a.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=args,
            status="ok",
            text="ok",
        )
    )
    # A bash merged block (multi-line: head + command body) follows at completion.
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            node_id="tools",
            name="bash",
            arguments={"command": "make test"},
        )
    )
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            arguments={"command": "make test"},
            status="ok",
            text="ok\n[exit code: 0]",
        )
    )

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    tool_line = next(i for i, line in enumerate(lines) if "Read" in line)
    bash_line = next(i for i, line in enumerate(lines) if "Bash" in line)
    assert lines[tool_line + 1] == ""  # breathing room before the block
    assert bash_line == tool_line + 2


def test_flush_event_stream_commits_owed_gap_before_turn_done(recording_console):
    """turn 以工具行收尾时,flush 先补欠的空行再清状态——done 标记不粘连。"""
    from austere.tui.events import flush_event_stream_v2

    on_event_v2(
        _event(
            EventKind.TOOL_DENIED,
            node_id="tools",
            name="bash",
            arguments={"command": "make"},
            text="User denied execution of tool 'bash'. Reason: user canceled tool approval",
        )
    )
    flush_event_stream_v2()

    out = recording_console.export_text()
    assert out.endswith("user canceled tool approval\n" + _MARGIN + "\n") or out.endswith(
        "user canceled tool approval\n\n"
    )
