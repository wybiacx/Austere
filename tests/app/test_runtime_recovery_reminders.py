from __future__ import annotations

import json

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.agents import build_react_graph
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_text
from tests.helpers.runtime_reminders import _runtime


def test_interrupt_reminder_explains_canceled_tool_calls(tmp_path):
    from austere.core.runtime.interrupts import InterruptStateKey
    from austere.core.tools.contracts.call import ToolCall

    runtime = _runtime(tmp_path)
    runtime.run.state.pending_tool_calls = [ToolCall(id="c1", name="bash", arguments="{}")]
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "user requested stop"

    runtime.begin_turn("new direction")

    items = list(runtime.history.items())
    last = items[-1]
    assert last.metadata.runtime_reminder is True
    text = llm_text(last.content)
    assert "user requested stop" in text
    assert "1 pending tool call was canceled" in text
    assert llm_text(items[-2].content) == "new direction"
    # The synthesized denied observation precedes the new user message.
    tool_indexes = [i for i, item in enumerate(items) if item.kind == HistoryItemKind.TOOL_RESULT]
    assert tool_indexes and max(tool_indexes) < len(items) - 2

    # One-shot: the next turn adds no reminder.
    runtime.begin_turn("again")
    assert not list(runtime.history.items())[-1].metadata.runtime_reminder


def test_interrupt_reminder_fires_for_mid_text_stop_without_pending_calls(tmp_path):
    from austere.core.runtime.interrupts import InterruptStateKey

    runtime = _runtime(tmp_path)
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "user requested stop"

    runtime.begin_turn("carry on")

    last = list(runtime.history.items())[-1]
    assert last.metadata.runtime_reminder is True
    text = llm_text(last.content)
    assert "user requested stop" in text
    assert "canceled" not in text


def _crash_runtime(tmp_path, run_id: str, setup_journal, *, pending=None, current_node=None) -> AgentRuntimeV2:
    from austere.core.persistence import SQLiteRunStore, SQLiteToolInvocationJournal, snapshot_run
    from austere.core.runtime.run import Run

    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id=run_id, history=HistoryStore())
    if pending is not None:
        run.state.pending_tool_calls = list(pending)
    if current_node is not None:
        run.state.current_node = current_node
    store.save(snapshot_run(run, graph_name="plannable_react"))
    setup_journal(SQLiteToolInvocationJournal(store.db_path))
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=store,
        instructions=InstructionBundle(),
    )
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    runtime.load_run(run_id)
    return runtime


def _journal_record(run_id: str, tool_name: str, arguments: dict):
    from austere.core.tools.contracts.provider import RiskLevel
    from austere.core.tools.flow.journal import ToolInvocationRecord

    return ToolInvocationRecord(
        invocation_id=f"{run_id}:step:call_1:1",
        run_id=run_id,
        step_id="step",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name=tool_name,
        arguments=arguments,
        risk=RiskLevel.SAFE,
        provider="local",
    )


@pytest.mark.parametrize("tool_name", ["bash", "git_status", "read_file"])
def test_recovery_reminder_lands_in_history_at_load_when_batch_closed(tmp_path, tool_name):
    # No pending calls survive the reconcile, so the reminder is appended at
    # load time — a direct resume (which never passes begin_turn) still puts
    # the warning in front of the next LLM call.
    def setup(journal):
        journal.record_planned(_journal_record("run_crash", tool_name, {}))
        journal.record_started("run_crash:step:call_1:1")

    runtime = _crash_runtime(tmp_path, "run_crash", setup)

    last = list(runtime.history.items())[-1]
    assert last.metadata.runtime_reminder is True
    text = llm_text(last.content)
    assert "unexpected shutdown" in text
    assert "unknown outcome" in text
    assert f"({tool_name})" in text
    # Historical call names remain, but the inspection advice must not assume
    # that any particular tool is available in the resumed runtime.
    advice = text.split(f"({tool_name})", 1)[1]
    assert "verify" in advice
    assert "before retrying" in advice
    assert not any(name in advice for name in ("bash", "git_status", "read_file"))

    # Nothing left stashed: the next turn adds no second copy.
    runtime.begin_turn("continue")
    assert not list(runtime.history.items())[-1].metadata.runtime_reminder


def test_recovery_reminder_survives_repeat_load_of_stale_snapshot(tmp_path):
    def setup(journal):
        journal.record_planned(_journal_record("run_reload", "bash", {"command": "ls"}))
        journal.record_started("run_reload:step:call_1:1")

    first = _crash_runtime(tmp_path, "run_reload", setup)
    assert any(
        "unexpected shutdown" in llm_text(item.content)
        for item in first.history.items()
        if item.metadata.runtime_reminder
    )

    # Nothing was saved after the first load (the user quit without a turn),
    # so a fresh session loads the same stale snapshot while the journal
    # already holds the UNKNOWN_AFTER_CRASH record — it arrives through the
    # restored path and must still produce the verify-before-retry notice.
    second = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=first.run_store,
        instructions=InstructionBundle(),
    )
    second.tooling.executor = ToolExecutor(LocalToolProvider())
    second.load_run("run_reload")

    last = list(second.history.items())[-1]
    assert last.metadata.runtime_reminder is True
    text = llm_text(last.content)
    assert "unexpected shutdown" in text
    assert "bash" in text
    # Restored-but-unknown records count as unknown, not as trustworthy
    # restored results.
    assert "restored from the invocation journal" not in text


def test_recovery_reminder_mentions_restored_results(tmp_path):
    def setup(journal):
        journal.record_planned(_journal_record("run_restored", "read_file", {"file_path": "a.py"}))
        journal.record_finished(
            "run_restored:step:call_1:1",
            ToolResult(status="ok", text="content"),
            continue_batch=True,
            continue_graph=True,
        )

    runtime = _crash_runtime(tmp_path, "run_restored", setup)

    text = llm_text(list(runtime.history.items())[-1].content)
    assert "1 tool result was restored from the invocation journal" in text
    assert "unknown outcome" not in text


@pytest.mark.asyncio
async def test_recovery_reminder_rides_tool_channel_when_batch_still_open(tmp_path):
    # Crash mid-batch: call_1 has an unknown outcome, call_2 never started and
    # stays pending. The reminder cannot legally land between the batch's tool
    # results, so a direct resume delivers it through the engine's
    # tool-reminder channel — after the whole batch, before the next LLM call.
    from austere.core.tools.contracts.call import ToolCall

    def setup(journal):
        journal.record_planned(_journal_record("run_open_batch", "bash", {"command": "ls"}))
        journal.record_started("run_open_batch:step:call_1:1")

    runtime = _crash_runtime(
        tmp_path,
        "run_open_batch",
        setup,
        pending=[
            ToolCall(id="call_1", name="bash", arguments=json.dumps({"command": "ls"})),
            ToolCall(id="call_2", name="echo", arguments=json.dumps({"payload": "hi"})),
        ],
        current_node="tools",
    )

    # Stashed, not in history: the open batch forbids a load-time append.
    assert all(not item.metadata.runtime_reminder for item in runtime.history.items())

    class _TextOnlyLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            yield StreamChunk(delta_type="text", text="resumed")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    provider = LocalToolProvider()
    provider.register(
        "echo",
        "echo the payload",
        {"type": "object", "properties": {"payload": {"type": "string"}}},
        lambda payload="": payload,
    )
    executor = ToolExecutor(provider)
    await GraphEngine(max_auto_steps=10, tool_reminder_provider=runtime.collect_tool_reminders).run(
        build_react_graph(SingleModelRouter(_TextOnlyLLM()), executor),
        runtime.run,
    )

    items = list(runtime.history.items())
    tool_indexes = [i for i, item in enumerate(items) if item.kind == HistoryItemKind.TOOL_RESULT]
    reminder_indexes = [i for i, item in enumerate(items) if item.metadata.runtime_reminder]
    # Restored call_1 observation + live call_2 observation, then the notice.
    assert len(tool_indexes) == 2
    assert len(reminder_indexes) == 1
    assert reminder_indexes[0] > max(tool_indexes)
    text = llm_text(items[reminder_indexes[0]].content)
    assert "unexpected shutdown" in text
    assert "bash" in text

    # Drained: the next turn adds no second copy.
    runtime.begin_turn("go on")
    assert not list(runtime.history.items())[-1].metadata.runtime_reminder


def test_recovery_notice_does_not_leak_across_loads(tmp_path):
    from austere.core.persistence import snapshot_run
    from austere.core.runtime.run import Run
    from austere.core.tools.contracts.call import ToolCall

    def setup(journal):
        journal.record_planned(_journal_record("run_dirty", "bash", {"command": "ls"}))
        journal.record_started("run_dirty:step:call_1:1")

    # Open batch keeps the notice stashed instead of appended.
    runtime = _crash_runtime(
        tmp_path,
        "run_dirty",
        setup,
        pending=[ToolCall(id="call_2", name="echo", arguments="{}")],
        current_node="tools",
    )
    assert all(not item.metadata.runtime_reminder for item in runtime.history.items())

    clean = Run(id="run_clean", history=HistoryStore())
    runtime.run_store.save(snapshot_run(clean, graph_name="plannable_react"))
    runtime.load_run("run_clean")

    runtime.begin_turn("hello")
    assert all(not item.metadata.runtime_reminder for item in runtime.history.items())


def test_rollback_resets_turn_notices(tmp_path):
    from austere.core.tools.contracts.call import ToolCall

    runtime = _runtime(tmp_path)
    runtime.begin_turn("start")
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    assert checkpoint is not None

    # /compact cancels the pending call and stashes the interrupt notice; the
    # rollback then erases the events the notice describes.
    runtime.run.state.pending_tool_calls = [ToolCall(id="c1", name="bash", arguments="{}")]
    runtime.begin_manual_compact()

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.applied is True

    runtime.begin_turn("after rollback")
    assert all(not item.metadata.runtime_reminder for item in runtime.history.items())


def test_interrupt_notice_does_not_leak_across_loads(tmp_path):
    from austere.core.persistence import snapshot_run
    from austere.core.runtime.run import Run
    from austere.core.tools.contracts.call import ToolCall

    runtime = _runtime(tmp_path)
    runtime.run.state.pending_tool_calls = [ToolCall(id="c1", name="bash", arguments="{}")]
    # /compact cancels the pending call and stashes the notice without a
    # same-call consume — the one stash that can survive into a later load.
    runtime.begin_manual_compact()

    clean = Run(id="run_clean_b", history=HistoryStore())
    runtime.run_store.save(snapshot_run(clean, graph_name="plannable_react"))
    runtime.load_run("run_clean_b")

    runtime.begin_turn("hello")
    assert all(not item.metadata.runtime_reminder for item in runtime.history.items())
