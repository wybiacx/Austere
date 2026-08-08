"""v2 event dispatch — typed Event → DisplayManager + Console."""

from __future__ import annotations

import pytest

from austere.core.runtime.event import Event, EventKind
from austere.tui import display as v2_display
from austere.tui import events as events_module
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.events import on_event_v2, reset_event_stream_v2, suppress_next_write_result_detail

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def _event(kind: EventKind, *, node_id: str = "llm", **payload) -> Event:
    return Event(run_id="run-1", step_id="step-1", node_id=node_id, kind=kind, payload=payload)


# update_file result text is diff-less now; the diff rides the completed event
# as result.display_diff, which is what the renderer shows on the unsuppressed
# (auto-approved / replay) path.
_UPDATE_SUMMARY = "Successfully updated x.py: 3 -> 3 chars"
_UPDATE_DIFF = "--- x.py (before)\n+++ x.py (after)\n@@ -1 +1 @@\n-old\n+new"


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


def test_compact_completed_does_not_glue_to_stream_text(recording_console):
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="compact"))
    on_event_v2(_event(EventKind.TEXT_DELTA, node_id="compact", text="summary text"))
    on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="compact"))

    out = recording_console.export_text()
    assert "summary text" not in out
    assert "compact" in out
    assert "done" in out


def test_thinking_delta_switches_to_thinking_mode(recording_console):
    on_event_v2(_event(EventKind.THINKING_DELTA, text="reasoning"))
    assert v2_display.get_display().mode == "thinking"


def test_thinking_delta_does_not_print_reasoning_text(recording_console):
    on_event_v2(_event(EventKind.THINKING_DELTA, text="secret reasoning"))
    assert v2_display.get_display().mode == "thinking"
    assert "secret reasoning" not in recording_console.export_text()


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
    window = events_module._tool_output_windows["invocation:invocation_1"]
    assert window.omitted == 0
    assert [line for _stream, line in window.lines] == [f"line {index}" for index in range(1, 13)]

    lines = recording_console.render_lines(events_module._render_tool_output_window(window))
    rendered = "\n".join("".join(segment.text for segment in line) for line in lines)
    # head + ⎿ branch (omitted notice + 4 output lines); no blank line, no │ rail.
    # The omitted notice is extra chrome, not one of the 4 body lines: the head
    # promises "latest 4 lines" and exactly 4 output lines are shown.
    assert len(lines) == 6
    assert "Bash · output · latest 4 lines" in rendered
    assert "⎿ ... earlier output omitted" in rendered
    assert "│" not in rendered
    assert "line 8" not in rendered
    assert "line 9" in rendered
    assert "line 12" in rendered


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
    window = events_module._tool_output_windows["invocation:invocation_1"]
    assert window.lines == [("stderr", "warning")]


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
    assert "invocation:invocation_1" not in events_module._tool_output_windows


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


def _bullet_triplet(console):
    for seg in console._record_buffer:
        if seg.text.strip() == "●" and seg.style is not None and seg.style.color is not None:
            return seg.style.color.triplet
    return None


def _complete_bash(command: str, text: str) -> None:
    args = {"command": command}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name="bash", arguments=args, status="ok", text=text)
    )


def test_bash_success_renders_green_bullet(recording_console):
    from austere.tui.theme import PALETTE

    _complete_bash("make", "done\n[exit code: 0]")
    triplet = _bullet_triplet(recording_console)
    # A successful command commits a green ● in the far-left gutter of the head.
    assert triplet is not None
    assert triplet.hex == PALETTE["success"]


def test_bash_failure_renders_red_bullet(recording_console):
    from austere.tui.theme import PALETTE

    _complete_bash("false", "boom\n[exit code: 1]")
    triplet = _bullet_triplet(recording_console)
    # A non-zero exit commits a red ● — the exit signal is scannable at a glance.
    assert triplet is not None
    assert triplet.hex == PALETTE["danger"]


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
    assert "16 more line(s)" in out
    assert out.index("line 3") < out.index("16 more line(s)")
    # Still ONE merged block, and the window did not leak.
    assert out.count("Bash") == 1
    assert "Bash · output" not in out
    assert "invocation:invocation_9" not in events_module._tool_output_windows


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
    assert out.index("21 earlier line(s) omitted") < out.index("RuntimeError")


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


def test_enter_plan_mode_commits_one_block_with_green_bullet(recording_console):
    from austere.tui.theme import PALETTE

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
    # Single merged block: `● EnterPlanMode` head + the task under a ⎿ branch —
    # the call block is suppressed and the old `▎ … entering plan mode` marker is
    # gone.
    assert out.count("EnterPlanMode") == 1
    assert "⎿ 重构 TUI 渲染层" in out
    assert "entering plan mode" not in out
    assert _bullet_triplet(recording_console).hex == PALETTE["success"]


def test_web_search_commits_one_block_with_green_bullet(recording_console):
    from austere.tui.theme import PALETTE

    args = {"query": "latest news", "max_results": 10}
    text = "[Answer]\nX.\n\n[Results]\n1. First\n   URL: https://example.com/1"
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="web_search", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED, node_id="tools", name="web_search", arguments=args, status="ok", text=text
        )
    )
    out = recording_console.export_text(clear=False)
    # Single merged block: query in the head, green ● bullet, ⎿ output, no │.
    assert out.count("WebSearch") == 1
    assert 'WebSearch · "latest news"' in out
    assert "⎿" in out
    assert "│" not in out
    assert _bullet_triplet(recording_console).hex == PALETTE["success"]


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


def test_tool_invocation_unknown_names_target_file(recording_console):
    # A crashed auto-approved write drops its call block; the unknown-after-crash
    # line must still name which file may be partially written.
    on_event_v2(
        _event(
            EventKind.TOOL_INVOCATION_UNKNOWN,
            node_id="tools",
            name="write_file",
            arguments={"file_path": "/ws/important.py", "content": "x" * 999},
            risk="writes_fs",
            reason="tool may have executed, but the result was not persisted before the crash",
        )
    )
    out = recording_console.export_text()
    assert "Write · /ws/important.py · unknown after crash · writes_fs" in out
    assert "retried" in out
    # The full content is not dumped into the audit line.
    assert "xxxx" not in out


def test_tool_invocation_unknown_names_command_for_shell(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_INVOCATION_UNKNOWN,
            node_id="tools",
            name="bash",
            arguments={"command": "rm -rf build && make"},
            risk="runs_code",
            reason="tool may have executed, but the result was not persisted before the crash",
        )
    )
    out = recording_console.export_text()
    assert "Bash · rm -rf build && make · unknown after crash · runs_code" in out


def test_tool_invocation_unknown_without_arguments_stays_bare(recording_console):
    # Legacy events with no arguments still render (no identifier segment).
    on_event_v2(
        _event(
            EventKind.TOOL_INVOCATION_UNKNOWN,
            node_id="tools",
            name="write_file",
            risk="writes_fs",
            reason="tool result is unknown",
        )
    )
    out = recording_console.export_text()
    assert "Write · unknown after crash · writes_fs" in out


def test_tool_output_rendered_box_caps_wrapped_visual_lines(recording_console):
    window = events_module._ToolOutputWindow(name="bash", lines=[("stdout", "x" * 1000)])

    lines = recording_console.render_lines(events_module._render_tool_output_window(window))
    rendered = "\n".join("".join(segment.text for segment in line) for line in lines)

    # head + ⎿ omitted notice + 4 wrapped body lines = 6 total (no blank, no │).
    assert len(lines) == 6
    assert "Bash · output · latest 4 lines" in rendered
    assert "⎿ ... earlier output omitted" in rendered
    assert "│" not in rendered


def test_tool_output_rendering_reads_from_tail(recording_console, monkeypatch):
    window = events_module._ToolOutputWindow(
        name="bash",
        lines=[("stdout", f"line {index}") for index in range(500)],
    )
    original_render_lines = recording_console.render_lines
    calls = 0

    def counted_render_lines(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original_render_lines(*args, **kwargs)

    monkeypatch.setattr(recording_console, "render_lines", counted_render_lines)

    recording_console.render_lines(events_module._render_tool_output_window(window))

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
    window = events_module._tool_output_windows["invocation:invocation_1"]
    assert window.lines == [("stdout", "one"), ("stdout", "two")]


def test_read_only_tool_batch_is_summarized_as_2b(recording_console):
    calls = [
        ("list_directory", {"path": "/Users/me/project", "depth": 3}, "."),
        ("read_file", {"file_path": "/Users/me/project/benchmark.cpp"}, "bench"),
        ("read_file", {"file_path": "/Users/me/project/mergesort.cpp"}, "merge"),
        ("read_file", {"file_path": "/Users/me/project/quicksort_benchmark.cpp"}, "quick"),
        ("read_file", {"file_path": "/Users/me/project/shuffle_benchmark.cpp"}, "shuffle"),
    ]
    for name, arguments, text in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # Committed scroll line is the "2b" tally — one chip per tool type in
    # first-appearance order with the operand noun, no path/file detail (that
    # lived only in the live overlay while the batch ran).
    assert "Listed 1 dir · Read 4 files" in out
    assert "benchmark.cpp" not in out
    assert "/Users/me/project" not in out
    assert "read-only" not in out  # no header line
    assert "├─" not in out and "└─" not in out
    assert "│" not in out


def test_single_read_only_call_uses_same_2b_line(recording_console):
    """紧凑观感不依赖模型的调用节奏:单次调用也走同样的 2b 语法 `Search 1`。"""
    args = {"path": "austere/tui", "pattern": "safety_review"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="rg", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="rg",
            arguments=args,
            status="ok",
            text="match",
        )
    )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    assert "Searched 1 pattern" in out
    assert "safety_review" not in out  # pattern detail stays out of scroll
    assert "│" not in out


def test_thinking_delta_does_not_seal_read_only_batch(recording_console):
    """隐形推理不封口:两次读之间只夹 thinking,应合并成一条 2b,由后续真实事件封口。"""
    for path in ("/repo/a.py", "/repo/b.py"):
        args = {"file_path": path}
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
        on_event_v2(_event(EventKind.THINKING_DELTA, text="pondering"))
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # One merged line for both reads — not two separate `Read 1` lines.
    assert "Read 2 files" in out
    assert out.count("Read ") == 1


def test_node_boundaries_do_not_seal_read_only_batch(recording_console):
    """Two read-only tools in SEPARATE ReAct rounds (llm→tools boundaries
    between) must fold into one 2b line, not commit once per round. With
    per-subcommand git labels this is one line carrying both chips, not two."""
    for name in ("git_diff", "git_status"):
        on_event_v2(_event(EventKind.NODE_STARTED, node_id="llm"))
        on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="llm"))
        on_event_v2(_event(EventKind.NODE_STARTED, node_id="tools"))
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments={}))
        on_event_v2(
            _event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name=name, arguments={}, status="ok", text="ok")
        )
        on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="tools"))
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    git_lines = [line for line in out.splitlines() if "Git" in line]
    assert len(git_lines) == 1
    assert "Ran GitDiff 1 command" in git_lines[0]
    assert "Ran GitStatus 1 command" in git_lines[0]


def test_read_only_current_line_prefers_display_arguments():
    # The live overlay's detail line prefers display_arguments (e.g. an
    # austere:// resource URI) over the raw on-disk path.
    entry = events_module._ReadOnlyToolCall(
        name="read_file",
        arguments={"file_path": "/tmp/runs/run_1/tool_outputs/bash-output.txt"},
        display_arguments={"file_path": "austere://tool-output/bash-output.txt"},
    )
    line = events_module._read_only_current_line(entry)
    assert "austere://tool-output/" in line
    assert "bash-output.txt" in line
    assert "/tmp/runs/run_1/tool_outputs" not in line


def test_read_only_start_sets_live_overlay_and_seal_clears_it(recording_console):
    from austere.tui.display import get_display

    args = {"file_path": "/repo/x.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    on_event_v2(
        _event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name="read_file", arguments=args, status="ok", text="ok")
    )

    # Overlay is set on the read and survives its (hide()-calling) completion.
    view = get_display().read_batch_view()
    assert view is not None
    assert view.summary == (("Read", 1),)
    assert len(view.recent) == 1
    assert "x.py" in view.recent[0]
    assert view.overflow == 0

    # Sealing the batch (here: turn end) drops the overlay.
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))
    assert get_display().read_batch_view() is None


def test_read_batch_overlay_shows_latest_two_ops_and_overflow(recording_console):
    from austere.tui.display import get_display

    for i in range(5):
        args = {"file_path": f"/f{i}.py"}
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

    view = get_display().read_batch_view()
    assert view is not None
    assert view.summary == (("Read", 5),)
    # Only the latest two ops in detail, oldest→newest.
    assert len(view.recent) == 2
    assert "f3.py" in view.recent[0]
    assert "f4.py" in view.recent[1]
    # The 3 earlier ops are folded into the tally, surfaced as "+3 more".
    assert view.overflow == 3


def test_failed_lone_read_clears_live_overlay(recording_console):
    """A failed read is the only entry: it pops itself, then flushes an already
    empty batch. The overlay must still clear — not linger after the error."""
    from austere.tui.display import get_display

    args = {"file_path": "/missing.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    assert get_display().read_batch_view() is not None
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=args,
            status="error",
            text="no such file",
        )
    )

    assert get_display().read_batch_view() is None
    assert "no such file" in recording_console.export_text()


def test_denied_lone_read_clears_live_overlay(recording_console):
    from austere.tui.display import get_display

    args = {"file_path": "/secret.txt"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    assert get_display().read_batch_view() is not None
    on_event_v2(
        _event(EventKind.TOOL_DENIED, node_id="tools", name="read_file", arguments=args, reason="policy denied")
    )

    assert get_display().read_batch_view() is None


def test_read_only_tool_error_flushes_prior_batch_and_renders_error(recording_console):
    ok_calls = [
        ("read_file", {"file_path": "/repo/a.py"}, "a"),
        ("read_file", {"file_path": "/repo/b.py"}, "b"),
    ]
    for name, arguments, text in ok_calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    failed_args = {"file_path": "/repo/missing.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=failed_args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=failed_args,
            status="error",
            text="no such file",
        )
    )

    out = recording_console.export_text()
    # Prior ok reads commit as a 2b tally (no filenames); the failed read still
    # renders its own detailed call + error block.
    assert "Read 2" in out
    assert "a.py" not in out
    assert "missing.py" in out
    assert "no such file" in out


def test_non_read_only_tool_start_flushes_pending_read_only_batch(recording_console):
    for path in ("/repo/a.py", "/repo/b.py"):
        args = {"path": path}
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name="read_file",
                arguments=args,
                status="ok",
                text=path,
            )
        )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            node_id="tools",
            name="calculator",
            arguments={"expression": "6*7"},
        )
    )
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="calculator"))

    out = recording_console.export_text()
    batch_line = "Read 2"
    assert batch_line in out
    assert out.index(batch_line) < out.index("Calculator · 6*7")


def test_read_only_tool_batch_tallies_mixed_tool_types(recording_console):
    calls = [
        ("grep", {"path": "src", "pattern": "TODO"}, "src/app.py:1:TODO"),
        ("find_files", {"path": "tests", "include": "*.py"}, "tests/test_app.py"),
        ("list_directory", {"path": "doc"}, "doc/README.md"),
        ("file_info", {"file_path": "src/app.py"}, "info"),
        ("file_info", {"file_path": "src/config.py"}, "info"),
    ]
    for name, arguments, text in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # One chip per tool type, first-appearance order; grep→Search, file_info→FileInfo.
    assert "Searched 1 pattern · Found 1 glob · Listed 1 dir · Inspected 2 files" in out
    assert "TODO" not in out
    assert "app.py" not in out


def test_read_only_git_batch_keeps_subcommand_labels(recording_console):
    calls = [
        ("git_status", {}, "clean"),
        ("git_log", {"max_count": 5}, "log"),
        ("git_diff", {"staged": True}, "diff"),
    ]
    for name, arguments, text in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # Each git subcommand keeps its own chip (first-appearance order), counted as
    # commands; no raw lowercase token leaks.
    assert "Ran GitStatus 1 command · Ran GitLog 1 command · Ran GitDiff 1 command" in out
    assert "git · status" not in out


def test_read_only_current_line_relativizes_root_under_cwd(monkeypatch):
    # The overlay detail line relativizes an absolute root against cwd.
    monkeypatch.setattr("austere.tui.events.os.getcwd", lambda: "/repo")
    entry = events_module._ReadOnlyToolCall(
        name="read_file", arguments={"file_path": "/repo/src/a.py"}, display_arguments={}
    )
    line = events_module._read_only_current_line(entry)
    assert line == "Reading · src/ · a.py"
    assert "/repo" not in line


def test_shorten_display_path_does_not_match_sibling_prefix(monkeypatch):
    monkeypatch.setattr("austere.tui.events.os.getcwd", lambda: "/repo")

    assert events_module._shorten_display_path("/repo2/src/a.py") == "/repo2/src/a.py"


def test_shorten_display_path_relativizes_windows_drive_paths(monkeypatch):
    monkeypatch.setattr("austere.tui.events.os.sep", "\\")
    monkeypatch.setattr("austere.tui.events.os.altsep", "/")
    monkeypatch.setattr("austere.tui.events.os.getcwd", lambda: r"C:\repo")

    assert events_module._shorten_display_path(r"C:\repo\src\a.py") == "src/a.py"


def test_shorten_display_path_relativizes_mixed_windows_separators(monkeypatch):
    monkeypatch.setattr("austere.tui.events.os.sep", "\\")
    monkeypatch.setattr("austere.tui.events.os.altsep", "/")
    monkeypatch.setattr("austere.tui.events.os.getcwd", lambda: r"C:\repo")

    assert events_module._shorten_display_path("C:/repo/src/a.py") == "src/a.py"


def test_shorten_display_path_relativizes_home(monkeypatch):
    monkeypatch.setattr("austere.tui.events.os.getcwd", lambda: "/work")
    monkeypatch.setattr("austere.tui.events.os_path.expanduser", lambda value: "/home/me" if value == "~" else value)

    assert events_module._shorten_display_path("/home/me/src/a.py") == "~/src/a.py"
    assert events_module._shorten_display_path("/home/me") == "~"


def test_read_only_current_line_normalizes_windows_display_separators(monkeypatch):
    monkeypatch.setattr("austere.tui.events.os.sep", "\\")
    monkeypatch.setattr("austere.tui.events.os.altsep", "/")
    monkeypatch.setattr("austere.tui.events.os.getcwd", lambda: r"C:\repo")
    entry = events_module._ReadOnlyToolCall(
        name="read_file", arguments={"file_path": r"C:\repo\austere\tui\events.py"}, display_arguments={}
    )
    line = events_module._read_only_current_line(entry)
    assert line == "Reading · austere/tui/ · events.py"
    assert "\\" not in line


def test_relative_display_suffix_uses_platform_separators(monkeypatch):
    monkeypatch.setattr("austere.tui.events.os.sep", "/")
    monkeypatch.setattr("austere.tui.events.os.altsep", None)

    assert events_module._relative_display_suffix(r"/repo\secret", "/repo") is None


def test_shorten_display_path_preserves_root_cwd(monkeypatch):
    monkeypatch.setattr("austere.tui.events.os.getcwd", lambda: "/")

    assert events_module._shorten_display_path("/") == "."


def test_split_display_path_keeps_root_parent():
    assert events_module._split_display_path("/") == ("/", "")
    assert events_module._split_display_path("/foo") == ("/", "foo")
    assert events_module._split_display_path("/a/b") == ("/a", "b")
    assert events_module._split_display_path("foo") == ("", "foo")


def test_tool_call_completed_renders_run_bash_output(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="run_bash",
            arguments={"command": "echo hi"},
            status="ok",
            text="hi\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    assert "exit 0" in out
    assert "hi" in out


def test_tool_call_completed_renders_write_file_path(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="write_file",
            arguments={"file_path": "x.py"},
            status="ok",
            text="wrote file",
        )
    )
    out = recording_console.export_text()
    assert "Write" in out
    assert "x.py" in out
    assert "?" not in out


def test_write_file_completed_suppresses_content_after_approval(recording_console):
    arguments = {"file_path": "x.py", "content": "secret line 1\nsecret line 2\n"}
    suppress_next_write_result_detail("write_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="write_file",
            arguments=arguments,
            status="ok",
            text="wrote file",
        )
    )

    out = recording_console.export_text()
    assert "Write" in out
    assert "x.py" in out
    assert "secret line" not in out


def test_write_file_completed_without_approval_caps_content(recording_console):
    arguments = {"file_path": "x.py", "content": "\n".join(f"row {i}" for i in range(60))}

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="write_file",
            arguments=arguments,
            status="ok",
            text="wrote file",
        )
    )

    out = recording_console.export_text()
    assert "row 0" in out
    assert "row 9" in out
    assert "row 10" not in out
    assert "50 more line(s)" in out


def test_exit_plan_mode_completed_suppresses_plan_after_approval(recording_console):
    # The plan review panel already displayed the plan; the approved
    # completion collapses to a line, without a "?" placeholder for the
    # file_path argument this tool does not have.
    suppress_next_write_result_detail("exit_plan_mode", {})

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="exit_plan_mode",
            arguments={},
            status="ok",
            text="The approved plan is saved at austere://plans/plan-fix.md",
            display_metadata={"plan_document": "# Plan\n1. Read config\n2. Call API\n"},
        )
    )

    out = recording_console.export_text()
    assert "ExitPlanMode" in out
    assert "Read config" not in out
    assert "?" not in out


def test_exit_plan_mode_completed_without_approval_renders_plan(recording_console):
    # Auto approval never opens a review panel, so the completion is the
    # user's only view of the approved plan.
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="exit_plan_mode",
            arguments={},
            status="ok",
            text="The approved plan is saved at austere://plans/plan-fix.md",
            display_metadata={"plan_document": "# Plan\n1. Read config\n2. Call API\n"},
        )
    )

    out = recording_console.export_text()
    assert "plan approved" in out
    assert "austere://plans/plan-fix.md" in out
    assert "Read config" in out
    assert "Call API" in out


def test_update_file_completed_suppresses_diff_after_approval_preview(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "Update" in out
    assert "x.py" in out
    assert "- old" not in out
    assert "+ new" not in out


def test_update_file_completed_suppression_is_consumed_once(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )
    recording_console.export_text(clear=True)
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "- old" in out
    assert "+ new" in out


def test_update_file_completed_suppression_resets_for_replay(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)
    reset_event_stream_v2()

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "- old" in out
    assert "+ new" in out


def test_update_file_completed_error_ignores_suppression(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="error",
            text="Error writing file: denied",
        )
    )

    out = recording_console.export_text()
    assert "Error writing file: denied" in out


def test_update_file_completed_error_consumes_suppression(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="error",
            text="Error writing file: denied",
        )
    )
    recording_console.export_text(clear=True)
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "- old" in out
    assert "+ new" in out


def test_tool_denied_renders_warning(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_DENIED,
            name="run_bash",
            text="user denied the action",
        )
    )
    out = recording_console.export_text()
    assert "denied" in out
    assert "user denied" in out


def test_ask_user_question_denied_renders_red_bullet_and_reason_branch(recording_console):
    from austere.tui.theme import PALETTE

    on_event_v2(
        _event(
            EventKind.TOOL_DENIED,
            node_id="tools",
            name="ask_user_question",
            arguments={"questions": [{"id": "q1", "question": "?"}]},
            text="User did not answer tool 'ask_user_question'. Feedback from user: user question canceled",
        )
    )
    triplet = _bullet_triplet(recording_console)
    out = recording_console.export_text()
    # A canceled question mirrors the success block: a red ● head with the
    # reason on its own ⎿ line (not the generic "· denied ·" one-liner).
    assert triplet is not None and triplet.hex == PALETTE["danger"]
    assert "AskUserQuestion" in out
    assert "⎿" in out
    assert "user question canceled" in out


def test_policy_decided_allow_is_silent(recording_console):
    on_event_v2(_event(EventKind.POLICY_DECIDED, decision="allow", name="read_file"))
    assert recording_console.export_text() == ""


@pytest.mark.parametrize(
    ("name", "display_name"),
    [
        ("dangerous_tool", "dangerous_tool"),
        ("write_file", "Write"),
        ("Write", "Write (external)"),
    ],
)
def test_policy_decided_deny_renders_unambiguous_display_name(recording_console, name, display_name):
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            decision="deny",
            name=name,
            reason="blocked by policy",
        )
    )
    out = recording_console.export_text()
    assert f"policy · {display_name} · policy denied" in out
    assert "blocked by policy" in out


def test_policy_decided_require_approval_is_silent(recording_console):
    """审批面板紧随其后并携带全部信息;scrollback 不再回显 review required 块。"""
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="write_file",
            auto_approved=False,
            reason="state changes and code execution need approval",
        )
    )
    assert recording_console.export_text() == ""


def test_policy_decided_auto_approved_holds_execution_call_for_merged_block(recording_console):
    # Auto-approved bash: the call block stays held through the run (the
    # command lives in the live toolbar) and the completion prints one merged
    # block — no "auto approved" ceremony anywhere.
    args = {"command": "ls", "description": "list"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=True,
            approval_mode="auto_edits",
            reason="state changes and code execution need approval",
        )
    )
    # Nothing reaches scrollback while the command runs; the toolbar carries it.
    assert recording_console.export_text() == ""
    display = v2_display.get_display()
    assert display.mode == "tool_output"
    tail = display.tool_tail()
    assert tail is not None
    assert tail.command == "ls"
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            arguments=args,
            status="ok",
            text="a.txt\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    assert "Bash · exit 0" in out
    assert "ls" in out
    assert "⎿ a.txt" in out
    assert "│" not in out
    assert out.count("Bash") == 1
    assert "auto approved" not in out
    assert "review required" not in out
    assert "state changes and code execution need approval" not in out


def test_policy_decided_pending_safety_review_sets_spinner_status_not_scrollback(recording_console):
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=False,
            pending_safety_review=True,
            approval_mode="auto_edits",
            reason="state changes and code execution need approval",
        )
    )
    # 瞬态进度住 live spinner 行,scrollback 不留任何东西。
    assert recording_console.export_text() == ""
    status = v2_display.get_display().status_line()
    assert status is not None
    assert status.kind == "safety_review"
    assert status.label == "safety · Bash"


def test_safe_by_review_event_sequence_never_prints_review_required(recording_console):
    """safe-by-review 全序列:审查中 → 自动放行,任何时刻不出现 review required。"""
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=False,
            pending_safety_review=True,
            approval_mode="auto_edits",
        )
    )
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict="safe",
            reason="read-only",
            model="mini-model",
        )
    )
    out = recording_console.export_text()
    assert "safety · Bash · safe · mini-model" in out
    assert "review required" not in out
    # Verdict clears the transient spinner status.
    assert v2_display.get_display().status_line() is None


def test_safety_reviewed_safe_renders_safe_line(recording_console):
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict="safe",
            reason="read-only",
            model="mini-model",
        )
    )
    out = recording_console.export_text()
    assert "safety · Bash · safe · mini-model" in out


def test_safety_verdict_line_packs_against_tool_head(recording_console):
    """结论行是紧凑单行,与相邻的紧凑工具行遵循同一打包协议(无空行)。"""
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            node_id="tools",
            name="skill",
            arguments={"name": "demo"},
        )
    )
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict="safe",
            reason="read-only",
            model="mini-model",
        )
    )
    out = recording_console.export_text()
    assert "\n\n" not in out.strip("\n")


@pytest.mark.parametrize("verdict", ["uncertain", "dangerous", ""])
def test_safety_reviewed_non_safe_is_silent(recording_console, verdict):
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=False,
            pending_safety_review=True,
            approval_mode="auto_edits",
        )
    )
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict=verdict,
            reason="whatever",
        )
    )
    assert recording_console.export_text() == ""
    # Non-safe verdicts also clear the transient spinner status; the approval
    # panel renders the verdict next.
    assert v2_display.get_display().status_line() is None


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
    out = recording_console.export_text()
    assert "tools" in out
    assert "failed" in out
    assert "boom" in out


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
    from austere.tui.events import _DONE_WORDS

    event = Event(
        run_id="run-1",
        step_id="",
        node_id="",
        kind=EventKind.TURN_FINISHED,
        payload={"duration_ms": 87000, "outcome": "ok"},
    )
    on_event_v2(event)
    out = recording_console.export_text()
    assert any(f"✓ {word.capitalize()}" in out for word in _DONE_WORDS)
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


def _background_notified_event(payload) -> Event:
    return Event(
        run_id="run-1",
        step_id="",
        node_id="",
        kind=EventKind.BACKGROUND_TASK_NOTIFIED,
        payload=payload,
    )


def test_background_task_notified_renders_wake_bubble(recording_console):
    on_event_v2(
        _background_notified_event({"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]})
    )
    out = recording_console.export_text()
    assert out.startswith("●")
    assert "Background task 'abc'" in out
    assert "sleep 5" in out
    assert "exit 0" in out


def test_background_task_notified_supplies_leading_gap_after_text_tail(recording_console):
    v2_display.get_display().note_transcript_text()
    on_event_v2(
        _background_notified_event({"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]})
    )
    # One separating blank between the blank-less text tail and the bubble;
    # with an empty tail (previous test) the bubble starts at column one.
    lines = recording_console.export_text().splitlines()
    assert lines[0].strip() == ""
    assert lines[1].startswith("●")


def test_background_task_notified_tolerates_malformed_payload(recording_console):
    # Old or foreign payloads degrade gracefully, never a crash: missing or
    # non-list tasks hit the no-task fallback line; non-dict entries are
    # skipped and bad field types fall back to defaults.
    on_event_v2(_background_notified_event({}))
    on_event_v2(_background_notified_event({"tasks": "nope"}))
    out = recording_console.export_text()
    assert out.count("background task finished") == 2

    on_event_v2(_background_notified_event({"tasks": [None, {"exit_code": "boom"}]}))
    assert "exit 0" in recording_console.export_text()


def test_reset_event_stream_clears_display(recording_console):
    on_event_v2(_event(EventKind.TEXT_DELTA, text="partial"))
    reset_event_stream_v2()
    dm = v2_display.get_display()
    assert dm.mode == "idle"
    assert dm._md_buffer == ""


# ── plan phase spacing ────────────────────────────────────────────────────────


def test_plan_phase_reads_fold_into_one_2b_line(recording_console):
    # Plan-mode reads fold across rounds like normal mode: plan node boundaries
    # (plan_draft) no longer seal the batch, so the whole read burst commits as
    # one 2b line at turn end.
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="plan_enter"))
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="plan_draft"))
    args = {"path": "/ws", "depth": 2}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="plan_tools", name="list_directory", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="plan_tools",
            name="list_directory",
            arguments=args,
            status="ok",
            text="ok",
        )
    )
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="plan_draft"))
    for path in ("/ws/a.py", "/ws/b.py"):
        file_args = {"file_path": path}
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="plan_tools", name="read_file", arguments=file_args))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="plan_tools",
                name="read_file",
                arguments=file_args,
                status="ok",
                text="ok",
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    assert "Listed 1 dir · Read 2 files" in out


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


def test_auto_approved_write_renders_single_head_not_duplicate(recording_console):
    args = {"file_path": "x.py", "content": "body"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="write_file", arguments=args))
    assert recording_console.export_text() == ""
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="write_file",
            auto_approved=True,
            approval_mode="auto_edits",
        )
    )
    # Auto-approval is silent: the duplicate pre-execution call head is discarded.
    assert recording_console.export_text() == ""
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="write_file",
            arguments=args,
            status="ok",
            text="wrote",
        )
    )
    out = recording_console.export_text()
    # Exactly one head + content, no duplicate line and no "auto approved" ceremony.
    assert out.count("Write · x.py") == 1
    assert "auto approved" not in out
    assert "policy ·" not in out


def test_safe_verdict_merges_into_deferred_call_head(recording_console):
    args = {"command": "uv run pytest -q", "description": "run tests"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=False,
            pending_safety_review=True,
            approval_mode="auto_edits",
        )
    )
    # Held through the review: nothing in scrollback yet.
    assert recording_console.export_text() == ""
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict="safe",
            reason="read-only",
            model="mini-model",
        )
    )
    # Still held through the run: the verdict rides the merged completion head.
    assert recording_console.export_text() == ""
    display = v2_display.get_display()
    assert display.mode == "tool_output"
    tail = display.tool_tail()
    assert tail is not None
    assert tail.command == "uv run pytest -q"
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            arguments=args,
            status="ok",
            text="all passed\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    head_line = next(line for line in out.splitlines() if "Bash" in line)
    assert "safe · mini-model" in head_line
    assert "exit 0" in head_line
    assert head_line.index("safe · mini-model") < head_line.index("exit 0")
    assert "auto approved" not in head_line
    assert "safety · Bash" not in out
    assert "uv run pytest -q" in out


def test_completion_without_policy_event_renders_one_merged_block(recording_console):
    # Replay/degenerate paths (no POLICY_DECIDED): the held call block is
    # superseded by the merged completion — command + output in one block,
    # exit on the head, never a duplicate call head.
    args = {"command": "make", "description": "build"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            arguments=args,
            status="ok",
            text="done\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    assert out.count("Bash") == 1
    assert "exit 0" in out
    assert "make" in out
    assert "⎿ done" in out
    assert "│" not in out
    assert out.index("make") < out.index("done")


def test_background_companion_tools_render_one_block_per_call(recording_console):
    # bash_output/bash_kill call and result blocks both lead with the task id;
    # the held call block is superseded by the completion so each call is ONE
    # compact block: `BashOutput · <task_id>` head + result body.
    args = {"task_id": "463e2a44f0b6"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_output", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash_output"))
    # Held through the (fast) read: nothing printed at authorization.
    assert recording_console.export_text() == ""
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_output",
            arguments=args,
            status="ok",
            text="status: running\noutput:\nINFO: 127.0.0.1 GET /api 200 OK",
        )
    )
    out = recording_console.export_text()
    assert "BashOutput · 463e2a44f0b6" in out
    assert "⎿ status: running" in out
    assert "│" not in out
    assert out.count("BashOutput") == 1
    assert "task_id:" not in out

    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_kill", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash_kill"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_kill",
            arguments=args,
            status="ok",
            text="[killed background task '463e2a44f0b6'; exit code -9]",
        )
    )
    out = recording_console.export_text()
    assert "BashKill · 463e2a44f0b6" in out
    assert out.count("BashKill") == 1
    assert "task_id:" not in out


def test_background_companion_wait_stream_stays_live_only(recording_console):
    # A blocking bash_output(wait=...) tails the task live, but the committed
    # record is still the companion block: the raw stream carries neither the
    # task id nor the status line.
    args = {"task_id": "463e2a44f0b6", "wait": 30}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_output", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash_output"))
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash_output",
            stream="combined",
            text="build step 1\n",
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_output",
            arguments=args,
            status="ok",
            text="status: exited with code 0\noutput:\nbuild step 1",
        )
    )

    out = recording_console.export_text()
    assert "BashOutput · 463e2a44f0b6" in out
    assert "⎿ status: exited with code 0" in out
    # One block only: the generic streamed-output window must not commit too.
    assert out.count("BashOutput") == 1
    assert "build step 1" in out
    assert out.count("build step 1") == 1


def test_background_companion_success_renders_green_bullet(recording_console):
    from austere.tui.theme import PALETTE

    args = {"task_id": "463e2a44f0b6"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_output", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_output",
            arguments=args,
            status="ok",
            text="status: running",
        )
    )
    # A successful read commits a green ● in the far-left gutter, same signal as
    # the bash execution block these companions serve.
    assert _bullet_triplet(recording_console).hex == PALETTE["success"]


def test_background_companion_failure_renders_red_bullet(recording_console):
    from austere.tui.theme import PALETTE

    args = {"task_id": "deadbeef"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_kill", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_kill",
            arguments=args,
            status="error",
            text="no such task 'deadbeef'",
        )
    )
    # A failed kill commits a red ● — scannable at a glance.
    assert _bullet_triplet(recording_console).hex == PALETTE["danger"]


def test_explore_streams_progress_live_and_commits_one_merged_block(recording_console):
    from austere.tui.display import get_display
    from austere.tui.theme import PALETTE
    from austere.tui.tool_renderers import get_renderer

    # The subagent's progress lines are a running-time surface: they tail in the
    # live box (which carries the task, so it says what is being explored) and
    # the completion commits ONE merged block — head with the delegation cost,
    # the task, the conclusion. Sync path: run_in_background=false is what
    # selects the merged-block grammar (the background default renders a small
    # spawn block instead).
    args = {
        "task": "map every path-validation site",
        "expected_output": "file:line anchors",
        "run_in_background": False,
    }
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="explore"))
    # Authorization opens the live box before the first delta: a sub-run is
    # silent for seconds while its first LLM call runs.
    tail = get_display().tool_tail()
    assert tail is not None
    assert tail.command == "map every path-validation site"
    for index in range(8):
        on_event_v2(
            _event(
                EventKind.TOOL_OUTPUT_DELTA,
                node_id="tools",
                name="explore",
                stream="stdout",
                text=f'→ read_file({{"file_path": "paths{index}.py"}})\n',
            )
        )
    # Progress lines are long absolute paths in JSON args, so the box keeps a
    # shorter tail than the shared default — it must not push the prompt down.
    tail = get_display().tool_tail()
    assert len(tail.lines) == get_renderer("explore").live_output_max_lines
    assert tail.lines[-1][1].endswith('paths7.py"})')
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=args,
            status="ok",
            text="paths.py:88 _resolve() is the single funnel",
            display_metadata={"subagent": {"model": "mini-model", "steps": 9, "usage": {}}},
        )
    )

    # Read the bullet before exporting: export_text() clears the record buffer.
    assert _bullet_triplet(recording_console).hex == PALETTE["success"]
    out = recording_console.export_text()
    assert out.count("Explore") == 1
    assert "map every path-validation site" in out
    assert "mini-model · 9 steps" in out
    assert "⎿ paths.py:88" in out
    # The progress stream never reaches scrollback — the conclusion block owns it.
    assert "read_file" not in out


def test_held_execution_call_flushes_standalone_when_completion_never_arrives(recording_console):
    # Safety net: a crash/stop between authorization and completion must not
    # lose the command — the turn-end flush prints the held call block as the
    # classic standalone head + command.
    args = {"command": "uv run pytest", "description": "run tests"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=True,
            approval_mode="auto",
        )
    )
    assert recording_console.export_text() == ""

    from austere.tui.events import flush_event_stream_v2

    flush_event_stream_v2()
    out = recording_console.export_text()
    assert "Bash" in out
    assert "uv run pytest" in out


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


def test_flush_event_stream_safe_on_fresh_import():
    """模块级状态必须完整初始化——autouse 的 reset 夹具会掩盖缺失的全局名。"""
    import subprocess
    import sys

    subprocess.run(
        [sys.executable, "-c", "from austere.tui.events import flush_event_stream_v2; flush_event_stream_v2()"],
        check=True,
        capture_output=True,
    )


def test_background_explore_spawn_commits_small_block_not_merged(recording_console):
    from austere.tui.display import get_display

    # Background spawn (the default): the omitted run_in_background key is
    # ambiguous at hold time — the renderer cannot see whether the wiring has
    # a registry — so authorization HOLDS the block (live tail carries the
    # task for the beat the spawn takes). Ambiguity must resolve toward
    # holding: a held block is reversible, and here the completion's
    # subagent_background metadata supersedes it with a compact head + task
    # line — one block, never a duplicate call head. The promise prose in
    # the result text is model-facing and stays out of scrollback.
    args = {"task": "map every path-validation site", "expected_output": "anchors"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="explore"))
    tail = get_display().tool_tail()
    assert tail is not None
    assert tail.command == "map every path-validation site"
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=args,
            status="ok",
            text=(
                "[subagent task ab12cd34ef56 started in background]\n"
                "It runs concurrently with your turn. Do NOT poll or busy-wait."
            ),
            display_metadata={
                "subagent_background": {"task_id": "ab12cd34ef56", "task": "map every path-validation site"}
            },
        )
    )

    assert get_display().tool_tail() is None
    out = recording_console.export_text()
    assert out.count("Explore") == 1
    assert "task ab12cd34ef56" in out
    assert "background" in out
    assert "map every path-validation site" in out
    assert "Do NOT poll" not in out


def test_subagent_task_notified_renders_completion_blocks(recording_console):
    from austere.tui.theme import PALETTE

    on_event_v2(
        _event(
            EventKind.SUBAGENT_TASK_NOTIFIED,
            node_id="",
            tasks=[
                {
                    "task_id": "ab12cd34ef56",
                    "status": "completed",
                    "uri": "austere://subagent/ab12cd34ef56.md",
                    "task": "map every path-validation site",
                    "summary": "paths.py:88 _resolve() is the single funnel",
                    "cost": {"model": "mini", "steps": 9, "tool_calls": 3, "duration_ms": 41000},
                },
            ],
        )
    )

    assert _bullet_triplet(recording_console).hex == PALETTE["success"]
    out = recording_console.export_text()
    assert "Explore" in out
    assert "task ab12cd34ef56" in out
    assert "mini · 9 steps · 3 tools · 41s" in out
    assert "map every path-validation site" in out
    assert "⎿ paths.py:88" in out
    assert "austere://subagent/ab12cd34ef56.md" in out


def test_subagent_task_notified_failure_is_loud_and_malformed_entries_skip(recording_console):
    from austere.tui.theme import PALETTE

    on_event_v2(
        _event(
            EventKind.SUBAGENT_TASK_NOTIFIED,
            node_id="",
            tasks=[
                "garbage-entry",
                {
                    "task_id": "ab12cd34ef56",
                    "status": "timeout",
                    "uri": "austere://subagent/ab12cd34ef56.md",
                    "task": "big survey",
                    "summary": "[subagent timed out: wall-clock limit 600s]",
                    "cost": {},
                },
            ],
        )
    )

    assert _bullet_triplet(recording_console).hex == PALETTE["danger"]
    out = recording_console.export_text()
    assert "timeout" in out
    assert "[subagent timed out" in out


def test_pre_background_run_replay_keeps_merged_block_and_bullet(recording_console):
    from austere.tui.theme import PALETTE

    # 旧 run(后台功能之前保存)的 explore 参数没有 run_in_background 键,但
    # 结果带 display_metadata["subagent"]——判据必须以结果元数据优先,回放
    # 仍是合并块 + ● bullet,而不是按参数缺省误判成后台的分离小块。
    args = {"task": "map every path-validation site", "expected_output": "anchors"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=args,
            status="ok",
            text="paths.py:88 _resolve() is the single funnel",
            display_metadata={"subagent": {"model": "mini-model", "steps": 9, "usage": {}}},
        )
    )

    assert _bullet_triplet(recording_console).hex == PALETTE["success"]
    out = recording_console.export_text()
    assert out.count("Explore") == 1
    assert "⎿ paths.py:88" in out
