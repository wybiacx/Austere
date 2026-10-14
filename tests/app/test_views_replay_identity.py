from __future__ import annotations

from dataclasses import replace

import pytest

from austere.app.replay import ReplayEvent, ReplayToolResult, build_replay_view
from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus


def _record(step: str, *, status=ToolInvocationStatus.COMPLETED, run_id="run_1"):
    return ToolInvocationRecord(
        invocation_id=f"{run_id}:{step}:call_1:1",
        run_id=run_id,
        step_id=step,
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="read_file",
        arguments={"file_path": "same.txt"},
        provider=step,
        status=status,
        result=ToolResult(status="denied" if status == ToolInvocationStatus.DENIED else "ok", text=step),
        created_at=1.0,
        updated_at=2.0,
        finished_at=2.0,
    )


def _events(run, records):
    return [
        entry.event for entry in build_replay_view(run, tool_records=records).entries if isinstance(entry, ReplayEvent)
    ]


@pytest.mark.parametrize(
    "terminal_kind", [EventKind.TOOL_CALL_COMPLETED, EventKind.TOOL_DENIED, EventKind.TOOL_INVOCATION_UNKNOWN]
)
@pytest.mark.parametrize("identity", ["invocation", "step"])
def test_event_replay_does_not_merge_same_call_id_from_other_steps(terminal_kind, identity):
    status = {
        EventKind.TOOL_CALL_COMPLETED: ToolInvocationStatus.COMPLETED,
        EventKind.TOOL_DENIED: ToolInvocationStatus.DENIED,
        EventKind.TOOL_INVOCATION_UNKNOWN: ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
    }[terminal_kind]
    old = _record("old", status=status)
    new = _record("new", status=status)
    payload = {"tool_call_id": new.tool_call_id, "name": new.tool_name, "status": new.result.status}
    if identity == "invocation":
        payload["invocation_id"] = new.invocation_id
    run = Run(id=old.run_id, history=HistoryStore())
    original = Event(
        run_id=run.id, step_id="new" if identity == "step" else "", node_id="tools", kind=terminal_kind, payload=payload
    )
    run.events.append(original)

    events = _events(run, [old, new])

    terminals = [event for event in events if event.kind == terminal_kind]
    assert len(terminals) == 2
    assert original in terminals
    assert any(event.payload.get("invocation_id") == old.invocation_id for event in terminals)


def test_ambiguous_legacy_unknown_event_does_not_hide_journal_records():
    old = _record("old")
    new = _record("new", status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH)
    run = Run(id=old.run_id, history=HistoryStore())
    original = Event(
        run_id=run.id,
        step_id="",
        node_id="tools",
        kind=EventKind.TOOL_INVOCATION_UNKNOWN,
        payload={"tool_call_id": "call_1", "name": "read_file"},
    )
    run.events.append(original)

    events = _events(run, [old, new])

    assert original in events
    assert sum(event.kind == EventKind.TOOL_CALL_COMPLETED for event in events) == 1
    assert sum(event.kind == EventKind.TOOL_INVOCATION_UNKNOWN for event in events) == 2
    assert {event.payload.get("invocation_id") for event in events} >= {old.invocation_id, new.invocation_id}


@pytest.mark.parametrize("event_backed", [False, True])
@pytest.mark.parametrize("identity", ["valid", "missing", "unknown"])
def test_history_replay_uses_invocation_identity_without_guessing_same_step_call(event_backed, identity):
    first = _record("same_step")
    second = replace(first, invocation_id="second-invocation", batch_index=1, provider="second")
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id=first.tool_call_id,
            tool_name=first.tool_name,
            arguments=first.arguments,
            result=ToolResult(status="ok", text="history result"),
            invocation_id={"valid": first.invocation_id, "missing": "", "unknown": "absent-invocation"}[identity],
        ),
        metadata=HistoryMetadata(run_id=first.run_id, step_id=first.step_id, node_id=first.node_id),
    )
    source = Run(id=first.run_id, history=history) if event_backed else history

    entries = build_replay_view(source, tool_records=[first, second]).entries

    expected = 2 if identity == "valid" else 3
    if event_backed:
        terminals = [
            entry.event
            for entry in entries
            if isinstance(entry, ReplayEvent) and entry.event.kind == EventKind.TOOL_CALL_COMPLETED
        ]
        assert len(terminals) == expected
        assert {event.payload.get("invocation_id") for event in terminals} >= {
            first.invocation_id,
            second.invocation_id,
        }
    else:
        tools = [entry for entry in entries if isinstance(entry, ReplayToolResult)]
        assert len(tools) == expected
        observation = next(entry for entry in tools if entry.text == "history result")
        assert observation.provider == (first.provider if identity == "valid" else "")


def test_unknown_invocation_id_never_falls_back_to_matching_call_id():
    record = _record("step")
    run = Run(id=record.run_id, history=HistoryStore())
    run.events.append(
        Event(
            run_id=run.id,
            step_id=record.step_id,
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={
                "invocation_id": "absent-invocation",
                "tool_call_id": record.tool_call_id,
                "name": record.tool_name,
                "status": "ok",
            },
        )
    )

    events = _events(run, [record])

    assert sum(event.kind == EventKind.TOOL_CALL_COMPLETED for event in events) == 2


@pytest.mark.parametrize("identity", ["invocation", "call", "legacy"])
@pytest.mark.parametrize("conflicting_scope", ["run_id", "node_id"])
def test_event_identity_never_crosses_an_explicit_scope(identity, conflicting_scope):
    record = _record("step")
    run = Run(id=record.run_id, history=HistoryStore())
    payload = {"name": record.tool_name, "arguments": record.arguments, "status": "ok"}
    if identity == "invocation":
        payload["invocation_id"] = record.invocation_id
    if identity != "legacy":
        payload["tool_call_id"] = record.tool_call_id
    event = Event(
        run_id=run.id,
        step_id=record.step_id,
        node_id=record.node_id,
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload=payload,
    )
    setattr(event, conflicting_scope, "another-scope")
    run.events.append(event)

    events = _events(run, [record])

    assert sum(event.kind == EventKind.TOOL_CALL_COMPLETED for event in events) == 2


def test_legacy_event_without_ids_does_not_cover_multiple_identical_calls():
    first = _record("step")
    second = replace(first, invocation_id="second-invocation", batch_index=1)
    run = Run(id=first.run_id, history=HistoryStore())
    original = Event(
        run_id=run.id,
        step_id=first.step_id,
        node_id=first.node_id,
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={"name": first.tool_name, "arguments": first.arguments, "status": "ok"},
    )
    run.events.append(original)

    events = _events(run, [first, second])

    assert sum(event.kind == EventKind.TOOL_CALL_COMPLETED for event in events) == 3
    assert original in events


def test_recovery_identity_survives_sqlite_roundtrip_without_hiding_earlier_call(tmp_path):
    def runtime():
        return AgentRuntimeV2(
            llm_config={},
            memory_enabled=False,
            skills_enabled=False,
            instruction_cwd=tmp_path,
            run_store_path=tmp_path / "runs",
        )

    original = runtime()
    original.save_run()
    old = _record("old", run_id=original.run.id)
    pending = _record("pending", run_id=original.run.id)
    for record in (old, pending):
        original.tool_journal.record_planned(replace(record, status=ToolInvocationStatus.PLANNED, result=None))
        original.tool_journal.record_started(record.invocation_id)
    original.tool_journal.record_finished(old.invocation_id, old.result)
    original.history.append_tool_observation(
        ToolObservation(
            tool_call_id=old.tool_call_id,
            tool_name=old.tool_name,
            arguments=old.arguments,
            result=old.result,
            invocation_id=old.invocation_id,
        ),
        metadata=HistoryMetadata(run_id=old.run_id, step_id=old.step_id, node_id=old.node_id),
    )
    original.save_run()

    for _ in range(2):
        restored = runtime()
        restored.load_run(original.run.id)
        unknown = [event for event in restored.run.events if event.kind == EventKind.TOOL_INVOCATION_UNKNOWN]
        assert len(unknown) == 1
        assert unknown[0].step_id == ""  # Recovery warnings have run scope and must remain durable.
        assert unknown[0].payload["invocation_id"] == pending.invocation_id
        records = restored.tool_journal.records_for_run(restored.run.id)
        events = _events(restored.run, records)
        assert sum(event.kind == EventKind.TOOL_INVOCATION_UNKNOWN for event in events) == 1
        completed = [event for event in events if event.kind == EventKind.TOOL_CALL_COMPLETED]
        assert len(completed) == 1
        assert completed[0].payload["invocation_id"] == old.invocation_id
        assert completed[0].payload["text"] == "old"
        restored.save_run()
