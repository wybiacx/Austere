from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.runtime_reminders import (
    ReminderDisplayEvent,
    RuntimeReminder,
)
from austere.core.context.user_injection import PendingReminders
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.event import EventKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.runtime_reminder_tools import _observation, _set_tasks, _task
from tests.helpers.runtime_reminders import _append_reminder, _runtime


def _noop_emit(kind, payload) -> None:
    return None


@pytest.mark.asyncio
async def test_compaction_carries_current_reminder_past_summary():
    from austere.core.agents import build_react_graph
    from austere.core.context.history_store import HistoryItemKind
    from austere.core.llm import SingleModelRouter, StreamChunk
    from austere.core.orchestration.engine import GraphEngine
    from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE
    from austere.core.runtime.run import Run

    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "carry-me")

    class SummaryOnlyLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[-1]) == COMPACT_TASK_MESSAGE:
                assert kwargs == {}
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
            else:
                yield StreamChunk(delta_type="text", text="answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_reminder_carry", history=store)
    run.state.data["force_compact"] = True

    await GraphEngine(max_auto_steps=5).run(
        build_react_graph(SingleModelRouter(SummaryOnlyLLM()), ToolExecutor(LocalToolProvider())),
        run,
    )

    items = list(store.items())
    summary_index = next(i for i, item in enumerate(items) if item.kind == HistoryItemKind.SUMMARY)
    carried = [i for i, item in enumerate(items) if item.metadata.runtime_reminder and i > summary_index]
    # The engine's compaction notice lands first, the carried reminder after.
    assert len(carried) == 2
    assert "not a transcript" in llm_text(items[carried[0]].content)
    assert "carry-me" in llm_text(items[carried[1]].content)

    builder = AdaptiveHistoryBuilder(token_budget=0)
    window = await builder.build(store, node_id="llm", run_id=run.id)
    projected = "\n".join(llm_text(message) for message in window.llm_messages)
    assert "carry-me" in projected


def test_compaction_notice_follows_summary_and_never_duplicates():
    from austere.core.orchestration.node import NodeResult
    from austere.core.runtime.run import Run

    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    _append_reminder(store, "keep-me")
    run = Run(id="run_notice", history=store)
    engine = GraphEngine()

    # Two same-turn compactions: the notice behind the first summary must not
    # be carried into (and duplicated behind) the second.
    engine._persist_result(NodeResult(summary="first"), run, "compact", "s1", emit=_noop_emit)
    engine._persist_result(NodeResult(summary="second"), run, "compact", "s2", emit=_noop_emit)

    items = list(store.items())
    last_summary = max(i for i, item in enumerate(items) if item.kind == HistoryItemKind.SUMMARY)
    tail = [item for item in items[last_summary + 1 :] if item.metadata.runtime_reminder]
    texts = [llm_text(item.content) for item in tail]
    assert sum("not a transcript" in text for text in texts) == 1
    assert sum("keep-me" in text for text in texts) == 1
    assert "not a transcript" in texts[0]


def test_compaction_after_steer_keeps_the_turns_earlier_reminders():
    from austere.core.context.history_metadata import HistoryMetadata
    from austere.core.orchestration.node import NodeResult
    from austere.core.runtime.run import Run

    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    _append_reminder(store, "before-steer")
    store.append_message(llm_from_dict({"role": "user", "content": "also this"}), metadata=HistoryMetadata(steer=True))
    run = Run(id="run_steer_carry", history=store)

    GraphEngine()._persist_result(NodeResult(summary="sum"), run, "compact", "s1", emit=_noop_emit)

    items = list(store.items())
    summary_index = next(i for i, item in enumerate(items) if item.kind == HistoryItemKind.SUMMARY)
    tail = [llm_text(item.content) for item in items[summary_index + 1 :] if item.metadata.runtime_reminder]
    assert any("before-steer" in text for text in tail)


def test_summary_channel_coerces_carry_to_no_carry():
    from austere.core.orchestration.node import NodeResult
    from austere.core.runtime.run import Run

    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    run = Run(id="run_coerce", history=store)
    engine = GraphEngine(summary_reminder_provider=lambda: [RuntimeReminder(name="r", content="regen", carry=True)])

    engine._persist_result(NodeResult(summary="sum"), run, "compact", "s1", emit=_noop_emit)

    regen = next(item for item in store.items() if item.metadata.runtime_reminder and "regen" in llm_text(item.content))
    # Channel contract: everything regenerated behind a summary must be
    # no-carry — a carried copy plus the next regeneration would duplicate —
    # so the carry attribute is deliberately overridden here.
    assert regen.metadata.runtime_reminder_no_carry is True


@pytest.mark.parametrize("pending", [False, True])
def test_failure_settlement_drains_reminders_only_when_batch_is_complete(pending):
    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import ToolBatchProgress
    from austere.core.runtime.run import Run
    from austere.core.tools.contracts.call import ToolCall

    collected = []
    marked = []

    def provider(observations):
        collected.extend(observation.tool_call_id for observation in observations)
        return PendingReminders(
            (RuntimeReminder(name="notice", content="completed"),),
            (lambda: marked.append(len(run.history)),),
        )

    run = Run(id="partial-reminders", history=HistoryStore())
    remaining = [ToolCall(id="tail", name="echo", arguments="{}")] if pending else []
    error = RuntimeError("batch interrupted")
    error.tool_batch_progress = ToolBatchProgress(observations=[_observation()], pending_tool_calls=remaining)
    GraphEngine(tool_reminder_provider=provider)._record_failure(
        run,
        "step",
        "tools",
        ContextWindow(),
        [],
        _noop_emit,
        error,
        0,
        0,
    )
    assert len(list(run.history.items(kind=HistoryItemKind.TOOL_RESULT))) == 1
    assert run.state.pending_tool_calls == remaining
    assert collected == ([] if pending else ["call_1"])
    assert sum(item.metadata.runtime_reminder for item in run.history.items()) == (0 if pending else 1)
    # Marked only once the notice is in history (tool result + reminder).
    assert marked == ([] if pending else [2])


def test_engine_splits_tool_batch_reminders_by_carry():
    from austere.core.orchestration.node import NodeResult
    from austere.core.runtime.run import Run

    def provider(observations):
        return PendingReminders(
            (
                RuntimeReminder(name="d", content="directive"),
                RuntimeReminder(name="s", content="snapshot", carry=False),
            )
        )

    store = HistoryStore()
    run = Run(id="run_tool_split", history=store)
    engine = GraphEngine(tool_reminder_provider=provider)

    engine._persist_result(NodeResult(tool_observations=[_observation()]), run, "tools", "s1", emit=_noop_emit)

    items = list(store.items())
    carry_message, no_carry_message = items[-2], items[-1]
    assert carry_message.metadata.runtime_reminder is True
    assert carry_message.metadata.runtime_reminder_no_carry is False
    assert "directive" in llm_text(carry_message.content)
    assert no_carry_message.metadata.runtime_reminder_no_carry is True
    assert "snapshot" in llm_text(no_carry_message.content)


def test_engine_display_event_emit_failure_does_not_fail_node():
    from austere.core.orchestration.node import NodeResult
    from austere.core.runtime.run import Run

    def provider(observations):
        return PendingReminders(
            (
                RuntimeReminder(
                    name="background_task_completed",
                    content="notice",
                    display_event=ReminderDisplayEvent(
                        kind=EventKind.BACKGROUND_TASK_NOTIFIED.value,
                        payload={"tasks": []},
                    ),
                ),
            )
        )

    def broken_emit(kind, payload):
        raise RuntimeError("ui down")

    store = HistoryStore()
    run = Run(id="run_display_emit", history=store)
    engine = GraphEngine(tool_reminder_provider=provider)

    # The reminder is already injected when emission runs; a broken emit (or
    # a bad display kind) must never turn into a node failure.
    engine._persist_result(NodeResult(tool_observations=[_observation()]), run, "tools", "s1", emit=broken_emit)

    assert "notice" in llm_text(list(store.items())[-1].content)

    def bad_kind_provider(observations):
        return PendingReminders(
            (
                RuntimeReminder(
                    name="x",
                    content="notice2",
                    display_event=ReminderDisplayEvent(kind="not-a-kind", payload={}),
                ),
            )
        )

    engine = GraphEngine(tool_reminder_provider=bad_kind_provider)
    engine._persist_result(
        NodeResult(tool_observations=[_observation()]), run, "tools", "s2", emit=lambda kind, payload: None
    )
    assert "notice2" in llm_text(list(store.items())[-1].content)


@pytest.mark.asyncio
async def test_compaction_drops_stale_task_snapshot_and_regenerates(tmp_path):
    # The turn-start snapshot goes stale when task_update runs mid-turn; a
    # mid-turn compaction must not carry the stale copy past the summary.
    # Instead the engine regenerates a fresh snapshot behind it — or nothing,
    # once every task completed.
    from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE

    class SummaryOnlyLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[-1]) == COMPACT_TASK_MESSAGE:
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
            else:
                yield StreamChunk(delta_type="text", text="answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    async def compact_turn(runtime):
        runtime.run.state.data["force_compact"] = True
        await GraphEngine(max_auto_steps=10, summary_reminder_provider=runtime.collect_summary_reminders).run(
            build_react_graph(SingleModelRouter(SummaryOnlyLLM()), ToolExecutor(LocalToolProvider())),
            runtime.run,
        )

    def reminder_texts_after_latest_summary(runtime) -> list[str]:
        items = list(runtime.history.items())
        summary_index = max(i for i, item in enumerate(items) if item.kind == HistoryItemKind.SUMMARY)
        return [llm_text(item.content) for item in items[summary_index + 1 :] if item.metadata.runtime_reminder]

    runtime = _runtime(tmp_path)
    _set_tasks(runtime, [_task("1", "pending", "ship it")])
    runtime.begin_turn("go")  # injects the (pending) snapshot
    runtime.run.state.data["tasks"]["items"]["1"]["status"] = "in_progress"  # mid-turn task_update

    await compact_turn(runtime)

    texts = reminder_texts_after_latest_summary(runtime)
    assert not any("(pending)" in text for text in texts)
    assert any("[1] (in_progress) ship it" in text for text in texts)

    # Every task completes mid-turn: the next compaction regenerates nothing,
    # so no snapshot claims unfinished work.
    runtime.run.state.data["tasks"]["items"]["1"]["status"] = "completed"
    runtime.begin_turn("next")

    await compact_turn(runtime)

    assert not any("Current task list" in text for text in reminder_texts_after_latest_summary(runtime))
