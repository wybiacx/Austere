from __future__ import annotations

from rich.cells import cell_len

from austere.app.replay import build_replay_view
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.display import get_display
from austere.tui.stream import print_run_replay
from austere.tui.theme import GLYPHS
from tests.helpers.llm_messages import llm_from_dict

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


# The first block of a replayed assistant text segment carries the ● bullet.
_FIRST_MARGIN = GLYPHS["response_prefix"] + " " * (OUTPUT_MARGIN_COLUMNS - cell_len(GLYPHS["response_prefix"]))


def test_run_replay_replays_user_prompts_and_step_events(recording_console):
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    step = Step(
        id="step_1",
        node_id="llm",
        inputs=ContextWindow(),
        output=StepOutput(text="bench done"),
        usage=Usage(),
        events=[
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.TEXT_DELTA,
                payload={"text": "bench done"},
            ),
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.RUN_COMPLETED,
                payload={},
            ),
        ],
    )
    history.append_message(
        llm_from_dict({"role": "assistant", "content": "bench done"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    run = Run(id="run_1", history=history)
    run.state.steps.append(step)
    run.state.done = True

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "› run bench" in output
    lines = [line for line in output.splitlines() if line]
    assert any(line.startswith("› run bench") for line in lines)
    assert not any(line.startswith("  › run bench") for line in lines)
    # The replayed user prompt renders as a full-width highlighted block (like
    # the live echo), not wrapped in section rules.
    assert any(line.startswith("› run bench") and len(line) == recording_console.width for line in lines)
    assert not any(line.startswith("─") for line in lines)
    assert "bench done" in output
    assert "assistant\n  bench done" not in output


def test_event_replay_batches_skills_and_keeps_spawn_marker_muted(recording_console):
    from austere.app.replay import ReplayEvent, ReplayView
    from austere.tui.theme import PALETTE
    from tests.helpers.tui_events import _bullet_triplet, _event

    events = []
    for name, arguments in (
        ("skill", {"name": "code-review"}),
        ("read_file", {"file_path": "src/main.py"}),
        ("skill", {"name": "karpathy-guidelines"}),
        ("explore", {"task_summary": "Check paths"}),
    ):
        events.append(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        events.append(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text="hidden body",
                display_metadata={"subagent_background": {"task_id": "task_1"}} if name == "explore" else {},
            )
        )
    events.append(_event(EventKind.RUN_PAUSED))

    print_run_replay(ReplayView(entries=tuple(ReplayEvent(event) for event in events), event_backed=True))

    assert _bullet_triplet(recording_console).hex == PALETTE["muted"]
    out = recording_console.export_text()
    assert "Loaded 2 skills · Read 1 file" in out
    assert "Explore · Check paths · task task_1 · background" in out
    assert out.index("Loaded 2 skills") < out.index("Explore")
    for hidden in ("code-review", "karpathy-guidelines", "hidden body"):
        assert hidden not in out


def test_run_replay_renders_turn_finished_marker_exactly_once(recording_console):
    # 语义回放路径（只剩 durable 事件）：turn 完成标记恰好渲染一行。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    history.get(user_id).ts = 1.0
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "bench done"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 2.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "ok"},
            ts=3.0,
        )
    )

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert output.count("1m 27s") == 1
    assert "✓" in output
    # 标记按 ts 排在 assistant 文本之后。
    assert output.index("bench done") < output.index("1m 27s")


def test_run_replay_renders_background_notified_bubble_between_turns(recording_console):
    # resume 场景:上一 turn 的 ✓ 标记之后、唤醒 turn 的 assistant 文本之前,
    # 语义回放按 ts 渲染后台任务退出气泡(修复前这里什么都没有)。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    history.get(user_id).ts = 1.0
    first_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "started in background"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(first_id).ts = 2.0
    wake_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "all tests passed"}),
        metadata=node_metadata("run_1", "llm", "step_2"),
    )
    history.get(wake_id).ts = 5.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 19000, "outcome": "ok"},
            ts=3.0,
        )
    )
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload={"tasks": [{"task_id": "f83", "command": "uv run pytest", "exit_code": 0}]},
            ts=4.0,
        )
    )

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "Background task 'f83'" in output
    assert "uv run pytest" in output
    assert "exit 0" in output
    # ts 顺序:✓ 标记 → 气泡 → 唤醒 turn 的正文。
    assert output.index("19s") < output.index("Background task 'f83'") < output.index("all tests passed")


def test_run_replay_turn_marker_followed_by_prompt_has_single_blank(recording_console):
    # 标记不打尾部空行，间距由下一个用户块的前导空行供给——否则双空行。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "first turn"}))
    history.get(user_id).ts = 1.0
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "first done"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 2.0
    second_user_id = history.append_message(llm_from_dict({"role": "user", "content": "second turn"}))
    history.get(second_user_id).ts = 4.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "ok"},
            ts=3.0,
        )
    )

    print_run_replay(build_replay_view(run))

    lines = recording_console.export_text().splitlines()
    marker_index = next(i for i, line in enumerate(lines) if "1m 27s" in line)
    assert lines[marker_index + 1].strip() == ""
    assert lines[marker_index + 2].startswith("› second turn")
    # replay 收尾的 flush_event_stream_v2 必须清掉标记留下的 blank-less 债，
    # 否则 live region 下次重绘会基于过期 debt 多插一个前导空行。
    assert get_display().owes_transcript_gap() is False


def test_run_replay_turn_marker_as_last_entry_ends_blankless_with_no_gap_debt(recording_console):
    # 标记是最后一个条目：输出以标记行收尾（不带尾部空行），唯一的收尾空行
    # 由外层 resume/rollback 的 print_blank() 供给；gap 债同样必须清零。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "only turn"}))
    history.get(user_id).ts = 1.0
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "only done"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 2.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "ok"},
            ts=3.0,
        )
    )

    print_run_replay(build_replay_view(run))

    lines = recording_console.export_text().splitlines()
    non_blank = [line for line in lines if line.strip()]
    assert "1m 27s" in non_blank[-1]  # 标记行是最后的非空行
    assert lines and "1m 27s" in lines[-1]  # 且后面没有跟随尾部空行
    assert get_display().owes_transcript_gap() is False


def test_run_replay_renders_stopped_turn_marker(recording_console):
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "stop me"}))
    history.get(user_id).ts = 1.0
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "partial"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 2.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 5000, "outcome": "stopped"},
            ts=3.0,
        )
    )

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "✕ stopped" in output
    assert "5s" in output


def test_run_replay_renders_persisted_assistant_text_before_failed_node(recording_console):
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "check fix"}))
    history.get(user_id).ts = 1.0
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "fix looks good"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 2.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="step_failed",
            node_id="llm",
            kind=EventKind.NODE_FAILED,
            payload={"error": "LLMRetryExhaustedError: connection error"},
            ts=3.0,
        )
    )

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "› check fix" in output
    assert "fix looks good" in output
    assert "node" in output
    assert "llm" in output
    assert "failed" in output
    assert "LLMRetryExhaustedError: connection error" in output


def test_event_backed_run_replay_uses_streaming_markdown_table_spacing(recording_console):
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "inspect files"}))
    history.get(user_id).ts = 1.0
    run = Run(id="run_1", history=history)
    run.events.extend(
        [
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.TEXT_DELTA,
                payload={"text": "Intro paragraph.\n\n"},
                ts=2.0,
            ),
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.TEXT_DELTA,
                payload={"text": "| File | Size |\n| --- | ---: |\n| quicksort | 35.7 KB |\n\nTail"},
                ts=3.0,
            ),
        ]
    )

    print_run_replay(build_replay_view(run))

    lines = [line.rstrip() for line in recording_console.export_text().splitlines()]
    table_start = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌"))
    assert lines[table_start - 2] == f"{_FIRST_MARGIN}Intro paragraph."
    assert lines[table_start - 1].strip() == ""


def test_run_replay_renders_approved_plan_as_plan_block(recording_console):
    history = HistoryStore()
    approved_content = "The user approved this plan. Execute the task according to the approved plan:\n\nPlan\n1. Build"
    history.append_message(
        llm_from_dict({"role": "user", "content": approved_content}),
        metadata=HistoryMetadata(plan_approved=True, approved_plan="Plan\n1. Build"),
    )

    print_run_replay(build_replay_view(history))

    output = recording_console.export_text()
    assert "approved plan" in output
    assert "Build" in output
    assert "The user approved this plan" not in output


def test_event_backed_run_replay_renders_approved_plan_as_plan_block(recording_console):
    history = HistoryStore()
    approved_content = "The user approved this plan. Execute the task according to the approved plan:\n\nPlan\n1. Build"
    approved_id = history.append_message(
        llm_from_dict({"role": "user", "content": approved_content}),
        metadata=HistoryMetadata(plan_approved=True, approved_plan="Plan\n1. Build"),
    )
    history.get(approved_id).ts = 2.0
    event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "running"},
        ts=1.0,
    )
    run = Run(id="run_1", history=history)
    run.events.append(event)

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "running" in output
    assert "approved plan" in output
    assert "Build" in output
    assert "The user approved this plan" not in output


def test_run_replay_flushes_stream_before_next_user_prompt(recording_console):
    history = HistoryStore()
    first_id = history.append_message(llm_from_dict({"role": "user", "content": "first question"}))
    history.get(first_id).ts = 1.0
    second_id = history.append_message(llm_from_dict({"role": "user", "content": "second question"}))
    history.get(second_id).ts = 3.0
    event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "assistant final line"},
        ts=2.0,
    )
    step = Step(
        id="step_1",
        node_id="llm",
        inputs=ContextWindow(),
        output=StepOutput(text="assistant final line"),
        usage=Usage(),
        events=[event],
    )
    run = Run(id="run_1", history=history)
    run.events.append(event)
    run.state.steps.append(step)

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert output.index("assistant final line") < output.index("› second question")


def test_run_replay_prefers_run_events_over_step_events(recording_console):
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    history.get(user_id).ts = 1.0
    step_event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "from step events"},
        ts=2.0,
    )
    run_event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "from run events"},
        ts=2.0,
    )
    step = Step(
        id="step_1",
        node_id="llm",
        inputs=ContextWindow(),
        output=StepOutput(text="from step events"),
        usage=Usage(),
        events=[step_event],
    )
    run = Run(id="run_1", history=history)
    run.events.append(run_event)
    run.state.steps.append(step)

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "from run events" in output
    assert "from step events" not in output
