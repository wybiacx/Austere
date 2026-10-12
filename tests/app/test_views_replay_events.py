from __future__ import annotations

from austere.app.views import (
    build_replay_view,
)
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.persistence import GraphMetadata, restore_run, snapshot_run
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.providers import RiskLevel
from tests.helpers.app_views import (
    _runtime,
)
from tests.helpers.llm_messages import llm_from_dict


def test_replay_renders_steer_from_history_not_its_live_event(tmp_path):
    runtime = _runtime(tmp_path)
    first = runtime.history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    runtime.history.get(first).ts = 1.0
    steer = runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "also profile"}),
        metadata=HistoryMetadata(steer=True),
    )
    runtime.history.get(steer).ts = 3.0
    run = Run(id="run_1", history=runtime.history)
    run.events.append(
        Event(run_id="run_1", step_id="s1", node_id="llm", kind=EventKind.TEXT_DELTA, payload={"text": "ok"}, ts=2.0)
    )
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.USER_STEERED,
            payload={"steer_id": "x", "text": "also profile"},
            ts=3.0,
        )
    )

    view = build_replay_view(run)

    prompts = [entry for entry in view.entries if type(entry).__name__ == "ReplayUserPrompt"]
    assert [(entry.text, entry.steer) for entry in prompts] == [("run bench", False), ("also profile", True)]
    assert not any(
        type(entry).__name__ == "ReplayEvent" and entry.event.kind is EventKind.USER_STEERED for entry in view.entries
    )


def test_replay_view_prefers_run_events_over_step_events(tmp_path):
    runtime = _runtime(tmp_path)
    user_id = runtime.history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    runtime.history.get(user_id).ts = 1.0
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
    run = Run(id="run_1", history=runtime.history)
    run.events.append(run_event)
    run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(),
            output=StepOutput(text="from step events"),
            usage=Usage(),
            events=[step_event],
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == ["ReplayUserPrompt", "ReplayEvent"]
    assert view.entries[1].event.payload["text"] == "from run events"


def _stream_event(kind: EventKind, payload: dict, ts: float, step_id: str = "step_1") -> Event:
    return Event(run_id="run_1", step_id=step_id, node_id="llm", kind=kind, payload=payload, ts=ts)


def _replay_delta_texts(view) -> list[str]:
    return [
        entry.event.payload.get("text")
        for entry in view.entries
        if type(entry).__name__ == "ReplayEvent" and entry.event.kind == EventKind.TEXT_DELTA
    ]


def test_replay_drops_deltas_discarded_by_mid_stream_retry():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "go"}))
    history.get(user_id).ts = 0.5
    final_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "final answer"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(final_id).ts = 4.0
    run = Run(id="run_1", history=history)
    run.events.extend(
        [
            _stream_event(EventKind.TEXT_DELTA, {"text": "discarded partial"}, 1.0),
            _stream_event(EventKind.THINKING_DELTA, {"text": "discarded thinking"}, 1.5),
            _stream_event(
                EventKind.LLM_RETRYING,
                {"phase": "mid_stream_after_delta", "attempt": 1, "delay_seconds": 5.0},
                2.0,
            ),
            _stream_event(EventKind.TEXT_DELTA, {"text": "final answer"}, 3.0),
        ]
    )

    live_view = build_replay_view(run)

    # The live-process replay must not concatenate the discarded attempt.
    assert _replay_delta_texts(live_view) == ["final answer"]

    # And the persisted-then-restored replay reaches the same transcript, so
    # the same run cannot tell two different stories.
    restored = restore_run(
        snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    )
    restored_view = build_replay_view(restored)
    assert _replay_delta_texts(restored_view) == ["final answer"]


def test_replay_keeps_last_attempt_deltas_after_mid_stream_exhaustion():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "go"}))
    history.get(user_id).ts = 0.5
    run = Run(id="run_1", history=history)
    run.events.extend(
        [
            _stream_event(EventKind.TEXT_DELTA, {"text": "attempt one"}, 1.0),
            _stream_event(
                EventKind.LLM_RETRYING,
                {"phase": "mid_stream_after_delta", "attempt": 1, "delay_seconds": 5.0},
                2.0,
            ),
            # The final attempt's partial survives (it is what history keeps
            # via the stream-interrupted pause).
            _stream_event(EventKind.TEXT_DELTA, {"text": "attempt two partial"}, 3.0),
        ]
    )

    view = build_replay_view(run)

    assert _replay_delta_texts(view) == ["attempt two partial"]


def test_replay_pre_delta_retry_event_drops_nothing():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "go"}))
    history.get(user_id).ts = 0.5
    run = Run(id="run_1", history=history)
    run.events.extend(
        [
            _stream_event(
                EventKind.LLM_RETRYING,
                {"phase": "stream_setup_or_pre_delta", "attempt": 1, "delay_seconds": 1.0},
                1.0,
            ),
            _stream_event(EventKind.TEXT_DELTA, {"text": "answer"}, 2.0),
        ]
    )

    view = build_replay_view(run)

    assert _replay_delta_texts(view) == ["answer"]


def test_replay_view_empty_tool_records_preserves_event_backed_replay():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "ship"}))
    history.get(user_id).ts = 0.5
    run = Run(id="run_1", history=history)
    event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "running"},
        ts=1.0,
    )
    run.events.append(event)

    view = build_replay_view(run, tool_records=[])

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == ["ReplayUserPrompt", "ReplayEvent"]


def test_replay_view_tool_records_do_not_disable_real_event_replay():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "ship"}))
    history.get(user_id).ts = 0.5
    run = Run(id="run_1", history=history)
    event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "running"},
        ts=1.0,
    )
    run.events.append(event)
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
        result=ToolResult(status="ok", text="hi"),
        created_at=1.5,
        updated_at=2.0,
        finished_at=2.0,
    )

    view = build_replay_view(run, tool_records=[record])

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == [
        "ReplayUserPrompt",
        "ReplayEvent",
        "ReplayEvent",
        "ReplayEvent",
    ]
    assert view.entries[1].event.payload["text"] == "running"
    assert [view.entries[index].event.kind for index in (2, 3)] == [
        EventKind.TOOL_CALL_STARTED,
        EventKind.TOOL_CALL_COMPLETED,
    ]
    assert view.entries[3].event.payload["text"] == "hi"


def test_replay_view_event_backed_replay_includes_uncovered_journal_unknown_record():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "ship"}))
    history.get(user_id).ts = 0.5
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="step_1",
            node_id="llm",
            kind=EventKind.TEXT_DELTA,
            payload={"text": "running"},
            ts=1.0,
        )
    )
    record = ToolInvocationRecord(
        invocation_id="run_1:step_tools:call_1:1",
        run_id="run_1",
        step_id="step_tools",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "touch x"},
        risk=RiskLevel.RUNS_CODE,
        provider="first_party",
        status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
        created_at=1.5,
        updated_at=2.0,
        finished_at=2.0,
    )

    view = build_replay_view(run, tool_records=[record])

    assert view.event_backed is True
    events = [entry.event for entry in view.entries if type(entry).__name__ == "ReplayEvent"]
    assert [event.kind for event in events] == [EventKind.TEXT_DELTA, EventKind.TOOL_INVOCATION_UNKNOWN]
    assert events[1].payload["name"] == "bash"
    assert events[1].payload["risk"] == "runs_code"


def test_replay_view_event_backed_replay_does_not_duplicate_covered_tool_record():
    history = HistoryStore()
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="step_tools",
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={"name": "bash", "arguments": {"command": "echo hi"}, "status": "ok", "text": "hi"},
            ts=1.0,
        )
    )
    record = ToolInvocationRecord(
        invocation_id="run_1:step_tools:call_1:1",
        run_id="run_1",
        step_id="step_tools",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "echo hi"},
        risk=RiskLevel.RUNS_CODE,
        provider="first_party",
        status=ToolInvocationStatus.COMPLETED,
        result=ToolResult(status="ok", text="hi"),
        created_at=1.0,
        updated_at=1.0,
        finished_at=1.0,
    )

    view = build_replay_view(run, tool_records=[record])

    events = [entry.event for entry in view.entries if type(entry).__name__ == "ReplayEvent"]
    assert [event.kind for event in events] == [EventKind.TOOL_CALL_COMPLETED]


def test_replay_view_event_backed_replay_only_adds_missing_tool_terminal_event():
    history = HistoryStore()
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="step_tools",
            node_id="tools",
            kind=EventKind.TOOL_CALL_STARTED,
            payload={"name": "bash", "arguments": {"command": "echo hi"}},
            ts=1.0,
        )
    )
    record = ToolInvocationRecord(
        invocation_id="run_1:step_tools:call_1:1",
        run_id="run_1",
        step_id="step_tools",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "echo hi"},
        risk=RiskLevel.RUNS_CODE,
        provider="first_party",
        status=ToolInvocationStatus.COMPLETED,
        result=ToolResult(status="ok", text="hi"),
        created_at=1.0,
        updated_at=2.0,
        finished_at=2.0,
    )

    view = build_replay_view(run, tool_records=[record])

    events = [entry.event for entry in view.entries if type(entry).__name__ == "ReplayEvent"]
    assert [event.kind for event in events] == [EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED]
    assert events[0] is run.events[0]
    assert events[1].payload["text"] == "hi"


def test_replay_view_synthesizes_events_when_events_are_only_durable_state_markers():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    history.append_message(
        llm_from_dict({"role": "assistant", "content": "bench done"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.RUN_COMPLETED,
            payload={},
            ts=2.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == ["ReplayUserPrompt", "ReplayEvent"]
    event = view.entries[1].event
    assert event.kind == EventKind.TEXT_DELTA
    assert event.node_id == "llm"
    assert event.step_id == "step_1"
    assert event.payload["text"] == "bench done"


def test_event_backed_replay_synthesizes_assistant_text_when_only_node_failed_event_remains():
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

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == [
        "ReplayUserPrompt",
        "ReplayEvent",
        "ReplayEvent",
    ]
    synthesized, failed = (entry.event for entry in view.entries[1:])
    assert synthesized.kind == EventKind.TEXT_DELTA
    assert synthesized.step_id == "step_1"
    assert synthesized.payload["text"] == "fix looks good"
    assert failed.kind == EventKind.NODE_FAILED


def test_event_backed_replay_does_not_duplicate_assistant_text_when_step_has_text_delta():
    history = HistoryStore()
    history.append_message(
        llm_from_dict({"role": "assistant", "content": "already streamed"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    run = Run(id="run_1", history=history)
    run.events.extend(
        [
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.TEXT_DELTA,
                payload={"text": "already streamed"},
                ts=1.0,
            ),
            Event(
                run_id="run_1",
                step_id="step_failed",
                node_id="llm",
                kind=EventKind.NODE_FAILED,
                payload={"error": "LLMRetryExhaustedError: connection error"},
                ts=2.0,
            ),
        ]
    )

    view = build_replay_view(run)

    events = [entry.event for entry in view.entries if type(entry).__name__ == "ReplayEvent"]
    assert [event.kind for event in events] == [EventKind.TEXT_DELTA, EventKind.NODE_FAILED]
    assert [event.payload.get("text") for event in events].count("already streamed") == 1


def test_event_backed_replay_content_event_does_not_block_assistant_text_synthesis():
    history = HistoryStore()
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "content event is not replayed"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 1.5
    run = Run(id="run_1", history=history)
    run.events.extend(
        [
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.CONTENT,
                payload={"text": "content event is not replayed"},
                ts=1.0,
            ),
            Event(
                run_id="run_1",
                step_id="step_failed",
                node_id="llm",
                kind=EventKind.NODE_FAILED,
                payload={"error": "LLMRetryExhaustedError: connection error"},
                ts=2.0,
            ),
        ]
    )

    view = build_replay_view(run)

    events = [entry.event for entry in view.entries if type(entry).__name__ == "ReplayEvent"]
    assert [event.kind for event in events] == [EventKind.CONTENT, EventKind.TEXT_DELTA, EventKind.NODE_FAILED]
    assert events[1].payload["text"] == "content event is not replayed"


def test_replay_view_projects_approved_plan_from_event_backed_run():
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "ship it"}))
    history.get(user_id).ts = 1.0
    approved_content = "The user approved this plan. Execute the task according to the approved plan:\n\nPlan\n1. Build"
    approved_id = history.append_message(
        llm_from_dict({"role": "user", "content": approved_content}),
        metadata=HistoryMetadata(plan_approved=True, approved_plan="Plan\n1. Build"),
    )
    history.get(approved_id).ts = 3.0
    event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "running"},
        ts=2.0,
    )
    run = Run(id="run_1", history=history)
    run.events.append(event)

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == [
        "ReplayUserPrompt",
        "ReplayEvent",
        "ReplayApprovedPlan",
    ]
    assert view.entries[2].text == "Plan\n1. Build"
