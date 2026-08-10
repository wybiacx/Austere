from __future__ import annotations

from rich.cells import cell_len

from austere.app.views import StatsView, WakeNoticeView, WakeTaskRow, build_replay_view
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.providers import RiskLevel
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.display import get_display
from austere.tui.renderer import (
    _wake_style,
    print_banner,
    print_help,
    print_info,
    print_run_replay,
    print_stats,
    print_user_message,
    print_wake_notice,
)
from austere.tui.theme import GLYPHS
from tests.helpers.llm_messages import llm_from_dict

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS
# The first block of a replayed assistant text segment carries the ● bullet.
_FIRST_MARGIN = GLYPHS["response_prefix"] + " " * (OUTPUT_MARGIN_COLUMNS - cell_len(GLYPHS["response_prefix"]))


def test_banner_shows_model_and_reasoning_without_provider(recording_console):
    print_banner("openrouter", "openai/gpt-5.4-mini", reasoning="high")

    output = recording_console.export_text()
    assert "austere" in output
    assert "openai/gpt-5.4-mini" in output
    assert "high" in output
    assert "openrouter" not in output
    lines = [line for line in output.splitlines() if line]
    assert lines[0].startswith("│")
    assert not lines[0].startswith("  ")
    assert any(line.startswith("/help") for line in lines)


def test_help_recommends_alt_v_for_windows_terminal(recording_console):
    print_help()

    output = recording_console.export_text()
    assert "Alt+V / Ctrl+V" in output
    assert "use Alt+V in Windows Terminal" in output


def test_info_status_prints_without_transcript_margin(recording_console):
    print_info("loaded run: run_1")

    assert recording_console.export_text() == "loaded run: run_1\n"


def test_wake_notice_single_task_is_one_bulleted_line(recording_console):
    task = WakeTaskRow(task_id="b8bb766dc4b2", command="uv run pytest", exit_code=0)
    print_wake_notice(WakeNoticeView(tasks=(task,)))

    # The trailing blank separates the notice from the wake turn's first block.
    assert recording_console.export_text() == (
        f"{GLYPHS['response_prefix']} Background task 'b8bb766dc4b2' · uv run pytest · exit 0\n\n"
    )


def test_wake_notice_reports_signal_termination_instead_of_negative_code(recording_console):
    print_wake_notice(WakeNoticeView(tasks=(WakeTaskRow(task_id="abc", command="npm run dev", exit_code=-9),)))

    output = recording_console.export_text()
    assert "killed by signal 9" in output
    assert "-9" not in output


def test_wake_notice_multiple_tasks_expand_one_branch_row_each(recording_console):
    print_wake_notice(
        WakeNoticeView(
            tasks=(
                WakeTaskRow(task_id="aaa", command="uv run pytest", exit_code=0),
                WakeTaskRow(task_id="bbb", command="npm run dev", exit_code=-9),
                WakeTaskRow(task_id="ccc", command="make build", exit_code=3),
            )
        )
    )

    lines = recording_console.export_text().splitlines()
    assert lines[0] == f"{GLYPHS['response_prefix']} 3 background tasks finished"
    assert [line.strip() for line in lines[1:]] == [
        f"{GLYPHS['sub_item']} task 'aaa' · uv run pytest · exit 0",
        f"{GLYPHS['sub_item']} task 'bbb' · npm run dev · killed by signal 9",
        f"{GLYPHS['sub_item']} task 'ccc' · make build · exit 3",
        "",
    ]


def test_wake_notice_keeps_exit_status_when_the_command_is_too_long(recording_console):
    recording_console.width = 60
    long_command = "npm run dev -- --watch --host 0.0.0.0 --port 5173 --strictPort"

    print_wake_notice(WakeNoticeView(tasks=(WakeTaskRow(task_id="abc", command=long_command, exit_code=0),)))

    lines = recording_console.export_text().splitlines()
    assert lines[1:] == [""]
    assert "'abc'" in lines[0]
    assert lines[0].endswith("exit 0")
    assert all(cell_len(line) <= recording_console.width for line in lines)


def test_wake_notice_without_pending_tasks_falls_back_to_a_plain_line(recording_console):
    print_wake_notice(WakeNoticeView(tasks=()))

    assert recording_console.export_text() == "background task finished\n\n"


def test_wake_bullet_style_follows_the_exit_code():
    assert _wake_style(0) == "success"
    assert _wake_style(1) == "danger"
    assert _wake_style(-9) == "danger"


def test_user_message_fills_line_before_wrapping_continuous_cjk(recording_console):
    recording_console.width = 48

    print_user_message("顺便修复一下 ask_user_question工具tui显示横线的时候最右边缩进有三列的问题")

    lines = recording_console.export_text().splitlines()
    assert lines[0].startswith("› 顺便修复一下 ask_user_question工具tui显示横线")
    assert lines[1].lstrip().startswith("的时候")
    assert all(cell_len(line) == recording_console.width for line in lines)


def test_print_stats_shows_last_reported_prompt_tokens(recording_console):
    print_stats(
        StatsView(
            run_id="run_1",
            steps=1,
            history_items=2,
            artifacts=0,
            summaries=0,
            total_tokens=12345,
            last_reported_prompt_tokens=8612,
            context_tokens=8177,
            compact_at_tokens=800000,
            context_overflow_tokens=0,
            token_budget=1000000,
            compact_threshold=0.8,
            cache_hit_tokens=80,
            cache_miss_tokens=20,
            cache_write_tokens=5,
            cache_hit_rate=0.8,
        )
    )

    output = recording_console.export_text()
    assert "usage tokens" in output
    assert "12,345" in output
    assert "last reported prompt tokens" in output
    assert "8,612" in output
    assert "cache hit rate" in output
    assert "80.0%" in output
    assert "hit=80" in output
    assert "miss=20" in output
    assert "write=5" in output


def test_replay_uses_tool_renderer_quiet_results(recording_console):
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="read_file",
            arguments={"file_path": "secret.txt"},
            result=ToolResult(status="ok", text="quiet content"),
        )
    )

    print_run_replay(build_replay_view(history))

    output = recording_console.export_text()
    assert "quiet content" not in output
    assert "read_file" not in output


def test_history_replay_renders_update_file_display_diff(recording_console):
    # History-backed replay pulls the diff from the persisted result.display_diff
    # (the result text is diff-less), so a resumed run still shows the change.
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="update_file",
            arguments={"file_path": "x.py", "old_string": "old", "new_string": "new"},
            result=ToolResult(
                status="ok",
                text="Successfully updated x.py: 3 -> 3 chars",
                display_diff="--- x.py (before)\n+++ x.py (after)\n@@ -1 +1 @@\n-old\n+new",
            ),
        )
    )

    print_run_replay(build_replay_view(history))

    output = recording_console.export_text()
    assert "- old" in output
    assert "+ new" in output


def test_replay_uses_tool_renderer_for_bash_output(recording_console):
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo hi"},
            result=ToolResult(status="ok", text="hi\n[exit code: 0]"),
        )
    )

    print_run_replay(build_replay_view(history))

    output = recording_console.export_text()
    assert "Bash · exit 0" in output
    assert "hi" in output


def test_replay_labels_assistant_tool_call_only_messages(recording_console):
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "explore"}))
    history.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "list_directory", "arguments": "{}"},
                    }
                ],
            }
        )
    )

    print_run_replay(build_replay_view(history))

    output = recording_console.export_text()
    assert "› explore" in output
    assert f"{_MARGIN}assistant\n{_MARGIN}  tool calls: List" in output


def test_semantic_run_replay_uses_event_style_for_assistant_and_read_only_tools(recording_console):
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "inspect"}))
    history.append_message(
        llm_from_dict({"role": "assistant", "content": "I will inspect the file."}),
        metadata=node_metadata("run_1", "llm", "step_llm"),
    )
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="read_file",
            arguments={"file_path": "secret.txt"},
            result=ToolResult(status="ok", text="quiet content"),
        ),
        metadata=node_metadata("run_1", "tools", "step_tools"),
    )
    run = Run(id="run_1", history=history)
    run.events.append(Event(run_id="run_1", step_id="", node_id="", kind=EventKind.RUN_PAUSED, payload={}))

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "› inspect" in output
    assert "I will inspect the file." in output
    assert "assistant\n  I will inspect the file." not in output
    # Replay renders the same committed 2b tally (no live overlay on replay).
    assert "Read 1" in output
    assert "secret.txt" not in output
    assert "quiet content" not in output


def test_semantic_run_replay_uses_tool_renderer_for_bash_output(recording_console):
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo hi"},
            result=ToolResult(status="ok", text="hi\n[exit code: 0]"),
        ),
        metadata=node_metadata("run_1", "tools", "step_tools"),
    )
    run = Run(id="run_1", history=history)

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert "Bash · exit 0" in output
    # The merged result carries the command too, so replay shows what ran.
    assert "echo hi" in output
    assert "hi" in output


def test_semantic_run_replay_does_not_duplicate_write_head(recording_console):
    # Replay never replays POLICY_DECIDED, so the auto-approval call-block
    # discard that runs live must be mirrored at completion — otherwise the
    # held call head ("Write · path") prints alongside the result head.
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="write_file",
            arguments={"file_path": "app.py", "content": "print('hi')\n"},
            result=ToolResult(status="ok", text="wrote app.py"),
        ),
        metadata=node_metadata("run_1", "tools", "step_tools"),
    )
    run = Run(id="run_1", history=history)

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert output.count("Write · app.py") == 1


def test_semantic_run_replay_does_not_duplicate_update_head(recording_console):
    history = HistoryStore()
    result = ToolResult(
        status="ok",
        text="updated app.py",
        display_diff="--- app.py\n+++ app.py\n@@ -1 +1 @@\n-old\n+new",
    )
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="update_file",
            arguments={"file_path": "app.py", "old_string": "old", "new_string": "new"},
            result=result,
        ),
        metadata=node_metadata("run_1", "tools", "step_tools"),
    )
    run = Run(id="run_1", history=history)

    print_run_replay(build_replay_view(run))

    output = recording_console.export_text()
    assert output.count("Update · app.py") == 1


def test_memory_replay_renders_journal_tool_status_metadata(recording_console):
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    record = ToolInvocationRecord(
        invocation_id="run_1:step_1:call_1:1",
        run_id="run_1",
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "echo hi"},
        risk=RiskLevel.RUNS_CODE,
        provider="first_party",
        status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
        created_at=1.0,
        updated_at=2.0,
        finished_at=2.0,
    )

    print_run_replay(build_replay_view(history, tool_records=[record]))

    output = recording_console.export_text()
    assert "› run command" in output
    assert "Bash · unknown_after_crash · provider=first_party · risk=runs_code" in output
    assert "tool · bash" not in output  # replay matches the live prefix-less format
    assert "crashed before the result was persisted" in output


def test_memory_replay_success_hides_completed_status_word(recording_console):
    # A successful call is "completed" in the journal and "ok" in the result;
    # neither status word reaches the replay line. provider/risk still show.
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    record = ToolInvocationRecord(
        invocation_id="run_1:step_1:call_1:1",
        run_id="run_1",
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "echo hi"},
        risk=RiskLevel.RUNS_CODE,
        provider="first_party",
        status=ToolInvocationStatus.COMPLETED,
        result=ToolResult(status="ok", text="hi\n[exit code: 0]"),
        created_at=1.0,
        updated_at=2.0,
        finished_at=2.0,
    )

    print_run_replay(build_replay_view(history, tool_records=[record]))

    output = recording_console.export_text()
    assert "Bash · provider=first_party · risk=runs_code" in output
    assert "tool · bash" not in output  # replay matches the live prefix-less format
    assert "completed" not in output
    assert "· ok" not in output


def test_replay_tool_status_line_styles_tool_name_with_label_tool():
    # The replay audit line must match the live tool-line grammar: the tool name
    # carries the slate-blue `label.tool` hue, separators/metadata stay muted —
    # not a uniformly grey line. Assert the style spans, not just plain text.
    from austere.app.views import ReplayToolResult
    from austere.tui.renderer import _replay_tool_status_line

    line = _replay_tool_status_line(
        ReplayToolResult(
            tool_name="bash",
            arguments={},
            display_arguments={},
            status="",
            text="",
            provider="first_party",
            risk="runs_code",
            status_detail="unknown_after_crash",
        )
    )
    assert line is not None
    assert line.plain == "Bash · unknown_after_crash · provider=first_party · risk=runs_code"
    spans = {(line.plain[s.start : s.end], str(s.style)) for s in line.spans}
    assert ("Bash", "label.tool") in spans
    # Everything except the tool name is muted; the tool hue is never on metadata.
    assert all(str(s.style) == "muted" for s in line.spans if line.plain[s.start : s.end] != "Bash")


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
