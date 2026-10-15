from __future__ import annotations

from austere.app.replay import ReplayEvent, ReplayUserPrompt, build_replay_view
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.providers import RiskLevel
from tests.helpers.llm_messages import llm_from_dict


def _events(view):
    return [entry.event for entry in view.entries if isinstance(entry, ReplayEvent)]


def test_history_replay_matches_tool_results_to_journal_records():
    # A bare history is synthesized into live events (D51); the journal record
    # lends the call its identity, while the text stays what history recorded.
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "inspect"}))
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo hi"},
            result=ToolResult(status="ok", text="hi"),
        )
    )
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
        result=ToolResult(status="ok", text="journal text"),
        created_at=1.0,
        updated_at=2.0,
        finished_at=2.0,
    )

    view = build_replay_view(history, tool_records=[record])

    assert view.event_backed is True
    assert isinstance(view.entries[0], ReplayUserPrompt)
    started, completed = _events(view)
    assert (started.kind, completed.kind) == (EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED)
    assert completed.payload["invocation_id"] == record.invocation_id
    assert completed.payload["text"] == "hi"


def test_replay_view_carries_tool_display_payloads():
    # display_diff (unified diff) and display_metadata (tool-specific display
    # payload, e.g. exit_plan_mode's approved plan) ride the synthesized
    # completion so history-backed replay renders the same detail as live.
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "plan it"}))
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="exit_plan_mode",
            arguments={},
            result=ToolResult(
                status="ok",
                text="The approved plan is saved at austere://plans/plan-fix.md",
                display_metadata={"plan_document": "# Plan\n1. Do it\n"},
            ),
        )
    )

    view = build_replay_view(history, tool_records=[])

    completed = _events(view)[-1]
    assert completed.kind == EventKind.TOOL_CALL_COMPLETED
    assert completed.payload["display_metadata"] == {"plan_document": "# Plan\n1. Do it\n"}


def test_run_replay_view_synthesizes_tool_lifecycle_events_from_memory_and_journal():
    history = HistoryStore()
    ok_id = history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_ok",
            tool_name="read_file",
            arguments={"file_path": "a.txt"},
            result=ToolResult(status="ok", text="file text"),
        ),
        metadata=node_metadata("run_1", "tools", "step_ok"),
    )
    history.get(ok_id).ts = 1.0
    denied_id = history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_denied",
            tool_name="bash",
            arguments={"command": "rm x"},
            result=ToolResult(status="denied", text="not allowed"),
        ),
        metadata=node_metadata("run_1", "tools", "step_denied"),
    )
    history.get(denied_id).ts = 2.0
    record = ToolInvocationRecord(
        invocation_id="run_1:step_unknown:call_unknown:1",
        run_id="run_1",
        step_id="step_unknown",
        node_id="tools",
        tool_call_id="call_unknown",
        batch_index=0,
        tool_name="write_file",
        arguments={"file_path": "a.txt"},
        risk=RiskLevel.WRITES_FS,
        provider="first_party",
        status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
        created_at=3.0,
        updated_at=4.0,
        finished_at=4.0,
    )
    run = Run(id="run_1", history=history)

    view = build_replay_view(run, tool_records=[record])

    assert view.event_backed is True
    events = [entry.event for entry in view.entries if type(entry).__name__ == "ReplayEvent"]
    assert [event.kind for event in events] == [
        EventKind.TOOL_CALL_STARTED,
        EventKind.TOOL_CALL_COMPLETED,
        EventKind.TOOL_CALL_STARTED,
        EventKind.TOOL_DENIED,
        EventKind.TOOL_INVOCATION_UNKNOWN,
    ]
    assert events[0].payload["name"] == "read_file"
    assert events[3].payload["text"] == "not allowed"
    assert events[4].payload["risk"] == "writes_fs"


def test_replay_view_matches_journal_records_by_step_and_tool_call_id():
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo old"},
            result=ToolResult(status="ok", text="old"),
        ),
        metadata=HistoryMetadata(step_id="step_old"),
    )
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo new"},
            result=ToolResult(status="ok", text="new"),
        ),
        metadata=HistoryMetadata(step_id="step_new"),
    )
    old_record = ToolInvocationRecord(
        invocation_id="run_1:step_old:call_1:1",
        run_id="run_1",
        step_id="step_old",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "echo old"},
        risk=RiskLevel.READS_FS,
        provider="old_provider",
        status=ToolInvocationStatus.COMPLETED,
        created_at=1.0,
        updated_at=2.0,
        finished_at=2.0,
    )
    new_record = ToolInvocationRecord(
        invocation_id="run_1:step_new:call_1:1",
        run_id="run_1",
        step_id="step_new",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "echo new"},
        risk=RiskLevel.RUNS_CODE,
        provider="new_provider",
        status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
        created_at=3.0,
        updated_at=4.0,
        finished_at=4.0,
    )

    view = build_replay_view(history, tool_records=[old_record, new_record])

    by_invocation = {}
    for event in _events(view):
        by_invocation.setdefault(event.payload["invocation_id"], []).append(event.kind)
    assert by_invocation[old_record.invocation_id] == [EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED]
    assert by_invocation[new_record.invocation_id] == [EventKind.TOOL_INVOCATION_UNKNOWN]
    unknown = next(event for event in _events(view) if event.kind == EventKind.TOOL_INVOCATION_UNKNOWN)
    assert unknown.payload["risk"] == "runs_code"


def test_replay_view_does_not_guess_duplicate_tool_call_id_without_step_id():
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo old"},
            result=ToolResult(status="ok", text="old"),
        )
    )
    records = [
        ToolInvocationRecord(
            invocation_id=f"run_1:step_{index}:call_1:1",
            run_id="run_1",
            step_id=f"step_{index}",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": f"echo {index}"},
            risk=RiskLevel.RUNS_CODE,
            provider=f"provider_{index}",
            status=ToolInvocationStatus.COMPLETED,
            created_at=float(index),
            updated_at=float(index),
            finished_at=float(index),
        )
        for index in (1, 2)
    ]

    view = build_replay_view(history, tool_records=records)

    # Without a step to pin it, the result is not attributed to either record.
    started, completed = _events(view)
    assert completed.payload["text"] == "old"
    assert completed.payload["invocation_id"] == ""


def test_replay_view_includes_journal_only_unknown_tool_records():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "write"}))
    history.get(user_id).ts = 1.0
    record = ToolInvocationRecord(
        invocation_id="run_1:step_1:call_1:1",
        run_id="run_1",
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="write_file",
        arguments={"file_path": "a.txt"},
        risk=RiskLevel.WRITES_FS,
        provider="first_party",
        status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
        created_at=2.0,
        updated_at=3.0,
        finished_at=3.0,
    )

    view = build_replay_view(history, tool_records=[record])

    assert isinstance(view.entries[0], ReplayUserPrompt)
    (unknown,) = _events(view)
    assert unknown.kind == EventKind.TOOL_INVOCATION_UNKNOWN
    assert unknown.payload["name"] == "write_file"
    assert unknown.payload["risk"] == "writes_fs"
