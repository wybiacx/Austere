from __future__ import annotations

from pathlib import Path

from austere.app.attachments import AttachmentSpec, ingest_user_attachments
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import (
    ReplayEviction,
    RollbackDraft,
    build_messages_view,
    build_replay_view,
    build_resume_candidates_view,
    build_rollback_draft,
    build_runs_view,
    build_stats_view,
    build_summary_view,
    build_task_panel_view,
    build_tools_view,
)
from austere.core.context.eviction import EvictionRecord
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.human import HumanStateKey
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.providers import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict


def _runtime(tmp_path: Path) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    provider = LocalToolProvider()
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}},
        lambda command: command,
        risk=RiskLevel.RUNS_CODE,
    )
    runtime.executor = ToolExecutor(provider)
    return runtime


def test_views_project_messages_and_summary(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    runtime.history.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"function": {"name": "bash", "arguments": "{}"}}],
            }
        )
    )
    runtime.history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo hi"},
            result=ToolResult(status="ok", text="hi"),
        )
    )
    runtime.history.append_summary("older context")

    messages = build_messages_view(runtime.history)
    assert [item.kind for item in messages.items] == ["message", "message", "tool_result", "summary"]
    assert messages.items[1].tool_names == ("bash",)
    assert messages.items[2].tool_name == "bash"
    assert messages.items[2].tool_status == "ok"

    summary = build_summary_view(runtime.history)
    assert summary.has_summary is True
    assert summary.text == "older context"


def test_views_render_eviction_markers(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "working on it"}))
    record = EvictionRecord(floor_item_id="f1", reason="auto", evicted_count=2, tokens_saved=3500)
    runtime.history.append_eviction(record.to_content())
    runtime.history.append_eviction({"nonsense": True})  # 损坏标记不渲染

    messages = build_messages_view(runtime.history)
    assert [item.kind for item in messages.items] == ["message", "message", "eviction"]
    assert "2 stale tool results" in messages.items[2].text
    assert "3500 tokens saved" in messages.items[2].text

    # 纯 history 回放
    history_replay = build_replay_view(runtime.history)
    history_evictions = [entry for entry in history_replay.entries if isinstance(entry, ReplayEviction)]
    assert len(history_evictions) == 1
    assert "context eviction" in history_evictions[0].text

    # SQLite 恢复的语义回放(assistant 消息触发合成事件分支)
    run_replay = build_replay_view(runtime.run)
    assert run_replay.event_backed is True
    run_evictions = [entry for entry in run_replay.entries if isinstance(entry, ReplayEviction)]
    assert len(run_evictions) == 1


def test_views_project_tools_runs_and_stats(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "persist"}))
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(
                estimated_tokens=75,
                truncation_report=TruncationReport(original_tokens=75, final_tokens=75, overflow_tokens=0),
            ),
            output=StepOutput(text="ok"),
            usage=Usage(
                prompt_tokens=31,
                completion_tokens=11,
                total_tokens=42,
                cache_hit_tokens=20,
                cache_miss_tokens=10,
                cache_write_tokens=4,
            ),
        )
    )
    saved = runtime.save_run()

    tools = build_tools_view(runtime)
    assert [(tool.name, tool.risk) for tool in tools.tools] == [("bash", "runs_code")]

    runs = build_runs_view(runtime)
    assert [(run.run_id, run.graph_name, run.status) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "incomplete")
    ]

    stats = build_stats_view(runtime)
    assert stats.run_id == runtime.run.id
    assert stats.steps == 1
    assert stats.total_tokens == 42
    assert stats.last_reported_prompt_tokens == 31
    assert stats.cache_hit_tokens == 20
    assert stats.cache_miss_tokens == 10
    assert stats.cache_write_tokens == 4
    assert stats.cache_hit_rate == 20 / 30
    assert stats.context_tokens == 75
    assert stats.compact_at_tokens == 180000
    assert stats.context_overflow_tokens == 0
    assert stats.steps_by_node == {"llm": 1}


def test_stats_node_timings_aggregate_and_sort(tmp_path):
    runtime = _runtime(tmp_path)
    # A tools-node step duration includes any human approval wait; per-tool
    # execution time lives on ToolResult.duration_ms. The aggregation here is
    # over Step.duration_ms as recorded by the engine.
    durations = [("llm", 1200), ("tools", 400), ("llm", 800), ("gate", 5)]
    for index, (node_id, duration_ms) in enumerate(durations):
        runtime.run.state.steps.append(
            Step(
                id=f"step_{index}",
                node_id=node_id,
                inputs=ContextWindow(),
                output=StepOutput(text="ok"),
                usage=Usage(),
                duration_ms=duration_ms,
            )
        )

    stats = build_stats_view(runtime)

    assert [(row.node_id, row.count, row.total_ms, row.avg_ms, row.max_ms) for row in stats.node_timings] == [
        ("llm", 2, 2000, 1000, 1200),
        ("tools", 1, 400, 400, 400),
        ("gate", 1, 5, 5, 5),
    ]


def test_usage_projects_provider_cache_fields():
    deepseek_usage = Usage.from_dict(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "total_tokens": 110,
            "prompt_cache_hit_tokens": 64,
            "prompt_cache_miss_tokens": 36,
        }
    )
    openrouter_usage = Usage.from_dict(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 75, "cache_write_tokens": 8},
        }
    )
    zero_hit_usage = Usage.from_dict(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 0},
        }
    )

    assert deepseek_usage.cache_hit_tokens == 64
    assert deepseek_usage.cache_miss_tokens == 36
    assert deepseek_usage.cache_hit_rate == 0.64
    assert openrouter_usage.cache_hit_tokens == 75
    assert openrouter_usage.cache_miss_tokens == 25
    assert openrouter_usage.cache_write_tokens == 8
    assert zero_hit_usage.cache_hit_tokens == 0
    assert zero_hit_usage.cache_miss_tokens == 100
    assert zero_hit_usage.cache_hit_rate == 0.0


def test_build_task_panel_view_projects_run_state_tasks(tmp_path):
    runtime = _runtime(tmp_path)
    assert build_task_panel_view(runtime).rows == ()

    runtime.run.state.data["tasks"] = {
        "seq": 2,
        "items": {
            "1": {"id": "1", "status": "completed", "subject": "A", "extra": "ignored"},
            "2": {"id": "2", "status": "in_progress", "subject": "B"},
        },
    }
    rows = build_task_panel_view(runtime).rows
    assert [(r.id, r.status, r.subject) for r in rows] == [
        ("1", "completed", "A"),
        ("2", "in_progress", "B"),
    ]


def test_stats_last_reported_prompt_tokens_skips_unreported_usage(tmp_path):
    runtime = _runtime(tmp_path)
    for index, usage in enumerate((Usage(prompt_tokens=31, total_tokens=42), Usage())):
        runtime.run.state.steps.append(
            Step(
                id=f"step_{index}",
                node_id="llm",
                inputs=ContextWindow(estimated_tokens=75 + index),
                output=StepOutput(text="ok"),
                usage=usage,
            )
        )

    stats = build_stats_view(runtime)

    assert stats.last_reported_prompt_tokens == 31


def test_runs_view_marks_human_pause_as_waiting(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved = runtime.save_run()

    runs = build_runs_view(runtime)

    assert [(run.run_id, run.graph_name, run.status, run.current_node) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "waiting", "human")
    ]


def test_runs_view_marks_human_input_ready_as_incomplete(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    runtime.run.state.data[HumanStateKey.HUMAN_INPUT_READY.value] = True
    saved = runtime.save_run()

    runs = build_runs_view(runtime)

    assert [(run.run_id, run.graph_name, run.status, run.current_node) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "incomplete", "human")
    ]


def test_runs_view_shows_only_recent_runs_with_summary(tmp_path):
    runtime = _runtime(tmp_path)
    saved_ids: list[str] = []
    for index in range(12):
        runtime.run = Run(id=f"run-{index}", history=HistoryStore())
        runtime.history = runtime.run.history
        runtime.history.append_message(llm_from_dict({"role": "user", "content": f"request {index}"}))
        runtime.history.append_summary(f"summary {index}")
        saved = runtime.save_run()
        saved_ids.append(saved.run_id)

    runs = build_runs_view(runtime)

    assert len(runs.runs) == 5
    assert [run.run_id for run in runs.runs] == saved_ids[-5:]
    assert runs.runs[-1].summary == "summary 11"
    assert all(run.summary for run in runs.runs)


def test_resume_candidates_view_shows_all_loadable_runs_newest_first(tmp_path):
    runtime = _runtime(tmp_path)
    saved_ids: list[str] = []
    for run_id, status in (
        ("waiting-run", "waiting"),
        ("no-node-run", "incomplete"),
        ("done-run", "done"),
        ("resumable-run", "incomplete"),
        ("older-extra-run", "done"),
        ("newest-extra-run", "incomplete"),
    ):
        runtime.run = Run(id=run_id, history=HistoryStore())
        runtime.history = runtime.run.history
        runtime.history.append_message(llm_from_dict({"role": "user", "content": run_id}))
        if status == "waiting":
            runtime.run.state.current_node = "human"
            runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
        elif status == "done":
            runtime.run.state.done = True
        elif run_id in {"resumable-run", "newest-extra-run"}:
            runtime.run.state.current_node = "llm"
        saved_ids.append(runtime.save_run().run_id)

    runs = build_resume_candidates_view(runtime)

    assert len(runs.runs) == 6
    assert [run.run_id for run in runs.runs] == list(reversed(saved_ids))
    assert [(run.run_id, run.status, run.current_node) for run in runs.runs] == [
        ("newest-extra-run", "incomplete", "llm"),
        ("older-extra-run", "done", "-"),
        ("resumable-run", "incomplete", "llm"),
        ("done-run", "done", "-"),
        ("no-node-run", "incomplete", "-"),
        ("waiting-run", "waiting", "human"),
    ]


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


def test_replay_view_with_only_turn_finished_falls_back_to_history_replay():
    # 只剩 turn 标记、语义分支合成不出任何事件时，仍应回退纯 history 回放。
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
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

    assert view.event_backed is False
    assert all(type(entry).__name__ != "ReplayEvent" for entry in view.entries)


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


def test_replay_view_enriches_memory_tool_results_from_journal():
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

    assert view.event_backed is False
    tool_entry = view.entries[1]
    assert type(tool_entry).__name__ == "ReplayToolResult"
    assert tool_entry.text == "hi"
    assert tool_entry.provider == "first_party"
    assert tool_entry.risk == "runs_code"
    assert tool_entry.status_detail == "completed"


def test_replay_view_carries_tool_display_payloads():
    # display_diff (unified diff) and display_metadata (tool-specific display
    # payload, e.g. exit_plan_mode's approved plan) round-trip into the replay
    # view so history-backed replay renders the same detail as live events.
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

    tool_entry = view.entries[1]
    assert type(tool_entry).__name__ == "ReplayToolResult"
    assert tool_entry.display_metadata == {"plan_document": "# Plan\n1. Do it\n"}
    assert tool_entry.display_diff == ""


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

    old_entry, new_entry = view.entries
    assert old_entry.provider == "old_provider"
    assert old_entry.risk == "reads_fs"
    assert old_entry.status_detail == "completed"
    assert new_entry.provider == "new_provider"
    assert new_entry.risk == "runs_code"
    assert new_entry.status_detail == "unknown_after_crash"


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

    memory_entry = view.entries[-1]
    assert memory_entry.text == "old"
    assert memory_entry.provider == ""
    assert memory_entry.risk == ""
    assert memory_entry.status_detail == ""
    assert [entry.provider for entry in view.entries[:2]] == ["provider_1", "provider_2"]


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

    assert [type(entry).__name__ for entry in view.entries] == ["ReplayMessage", "ReplayToolResult"]
    tool_entry = view.entries[1]
    assert tool_entry.status == "unknown_after_crash"
    assert tool_entry.status_detail == "unknown_after_crash"
    assert "crashed" in tool_entry.text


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


def test_tui_renderer_does_not_reach_into_runtime_or_history_objects():
    source = Path("austere/tui/renderer.py").read_text(encoding="utf-8")

    forbidden = [
        "runtime.",
        "history.items",
        "list_saved_runs",
        "executor.provider",
        "HistoryItemKind",
        "HistoryStore",
        "Run)",
    ]
    assert [token for token in forbidden if token in source] == []


def _turn_checkpoint(runtime: AgentRuntimeV2):
    """A turn_start checkpoint plus the RunCheckpoint carrying its snapshot."""
    runtime.autosave = True
    record = runtime.create_run_checkpoint(kind="turn_start")
    assert record is not None
    return runtime.preview_rollback(record.checkpoint_id).checkpoint


def test_rollback_draft_restores_the_boundary_input_verbatim(tmp_path):
    # 回填源必须是原文（含换行），不是被折行/截断的 checkpoint summary。
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "earlier turn"}))
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "第一行\n第二行  末尾"}))
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "done"}))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "later turn"}))

    draft = build_rollback_draft(checkpoint, runtime.history)

    assert draft.text == "第一行\n第二行  末尾"
    assert draft.has_attachments is False


def test_rollback_draft_skips_reminders_and_keeps_the_prompt_only(tmp_path):
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    message = ingest_user_attachments(
        "看这张图",
        [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
        runtime.run.artifacts,
    )
    runtime.history.append_message(message)
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "<runtime-reminder>noise</runtime-reminder>"}),
        metadata=HistoryMetadata(runtime_reminder=True),
    )

    draft = build_rollback_draft(checkpoint, runtime.history)

    # Attachment summary lines and image blocks stay out of the draft.
    assert draft.text == "看这张图"
    assert draft.has_attachments is True


def test_rollback_draft_is_empty_for_an_attachment_only_turn(tmp_path):
    # An empty prompt writes no prompt block, so the message opens with the
    # generated "Attachments:" summary. The REPL rejects empty input, but the
    # SDK does not, and such a run can be resumed in the TUI and rolled back —
    # the draft must stay empty instead of prefilling the internal summary.
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(
        ingest_user_attachments(
            "",
            [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
            runtime.run.artifacts,
        )
    )

    draft = build_rollback_draft(checkpoint, runtime.history)

    assert draft.text == ""
    assert draft.has_attachments is True


def test_rollback_draft_keeps_a_prompt_that_looks_like_a_summary(tmp_path):
    # Detection is structural, not a match on the summary's wording.
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "Attachments:\n- see below"}))

    assert build_rollback_draft(checkpoint, runtime.history).text == "Attachments:\n- see below"


def test_rollback_draft_is_empty_for_a_turn_with_no_user_input(tmp_path):
    # Background wake turns open with reminders and an assistant reply only.
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "<runtime-reminder>task exited</runtime-reminder>"}),
        metadata=HistoryMetadata(runtime_reminder=True),
    )
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "noticed"}))

    assert build_rollback_draft(checkpoint, runtime.history) == RollbackDraft()


def test_rollback_draft_is_empty_when_nothing_followed_the_checkpoint(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "earlier turn"}))
    checkpoint = _turn_checkpoint(runtime)

    assert build_rollback_draft(checkpoint, runtime.history) == RollbackDraft()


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
