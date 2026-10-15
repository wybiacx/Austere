from __future__ import annotations

from austere.app.replay import build_replay_view
from austere.core.persistence import (
    GraphMetadata,
    RunCheckpoint,
    SQLiteRunStore,
    restore_run,
    snapshot_run,
)
from austere.core.runtime.event import Event, EventKind
from tests.helpers.sqlite_run_store import _make_run


def test_sqlite_run_store_round_trips_turn_finished_event(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("turn_finished_sqlite")
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "ok"},
            ts=300.0,
        )
    )
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    restored = restore_run(store.load(run.id))

    assert [event.kind for event in restored.events] == [EventKind.RUN_PAUSED, EventKind.TURN_FINISHED]
    turn_event = restored.events[-1]
    assert turn_event.step_id == ""
    assert turn_event.payload == {"duration_ms": 87000, "outcome": "ok"}
    assert turn_event.ts == 300.0


def test_sqlite_checkpoint_marker_carries_turn_finished_event(tmp_path):
    # turn N 的 turn_start checkpoint 在 turn N-1 的事件 append 之后创建，
    # rollback 恢复的快照必须携带既往轮次的 turn 完成标记。
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("turn_finished_marker")
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 5000, "outcome": "stopped"},
            ts=300.0,
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="cp_turn",
        sequence=1,
        kind="turn_start",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="next turn",
        created_at=10.0,
    )

    restored = restore_run(store.load_run_checkpoint(run.id, "cp_turn").snapshot)

    turn_events = [event for event in restored.events if event.kind is EventKind.TURN_FINISHED]
    assert [event.payload["outcome"] for event in turn_events] == ["stopped"]


def test_sqlite_run_store_round_trips_background_notified_events(tmp_path):
    # Both scopes are durable: the tool-batch channel emits step-scoped, the
    # begin_turn/wake channels run-scoped. restore_run merges step events back
    # into run.events, so replay sees both without scanning steps.
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("bg_notified_sqlite")
    payload = {"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]}
    step_scope = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="tools",
        kind=EventKind.BACKGROUND_TASK_NOTIFIED,
        payload=payload,
        ts=305.0,
    )
    run.state.steps[0].events.append(step_scope)
    run.events.append(step_scope)
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload=payload,
            ts=310.0,
        )
    )
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    restored = restore_run(store.load(run.id))

    notified = [event for event in restored.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert {event.step_id for event in notified} == {"", "step_1"}
    assert all(event.payload == payload for event in notified)
    step_events = [
        event for event in restored.state.steps[0].events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED
    ]
    assert len(step_events) == 1


def test_sqlite_run_store_round_trips_background_killed_events(tmp_path):
    # 用户 kill 气泡与完成通知同为 durable:resume/replay 后"用户杀了它"
    # 的痕迹不能凭空消失,否则回放里任务无声中断。
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("bg_killed_sqlite")
    payload = {
        "tasks": [
            {
                "kind": "shell",
                "task_id": "abc123def456",
                "label": "npm run watch",
                "uri": "austere://tool-output/bash-killed-abc.txt",
                "exit_code": -9,
            }
        ]
    }
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_KILLED,
            payload=payload,
            ts=310.0,
        )
    )
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    restored = restore_run(store.load(run.id))

    [killed] = [event for event in restored.events if event.kind is EventKind.BACKGROUND_TASK_KILLED]
    assert killed.payload == payload


def test_sqlite_run_store_round_trips_subagent_notified_events(tmp_path):
    # 子代理完成通知与后台 bash 通知同为 durable：回放要渲染完成块，
    # resume 后气泡不能凭空消失。
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("subagent_notified_sqlite")
    payload = {
        "tasks": [
            {
                "task_id": "cb65df0f",
                "status": "completed",
                "uri": "austere://subagent/cb65df0f.md",
                "task": "map the resource layer",
                "summary": "4 handlers",
                "cost": {},
            }
        ]
    }
    step_scope = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="tools",
        kind=EventKind.SUBAGENT_TASK_NOTIFIED,
        payload=payload,
        ts=305.0,
    )
    run.state.steps[0].events.append(step_scope)
    run.events.append(step_scope)
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.SUBAGENT_TASK_NOTIFIED,
            payload=payload,
            ts=310.0,
        )
    )
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    restored = restore_run(store.load(run.id))

    notified = [event for event in restored.events if event.kind is EventKind.SUBAGENT_TASK_NOTIFIED]
    assert {event.step_id for event in notified} == {"", "step_1"}
    assert all(event.payload == payload for event in notified)


def test_sqlite_run_store_round_trips_safety_reviewed_events(tmp_path):
    # 安全审查结论只在这个事件里：resume/rollback 后被审查过的调用仍要带着
    # `· dangerous`，回放按 invocation_id 把它挂回那次调用（D51）。
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("safety_reviewed_sqlite")
    payload = {"tool_call_id": "call-1", "invocation_id": "inv-1", "name": "bash", "verdict": "dangerous"}
    event = Event(
        run_id=run.id, step_id="step_1", node_id="tools", kind=EventKind.SAFETY_REVIEWED, payload=payload, ts=305.0
    )
    run.state.steps[0].events.append(event)
    run.events.append(event)
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    restored = restore_run(store.load(run.id))

    [reviewed] = [event for event in restored.events if event.kind is EventKind.SAFETY_REVIEWED]
    assert reviewed.payload == payload


def test_snapshot_paths_keep_step_scoped_durable_events_and_replay_branch(tmp_path):
    # save(snapshot) 与 save_run_checkpoint(快照路径,服务手动 /save 与
    # rollback)必须与 run-based autosave 路径持久化同一组 step-scope
    # durable 事件——否则同一个 run 从 checkpoint 恢复会从 event-backed
    # 回放翻到语义回放,与 autosave 恢复不一致。NODE_FAILED 属于
    # _REPLAY_EVENT_KINDS,是这次分支翻转的最小触发器。
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("snapshot_step_durable")
    failed = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="llm",
        kind=EventKind.NODE_FAILED,
        payload={"error": "RuntimeError: boom"},
        ts=305.0,
    )
    run.state.steps[0].events.append(failed)
    run.events.append(failed)
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    store.save(snapshot)
    restored = restore_run(store.load(run.id))
    assert any(event.kind is EventKind.NODE_FAILED for event in restored.state.steps[0].events)
    assert build_replay_view(restored).event_backed is True

    store.save_run_checkpoint(
        RunCheckpoint(
            checkpoint_id="cp_1",
            run_id=run.id,
            sequence=1,
            kind="manual_save",
            snapshot=snapshot,
            graph_metadata=snapshot.graph.metadata,
        )
    )
    from_checkpoint = restore_run(store.load_run_checkpoint(run.id, "cp_1").snapshot)
    assert any(event.kind is EventKind.NODE_FAILED for event in from_checkpoint.events)
    assert build_replay_view(from_checkpoint).event_backed is True


def test_sqlite_run_store_round_trips_mid_stream_retry_boundary(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("mid_stream_retry_sqlite")
    retrying = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="llm",
        kind=EventKind.LLM_RETRYING,
        payload={"phase": "mid_stream_after_delta", "attempt": 1, "delay_seconds": 0.0},
        ts=305.0,
    )
    failed = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="llm",
        kind=EventKind.NODE_FAILED,
        payload={"error": "LLMStreamInterrupted: partial"},
        ts=310.0,
    )
    run.state.steps[0].events.extend([retrying, failed])
    run.events.extend([retrying, failed])
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    snapshot_restored = restore_run(snapshot)

    store.save(snapshot)
    sqlite_restored = restore_run(store.load(run.id))

    for restored in (snapshot_restored, sqlite_restored):
        step_retrying = [event for event in restored.state.steps[0].events if event.kind is EventKind.LLM_RETRYING]
        run_retrying = [event for event in restored.events if event.kind is EventKind.LLM_RETRYING]
        assert len(step_retrying) == 1
        assert len(run_retrying) == 1
        assert step_retrying[0].payload == retrying.payload
        assert step_retrying[0].step_id == "step_1"

    snapshot_view = build_replay_view(snapshot_restored)
    sqlite_view = build_replay_view(sqlite_restored)
    assert snapshot_view.event_backed is True
    assert sqlite_view.event_backed is True
    replay_boundary_kinds = {EventKind.LLM_RETRYING, EventKind.NODE_FAILED}
    assert [
        (entry.event.kind, entry.event.payload)
        for entry in sqlite_view.entries
        if type(entry).__name__ == "ReplayEvent" and entry.event.kind in replay_boundary_kinds
    ] == [
        (entry.event.kind, entry.event.payload)
        for entry in snapshot_view.entries
        if type(entry).__name__ == "ReplayEvent" and entry.event.kind in replay_boundary_kinds
    ]


def test_sqlite_run_store_does_not_restore_tool_output_delta_events(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_live_delta")
    live_event = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="tools",
        kind=EventKind.TOOL_OUTPUT_DELTA,
        payload={"name": "bash", "stream": "stdout", "text": "unique-live-delta-output"},
        ts=201.0,
    )
    run.state.steps[0].events.append(live_event)
    run.events.append(live_event)

    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))
    restored = restore_run(store.load("run_live_delta"))

    assert all(event.kind != EventKind.TOOL_OUTPUT_DELTA for event in restored.events)
    assert all(event.kind != EventKind.TOOL_OUTPUT_DELTA for step in restored.state.steps for event in step.events)
    assert EventKind.RUN_PAUSED in {event.kind for event in restored.events}


def test_sqlite_restored_run_replay_synthesizes_events_when_only_durable_events_remain(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run("replay"))
    store.save(snapshot)
    run = restore_run(store.load("replay"))

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == [
        "ReplayUserPrompt",
        "ReplayEvent",
        "ReplayEvent",
        "ReplaySummary",
    ]
    assert [entry.event.kind for entry in view.entries if type(entry).__name__ == "ReplayEvent"] == [
        EventKind.TOOL_CALL_STARTED,
        EventKind.TOOL_CALL_COMPLETED,
    ]
    assert [event.kind for event in run.events] == [EventKind.RUN_PAUSED]
