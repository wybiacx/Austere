from __future__ import annotations

from austere.app.replay import build_replay_view
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict


def test_semantic_replay_merges_turn_finished_events_in_ts_order():
    # SQLite 恢复的 run 只剩 durable 事件、走语义合成回放；持久化的 turn
    # 完成标记必须在这条路径上被合并进来，否则 resume 后就看不到了。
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
            kind=EventKind.RUN_COMPLETED,
            payload={},
            ts=3.0,
        )
    )
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "ok"},
            ts=4.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    kinds = [
        entry.event.kind if type(entry).__name__ == "ReplayEvent" else type(entry).__name__ for entry in view.entries
    ]
    # RUN_COMPLETED 不出现 → 证明走的是语义合成分支（TURN_FINISHED 不触发
    # event-backed 门），且 turn 标记按 ts 排在最后。
    assert kinds == ["ReplayUserPrompt", EventKind.TEXT_DELTA, EventKind.TURN_FINISHED]
    assert view.entries[-1].event.payload == {"duration_ms": 87000, "outcome": "ok"}


def test_replay_view_with_only_a_prompt_and_turn_finished_keeps_both():
    # D51: no fallback to a projection of its own — a run that synthesizes no
    # tool or text events still replays as its prompt and its turn marker,
    # the way it read live.
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    history.get(user_id).ts = 1.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 10, "outcome": "ok"},
            ts=2.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == ["ReplayUserPrompt", "ReplayEvent"]
    assert view.entries[1].event.kind == EventKind.TURN_FINISHED


def test_semantic_replay_merges_background_notified_events_both_scopes():
    # 语义分支合并后台通知事件:run scope(begin_turn/wake 通道)与 step
    # scope(工具批次通道,restore_run 已把 step 事件并回 run.events)都要
    # 出现,且按 ts 落位。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "run bench"}))
    history.get(user_id).ts = 1.0
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "bench done"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 4.0
    run = Run(id="run_1", history=history)
    payload = {"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]}
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload=payload,
            ts=2.0,
        )
    )
    run.events.append(
        Event(
            run_id="run_1",
            step_id="step_0",
            node_id="tools",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload=payload,
            ts=3.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    kinds = [
        entry.event.kind if type(entry).__name__ == "ReplayEvent" else type(entry).__name__ for entry in view.entries
    ]
    assert kinds == [
        "ReplayUserPrompt",
        EventKind.BACKGROUND_TASK_NOTIFIED,
        EventKind.BACKGROUND_TASK_NOTIFIED,
        EventKind.TEXT_DELTA,
    ]


def test_replay_view_with_only_background_notified_keeps_semantic_branch():
    # 与 TURN_FINISHED 不同:后台通知气泡是用户可见内容,自身即足以保住语义
    # 分支——整个 run 没有 assistant/工具合成条目时(rollback 剪掉 journal 后
    # 后台进程幸存、通知注入后又在输出前中止的角落)回退纯 history 回放会把
    # 气泡丢掉。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    history.get(user_id).ts = 1.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload={"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]},
            ts=2.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    kinds = [
        entry.event.kind if type(entry).__name__ == "ReplayEvent" else type(entry).__name__ for entry in view.entries
    ]
    assert kinds == ["ReplayUserPrompt", EventKind.BACKGROUND_TASK_NOTIFIED]


def test_replay_view_carries_background_killed_events():
    # 用户 kill 气泡与完成通知同属用户可见的 display marker:回放必须按 ts
    # 落位渲染,且自身足以保住 event-backed 语义分支。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    history.get(user_id).ts = 1.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_KILLED,
            payload={"tasks": [{"kind": "shell", "task_id": "abc", "label": "sleep 5", "uri": ""}]},
            ts=2.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    kinds = [
        entry.event.kind if type(entry).__name__ == "ReplayEvent" else type(entry).__name__ for entry in view.entries
    ]
    assert kinds == ["ReplayUserPrompt", EventKind.BACKGROUND_TASK_KILLED]


def test_event_backed_replay_passes_turn_finished_through():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "hi"}))
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="step_1",
            node_id="llm",
            kind=EventKind.TEXT_DELTA,
            payload={"text": "streamed"},
            ts=2.0,
        )
    )
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 500, "outcome": "stopped"},
            ts=3.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    events = [entry.event for entry in view.entries if type(entry).__name__ == "ReplayEvent"]
    assert [event.kind for event in events] == [EventKind.TEXT_DELTA, EventKind.TURN_FINISHED]


def test_semantic_replay_merges_subagent_notified_events():
    # 子代理完成通知与后台任务通知同待遇:持久化、按 ts 并入语义回放,
    # 且自身即足以保住语义分支(气泡是用户可见内容)。
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "explore the repo"}))
    history.get(user_id).ts = 1.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="",
            node_id="",
            kind=EventKind.SUBAGENT_TASK_NOTIFIED,
            payload={"tasks": [{"task_id": "ab12cd34ef56", "status": "completed"}]},
            ts=2.0,
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    kinds = [
        entry.event.kind if type(entry).__name__ == "ReplayEvent" else type(entry).__name__ for entry in view.entries
    ]
    assert kinds == ["ReplayUserPrompt", EventKind.SUBAGENT_TASK_NOTIFIED]


def _reviewed(invocation_id: str, verdict: str, *, ts: float) -> Event:
    return Event(
        run_id="run_1",
        step_id="step_1",
        node_id="tools",
        kind=EventKind.SAFETY_REVIEWED,
        payload={"tool_call_id": "", "invocation_id": invocation_id, "name": "bash", "verdict": verdict},
        ts=ts,
    )


def test_semantic_replay_weaves_safety_verdict_between_call_and_outcome():
    # A synthesized call's STARTED and outcome share the history item's ts,
    # and the verdict was recorded earlier than both. Live order is started →
    # reviewed → outcome; sorting by the verdict's own ts would put it ahead
    # of the call it judged. A verdict with no call to land on is dropped.
    history = HistoryStore()
    item_id = history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "rm -rf build"},
            result=ToolResult(status="ok", text="done"),
            invocation_id="inv_1",
        ),
        metadata=HistoryMetadata(run_id="run_1", step_id="step_1", node_id="tools"),
    )
    history.get(item_id).ts = 10.0
    run = Run(id="run_1", history=history)
    run.events.append(_reviewed("inv_1", "dangerous", ts=5.0))
    run.events.append(_reviewed("inv_gone", "uncertain", ts=6.0))

    kinds = [entry.event.kind for entry in build_replay_view(run).entries]

    assert kinds == [EventKind.TOOL_CALL_STARTED, EventKind.SAFETY_REVIEWED, EventKind.TOOL_CALL_COMPLETED]
    reviewed = build_replay_view(run).entries[1].event
    assert reviewed.payload["verdict"] == "dangerous"
    assert reviewed.ts == 10.0


def test_semantic_replay_keeps_llm_retry_notices_in_ts_order():
    # LLM_RETRYING is durable and printed live; a restored run shows it ahead
    # of the reply that was retried.
    history = HistoryStore()
    user_id = history.append_message(llm_from_dict({"role": "user", "content": "hi"}))
    history.get(user_id).ts = 1.0
    assistant_id = history.append_message(
        llm_from_dict({"role": "assistant", "content": "hello"}),
        metadata=node_metadata("run_1", "llm", "step_1"),
    )
    history.get(assistant_id).ts = 3.0
    run = Run(id="run_1", history=history)
    run.events.append(
        Event(
            run_id="run_1",
            step_id="step_1",
            node_id="llm",
            kind=EventKind.LLM_RETRYING,
            payload={"attempt": 1, "max_retries": 3, "delay_seconds": 2},
            ts=2.0,
        )
    )

    entries = build_replay_view(run).entries

    assert [getattr(entry, "event", None) and entry.event.kind for entry in entries[1:]] == [
        EventKind.LLM_RETRYING,
        EventKind.TEXT_DELTA,
    ]
