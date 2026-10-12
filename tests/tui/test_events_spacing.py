from __future__ import annotations

import pytest

from austere.core.runtime.event import EventKind
from austere.tui import display as v2_display
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.stream import on_event_v2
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


def test_bulleted_one_line_block_does_not_pack_with_a_following_compact_line(recording_console):
    """带 ● 的块即使只有一行也是一次独立事件,后面的只读 2b 行不能贴上去。

    后台 spawn 确认(`● Explore · … · background`)是这类块里唯一常见的一行形态:
    紧排会让它读成 2b 行所属块的头行,而两者是两次行为。
    """
    spawn_args = {"task": "核对配置来源的完整规格", "task_summary": "核对配置来源", "run_in_background": True}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=spawn_args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="explore"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=spawn_args,
            status="ok",
            text="spawned",
            display_metadata={"subagent_background": {"task_id": "f0a6fe9f3bbf"}},
        )
    )
    # 下一个非 explore 事件封口 spawn 折叠,随后的读折成一条 2b 行。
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
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    spawn_line = next(i for i, line in enumerate(lines) if "Explore" in line)
    read_line = next(i for i, line in enumerate(lines) if "Read 1 file" in line)
    assert lines[spawn_line + 1] == ""
    assert read_line == spawn_line + 2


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


@pytest.mark.parametrize("mode", ["text", "retained", "replay"])
@pytest.mark.parametrize("width", [48, 120])
@pytest.mark.parametrize("task_count", [0, 1, 2])
@pytest.mark.parametrize("next_tool", ["bash_output", "list_directory"])
def test_background_notice_separates_following_tool(recording_console, monkeypatch, mode, width, task_count, next_tool):
    from austere.app.views import ReplayEvent, ReplayView
    from austere.tui.stream import print_run_replay, reset_event_stream_v2
    from austere.tui.transcript.model import TranscriptStore
    from austere.tui.transcript.render import render_block

    recording_console.width = width
    store = TranscriptStore() if mode == "retained" else None
    if store is not None:
        monkeypatch.setattr(recording_console, "transcript", store)
    events = []
    read_args = {"file_path": "before.py"}
    for kind in (EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED):
        events.append(_event(kind, node_id="tools", name="read_file", arguments=read_args, status="ok", text="ok"))
    events.append(
        _event(
            EventKind.BACKGROUND_TASK_NOTIFIED,
            tasks=[{"task_id": f"task-{i}", "command": "pytest", "exit_code": 0} for i in range(task_count)],
        )
    )
    arguments = {"task_id": "task-0"} if next_tool == "bash_output" else {"path": "."}
    for kind in (EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED):
        events.append(
            _event(
                kind,
                node_id="tools",
                name=next_tool,
                arguments=arguments,
                status="ok",
                text="status: exited with code 0\noutput:\npassed",
            )
        )
    events.append(_event(EventKind.RUN_PAUSED))

    if mode == "replay":
        print_run_replay(ReplayView(entries=tuple(ReplayEvent(event) for event in events), event_backed=True))
    else:
        for event in events:
            on_event_v2(event)
            if event.kind == EventKind.BACKGROUND_TASK_NOTIFIED:
                reset_event_stream_v2()  # The notice's gap must also survive a turn boundary.

    if store is not None:
        lines = [
            "".join(text for _style, text in row)
            for block in store.blocks
            for row in render_block(block.for_display(store.expanded), width)
        ]
    else:
        lines = recording_console.export_text().splitlines()
    read = next(i for i, line in enumerate(lines) if "Read 1 file" in line)
    assert not lines[read + 1].strip()
    assert "background" in lines[read + 2].lower()
    label = "BashOutput" if next_tool == "bash_output" else "Listed 1 dir"
    following = next(i for i, line in enumerate(lines) if label in line)
    assert not lines[following - 1].strip()
    assert lines[following - 2].strip()
    notice_tail = "exit 0" if task_count else "background task finished"
    assert notice_tail in lines[following - 2]


def _rendered_transcript_lines(console):
    from austere.tui.transcript.render import render_block

    store = console.transcript
    if store is None:
        return console.export_text().splitlines()
    return [
        "".join(text for _style, text in row)
        for block in store.blocks
        for row in render_block(block.for_display(store.expanded), console.width)
    ]


@pytest.mark.parametrize("retained", [False, True])
@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize(
    "chunks", [("助手开始回复。",), ("助手", "开始", "回复。"), ("助手开始回复。\n\n", "后续段落。")]
)
@pytest.mark.parametrize("texts", [("请只读检查",), ("第一条指示", "第二条指示"), ("第一行\n最后一行",)])
def test_steer_separates_following_assistant_text(recording_console, monkeypatch, retained, replay, chunks, texts):
    from austere.app.views import ReplayEvent, ReplayUserPrompt, ReplayView
    from austere.tui.stream import print_run_replay
    from austere.tui.transcript.model import TranscriptStore

    if retained:
        monkeypatch.setattr(recording_console, "transcript", TranscriptStore())
    display = v2_display.get_display()
    deltas = [_event(EventKind.TEXT_DELTA, text=chunk) for chunk in chunks]
    if replay:
        entries = tuple(ReplayUserPrompt(text, steer=True) for text in texts)
        entries += tuple(ReplayEvent(event) for event in deltas)
        print_run_replay(ReplayView(entries=entries, event_backed=True))
    else:
        for index, text in enumerate(texts):
            on_event_v2(_event(EventKind.USER_STEERED, steer_id=str(index), text=text))
        for event in deltas:
            on_event_v2(event)
            display.flush_deferred_markdown(force=True)
        display.hide()

    lines = _rendered_transcript_lines(recording_console)
    tail = next(i for i, line in enumerate(lines) if texts[-1].split("\n")[-1] in line)
    response = next(i for i, line in enumerate(lines) if "助手开始回复。" in line)
    assert response == tail + 2, lines
    assert not lines[tail + 1].strip()
    assert sum("助手开始回复。" in line for line in lines) == 1
    assert sum("●" in line for line in lines) == 1
    for text in texts:
        for source_line in text.split("\n"):
            assert sum(source_line in line for line in lines) == 1


@pytest.mark.parametrize("retained", [False, True])
@pytest.mark.parametrize("source", ["user", "notice", "settled", "empty"])
def test_assistant_text_respects_existing_gap_state(recording_console, monkeypatch, retained, source):
    from austere.tui.screens import print_info, print_user_message
    from austere.tui.transcript.model import TranscriptStore

    if retained:
        monkeypatch.setattr(recording_console, "transcript", TranscriptStore())
    display = v2_display.get_display()
    if source in ("user", "settled"):
        print_user_message("前置用户消息")
    elif source == "notice":
        print_info("前置静态通知")
    if source == "settled":
        display.flush_transcript_gap(include_text=True)
    on_event_v2(_event(EventKind.TEXT_DELTA, text="助手正文"))
    display.hide()

    lines = _rendered_transcript_lines(recording_console)
    response = next(i for i, line in enumerate(lines) if "助手正文" in line)
    if source == "empty":
        assert response == 0, lines
    else:
        assert response == 2, lines
        assert lines[0].strip()
        assert not lines[1].strip()


@pytest.mark.parametrize("retained", [False, True])
def test_flush_buffered_assistant_text_keeps_steer_gap(recording_console, monkeypatch, retained):
    from austere.tui.stream import flush_event_stream_v2
    from austere.tui.transcript.model import TranscriptStore

    if retained:
        monkeypatch.setattr(recording_console, "transcript", TranscriptStore())
    on_event_v2(_event(EventKind.USER_STEERED, steer_id="x", text="请保留间距"))
    on_event_v2(_event(EventKind.TEXT_DELTA, text="缓冲中的正文"))
    flush_event_stream_v2()

    lines = _rendered_transcript_lines(recording_console)
    assert "请保留间距" in lines[0]
    assert not lines[1].strip()
    assert "缓冲中的正文" in lines[2]


@pytest.mark.parametrize("published", [False, True])
def test_retried_retained_assistant_text_keeps_steer_gap(recording_console, monkeypatch, published):
    from austere.tui.transcript.model import TranscriptStore

    monkeypatch.setattr(recording_console, "transcript", TranscriptStore())
    display = v2_display.get_display()
    on_event_v2(_event(EventKind.USER_STEERED, steer_id="x", text="请保留指示"))
    on_event_v2(_event(EventKind.TEXT_DELTA, text="撤回的正文"))
    if published:
        display.flush_deferred_markdown(force=True)
    assert display.discard_stream() is False
    on_event_v2(_event(EventKind.TEXT_DELTA, text="替代正文"))
    display.hide()

    lines = _rendered_transcript_lines(recording_console)
    assert "请保留指示" in lines[0]
    assert not lines[1].strip()
    assert "替代正文" in lines[2]
    assert not any("撤回的正文" in line for line in lines)


def test_flush_event_stream_commits_owed_gap_before_turn_done(recording_console):
    """turn 以工具行收尾时,flush 先补欠的空行再清状态——done 标记不粘连。"""
    from austere.tui.stream import flush_event_stream_v2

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


def test_turn_boundary_reset_carries_the_owed_gap(recording_console):
    """轮次边界不改变 scrollback 长什么样,所以欠的空行必须跨过这次重置。

    turn 标记在后台子 agent/任务面板还在时故意不打尾部空行,改为记账;而这笔债
    的债主(后台完成通知)落在下一轮里。重置若把账抹掉,通知就会贴死在标记上。
    """
    from austere.tui.stream import reset_event_stream_v2

    v2_display.get_display().note_transcript_text()
    assert v2_display.get_display().owes_transcript_gap()

    reset_event_stream_v2()
    assert v2_display.get_display().owes_transcript_gap()

    # 完整重置(测试隔离、会话级)仍然是清账的那一个。
    v2_display.reset_display()
    assert not v2_display.get_display().owes_transcript_gap()


def test_background_completion_notice_keeps_its_gap_after_a_turn_marker(recording_console):
    """`◐ … in background` 标记与后台完成通知之间必须有空行——跨轮次的端到端。"""
    from austere.app.views import SubagentPanelRow
    from austere.core.tools.flow.policy import PolicySet
    from austere.tui.adapter import TerminalAdapter
    from austere.tui.stream import reset_event_stream_v2

    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("c4e116659635", "running", "查符号", "", 12.0),)
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()  # 标记不打尾部空行:面板紧贴在下面

    # 子 agent 完成 → REPL 开 wake turn,轮次边界重置在通知之前发生。
    frontend.begin_wake_turn_display()
    reset_event_stream_v2()
    on_event_v2(
        _event(
            EventKind.SUBAGENT_TASK_NOTIFIED,
            tasks=[
                {
                    "task_id": "c4e116659635",
                    "status": "completed",
                    "uri": "austere://subagent/c4e116659635.md",
                    "task": "查符号",
                    "summary": "未找到该符号。",
                }
            ],
        )
    )

    lines = recording_console.export_text().splitlines()
    marker = next(index for index, line in enumerate(lines) if "in background" in line)
    notice = next(index for index, line in enumerate(lines) if "Explore · 查符号" in line)
    assert notice == marker + 2, lines[marker : notice + 1]
    assert lines[marker + 1].strip() == ""
