from __future__ import annotations

from austere.app.views import build_replay_view
from austere.core.context.history_metadata import node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.providers import RiskLevel
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.stream import print_run_replay
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.tui_styles import fg_sgr

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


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


def test_history_replay_preserves_repeated_plan_entry_display_metadata(recording_console):
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="enter_plan_mode",
            arguments={"task": "Replace the current task"},
            result=ToolResult(
                status="ok",
                text="Already in plan mode. Continue the current plan.",
                data={"entered": False},
                display_metadata={"plan_entry": "already_active"},
            ),
        )
    )

    print_run_replay(build_replay_view(history))

    output = recording_console.export_text()
    assert output.count("EnterPlanMode") == 1
    assert "already in plan mode; continue the current plan" in output
    assert "Replace the current task" not in output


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


def test_replayed_summary_heading_is_muted_not_warning(recording_console):
    # 回放里的 summary 段头与 /messages 的标签同口径——muted，
    # 不再借 warning 的琥珀。
    history = HistoryStore()
    history.append_summary("早前对话已压缩成摘要。")

    print_run_replay(build_replay_view(history))

    ansi = recording_console.export_text(styles=True)
    summary_line = next(line for line in ansi.splitlines() if "summary" in line)
    assert fg_sgr("muted") + "summary" in summary_line
    assert fg_sgr("warning") not in summary_line


def test_replay_tool_status_line_styles_tool_name_with_label_tool():
    # The replay audit line must match the live tool-line grammar: the tool name
    # carries the slate-blue `label.tool` hue, separators/metadata stay muted —
    # not a uniformly grey line. Assert the style spans, not just plain text.
    from austere.app.views import ReplayToolResult
    from austere.tui.screens.replay import _replay_tool_status_line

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
