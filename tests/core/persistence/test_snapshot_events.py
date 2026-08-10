from __future__ import annotations

import json

from austere.core.persistence import (
    restore_run,
    snapshot_from_dict,
    snapshot_run,
    snapshot_to_dict,
)
from austere.core.persistence.codec import _encode_event
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.persistence_snapshot import _make_run


def test_m5_snapshot_filters_live_only_events_from_steps_and_top_level():
    run = _make_run()
    secret_marker = "unique-live-delta-output"
    live_step_events = [
        Event(
            run_id=run.id,
            step_id="step_2",
            node_id="tools",
            kind=EventKind.TOOL_OUTPUT_DELTA,
            payload={"name": "bash", "stream": "stdout", "text": secret_marker},
            ts=124.0,
        ),
        Event(
            run_id=run.id,
            step_id="step_2",
            node_id="llm",
            kind=EventKind.TEXT_DELTA,
            payload={"text": "live text"},
            ts=125.0,
        ),
        Event(
            run_id=run.id,
            step_id="step_2",
            node_id="llm",
            kind=EventKind.THINKING_DELTA,
            payload={"text": "live thinking"},
            ts=126.0,
        ),
    ]
    graph_live_event = Event(
        run_id=run.id,
        step_id="",
        node_id="",
        kind=EventKind.TOOL_OUTPUT_DELTA,
        payload={"name": "bash", "stream": "stdout", "text": "graph-live-output"},
        ts=127.0,
    )
    run.state.steps[0].events.extend(live_step_events)
    run.events.extend([*live_step_events, graph_live_event])

    encoded = snapshot_to_dict(snapshot_run(run))
    encoded_text = json.dumps(encoded)

    assert secret_marker not in encoded_text
    assert "graph-live-output" not in encoded_text
    assert EventKind.TOOL_OUTPUT_DELTA.value not in encoded_text
    assert EventKind.TEXT_DELTA.value not in encoded_text
    assert EventKind.THINKING_DELTA.value not in encoded_text
    assert [event["kind"] for event in encoded["steps"][0]["events"]] == [EventKind.TOOL_CALL_COMPLETED.value]


def test_m5_snapshot_does_not_double_store_step_scoped_events():
    run = _make_run()
    run_completed = Event(
        run_id="run_m5",
        step_id="",
        node_id="",
        kind=EventKind.RUN_COMPLETED,
        payload={},
        ts=200.0,
    )
    run.events.append(run_completed)

    snapshot = snapshot_run(run)

    # Top-level events must only contain graph-level events (step_id == "").
    # Step-scoped events live inside their owning Step.
    assert [event["kind"] for event in snapshot.events] == [EventKind.RUN_COMPLETED.value]
    assert all(not event["step_id"] for event in snapshot.events)

    restored = restore_run(snapshot)
    kinds = [event.kind for event in restored.events]
    assert EventKind.TOOL_CALL_COMPLETED in kinds  # came from step.events
    assert EventKind.RUN_COMPLETED in kinds  # came from top-level
    assert kinds.count(EventKind.TOOL_CALL_COMPLETED) == 1  # no duplication


def test_m5_snapshot_round_trips_turn_finished_event():
    run = _make_run()
    run.events.append(
        Event(
            run_id="run_m5",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "error"},
            ts=300.0,
        )
    )

    snapshot = snapshot_run(run)
    assert EventKind.TURN_FINISHED.value in [event["kind"] for event in snapshot.events]

    restored = restore_run(snapshot)
    turn_events = [event for event in restored.events if event.kind is EventKind.TURN_FINISHED]
    assert len(turn_events) == 1
    assert turn_events[0].step_id == ""
    assert turn_events[0].payload == {"duration_ms": 87000, "outcome": "error"}
    assert turn_events[0].ts == 300.0


def test_m5_snapshot_round_trips_background_notified_event():
    run = _make_run()
    payload = {"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]}
    run.events.append(
        Event(
            run_id="run_m5",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload=payload,
            ts=301.0,
        )
    )

    snapshot = snapshot_run(run)
    assert EventKind.BACKGROUND_TASK_NOTIFIED.value in [event["kind"] for event in snapshot.events]

    restored = restore_run(snapshot)
    notified = [event for event in restored.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert len(notified) == 1
    assert notified[0].payload == payload
    assert notified[0].ts == 301.0


def test_m5_restore_skips_unknown_event_kinds():
    # 未来版本新增的 EventKind 不应让旧版本整个 run 不可加载。
    snapshot = snapshot_to_dict(snapshot_run(_make_run()))
    snapshot["events"] = [
        {
            "run_id": "run_m5",
            "step_id": "",
            "node_id": "",
            "kind": "kind_from_the_future",
            "payload": {},
            "ts": 1.0,
        }
    ]
    snapshot["steps"][0]["events"].append(
        {
            "run_id": "run_m5",
            "step_id": "step_1",
            "node_id": "tools",
            "kind": "another_future_kind",
            "payload": {},
            "ts": 2.0,
        }
    )
    # 损坏快照：kind 缺失同样降级跳过，而不是 KeyError 炸掉整个 run。
    snapshot["events"].append(
        {
            "run_id": "run_m5",
            "step_id": "",
            "node_id": "",
            "payload": {},
            "ts": 3.0,
        }
    )

    restored = restore_run(snapshot)

    assert all(event.kind in set(EventKind) for event in restored.events)
    assert all(event.kind in set(EventKind) for step in restored.state.steps for event in step.events)


def test_m5_restore_is_backwards_compatible_with_legacy_full_event_list():
    # Build a snapshot dict in the legacy shape (every event at top level,
    # including step-scoped ones) and assert restore_run does not duplicate.
    snapshot = snapshot_run(_make_run())
    legacy_dict = snapshot_to_dict(snapshot)
    step_event_data = legacy_dict["steps"][0]["events"][0]
    legacy_dict["events"] = [step_event_data]  # mimic old codec output

    restored = restore_run(legacy_dict)
    kinds = [event.kind for event in restored.events]
    assert kinds.count(EventKind.TOOL_CALL_COMPLETED) == 1


def test_display_diff_persists_on_tool_result_and_completed_event():
    from austere.core.persistence.codec import _decode_tool_result, _encode_tool_result

    # display_diff round-trips through the ToolResult codec (history + journal).
    result = ToolResult(status="ok", text="Successfully updated x.py: 3 -> 3 chars", display_diff="-old\n+new")
    restored = _decode_tool_result(_encode_tool_result(result))
    assert restored.display_diff == "-old\n+new"
    assert restored.text == "Successfully updated x.py: 3 -> 3 chars"

    # The completed event carries display_diff and it is NOT stripped at the
    # persistence boundary (unlike the old transient preview), so event-backed
    # replay renders the diff.
    event = Event(
        run_id="run-1",
        step_id="step-1",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={
            "name": "update_file",
            "status": "ok",
            "text": "Successfully updated x.py: 3 -> 3 chars",
            "display_diff": "-old\n+new",
        },
    )
    encoded = _encode_event(event)
    assert encoded["payload"]["display_diff"] == "-old\n+new"


def test_m5_subagent_progress_is_live_only_and_notified_round_trips():
    run = _make_run()
    progress = Event(
        run_id=run.id,
        step_id="",
        node_id="",
        kind=EventKind.SUBAGENT_PROGRESS,
        payload={"task_id": "aaaabbbbcccc", "phase": "tool_call", "action": "→ read_file(a.py)"},
        ts=130.0,
    )
    notified = Event(
        run_id=run.id,
        step_id="",
        node_id="",
        kind=EventKind.SUBAGENT_TASK_NOTIFIED,
        payload={"tasks": [{"task_id": "aaaabbbbcccc", "status": "completed"}]},
        ts=131.0,
    )
    run.events.extend([progress, notified])

    encoded = snapshot_to_dict(snapshot_run(run))
    encoded_text = json.dumps(encoded)

    # 进度事件 live-only(正常路径根本不入 run.events,这里是防御回归);
    # 完成通知事件持久化,回放渲染完成块。
    assert EventKind.SUBAGENT_PROGRESS.value not in encoded_text
    assert EventKind.SUBAGENT_TASK_NOTIFIED.value in encoded_text
    restored = restore_run(snapshot_from_dict(encoded))
    persisted_kinds = [event.kind for event in restored.events]
    assert EventKind.SUBAGENT_PROGRESS not in persisted_kinds
    assert EventKind.SUBAGENT_TASK_NOTIFIED in persisted_kinds
