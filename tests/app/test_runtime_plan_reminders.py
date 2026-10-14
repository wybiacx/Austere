from __future__ import annotations

import json

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.reminders import ensure_plan_state_reminder
from austere.core.agents import build_react_graph
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.runtime_reminders import (
    RuntimeReminder,
    collect_tool_reminders,
)
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeResult
from austere.core.persistence.plan_file import PLAN_URI_PREFIX, plan_uri
from austere.core.runtime.plan import (
    is_plan_active,
)
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import ApprovalMode, build_default_tool_policy
from austere.core.tools.implementations.plan_mode import (
    EXIT_PLAN_MODE_TOOL,
    WRITE_PLAN_TOOL,
    build_plan_mode_provider,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_text
from tests.helpers.plan_mode import _is_planning
from tests.helpers.runtime_reminder_tools import _observation, _task, _tool_call_chunks
from tests.helpers.runtime_reminders import _runtime


class _PlanApproveLLM:
    """Plan turn: write_plan → exit_plan_mode(+trailing batched call) → react text."""

    def __init__(self):
        self.requests = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.requests.append(list(messages))
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if _is_planning(messages):
            if f"wrote {PLAN_URI_PREFIX}" not in transcript:
                for chunk in _tool_call_chunks("write_1", WRITE_PLAN_TOOL, {"content": "Plan: do the thing"}):
                    yield chunk
            else:
                for chunk in _tool_call_chunks("exit_1", EXIT_PLAN_MODE_TOOL, {}):
                    yield chunk
                for chunk in _tool_call_chunks("trail_1", WRITE_PLAN_TOOL, {"content": "trailing"}, index=1):
                    yield chunk
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _plan_runtime(tmp_path, llm=None) -> AgentRuntimeV2:
    runtime = _runtime(tmp_path)
    runtime.models.router = SingleModelRouter(llm or _PlanApproveLLM())
    provider = build_plan_mode_provider(
        lambda: runtime.run.state.data,
        plan_files=runtime.plan_file_store,
        current_run_id=lambda: runtime.run.id,
    )
    runtime.tooling.executor = ToolExecutor(
        provider,
        policy=build_default_tool_policy(),
        approval_callback=lambda invocation: ToolApprovalResult(
            approved=True, continue_batch=True, continue_graph=True
        ),
        plan_state_provider=lambda: runtime.run.state,
    )
    return runtime


async def _run_plan_graph(runtime: AgentRuntimeV2) -> None:
    llm_context, compact_context = runtime.build_context_builders()
    graph = build_react_graph(
        runtime.model_router,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
    )
    await GraphEngine(max_auto_steps=20, tool_reminder_provider=runtime.collect_tool_reminders).run(graph, runtime.run)


def test_collect_tool_reminders_is_fail_safe():
    def broken(observation):
        raise RuntimeError("boom")

    def ok(observation):
        return [RuntimeReminder(name="n", content=observation.tool_name)]

    collected = collect_tool_reminders([broken, ok], _observation())

    assert collected == (RuntimeReminder(name="n", content=EXIT_PLAN_MODE_TOOL),)


def test_plan_approval_reminder_fires_only_for_ok_exit(tmp_path):
    runtime = _runtime(tmp_path)

    reminders = runtime.collect_tool_reminders([_observation(data={"approved_file": "plan-1.md"})]).reminders
    assert len(reminders) == 1
    assert plan_uri("plan-1.md") in reminders[0].content
    assert "Begin executing" in reminders[0].content

    # A legacy ok result without data still nudges, with the generic plans URI.
    legacy = runtime.collect_tool_reminders([_observation()]).reminders
    assert len(legacy) == 1
    assert "austere://plans/" in legacy[0].content

    assert runtime.collect_tool_reminders([_observation(status="error")]).reminders == ()
    assert runtime.collect_tool_reminders([_observation(name="read_file")]).reminders == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("approval_mode", list(ApprovalMode))
async def test_approved_exit_appends_execution_reminder_after_whole_batch(tmp_path, approval_mode):
    llm = _PlanApproveLLM()
    runtime = _plan_runtime(tmp_path, llm)
    runtime.executor.policy.approval_mode = approval_mode
    runtime.begin_plan_turn("ship the feature")

    await _run_plan_graph(runtime)

    items = list(runtime.history.items())
    tool_indexes = [index for index, item in enumerate(items) if item.kind == HistoryItemKind.TOOL_RESULT]
    reminder_indexes = [
        index
        for index, item in enumerate(items)
        if item.metadata.runtime_reminder and "Begin executing" in llm_text(item.content)
    ]

    # The approved exit and its batch-canceled trailing call both landed.
    exit_ok = [
        item
        for item in items
        if item.kind == HistoryItemKind.TOOL_RESULT
        and item.content.tool_name == EXIT_PLAN_MODE_TOOL
        and item.content.result.status == "ok"
    ]
    trailing = [
        item for item in items if item.kind == HistoryItemKind.TOOL_RESULT and item.content.tool_call_id == "trail_1"
    ]
    assert exit_ok and trailing
    # The approved file name rides the exit result's data (journal-persisted,
    # never LLM-projected) so crash replay can rebuild the reminder.
    assert exit_ok[0].content.result.data == {"approved_file": "plan-1.md"}

    # Exactly one execution reminder, appended after ALL tool observations —
    # a user-role message must never sit between two results of one batch.
    assert len(reminder_indexes) == 1
    assert reminder_indexes[0] > max(tool_indexes)
    reminder_text = llm_text(items[reminder_indexes[0]].content)
    assert "<runtime-reminder>" in reminder_text
    assert plan_uri("plan-1.md") in reminder_text
    assert "Begin executing" in reminder_text

    # The react LLM call after the reminder produced the execution response.
    transcript = "\n".join(str(llm_text(item.content) or "") for item in items if item.kind == HistoryItemKind.MESSAGE)
    assert "executing approved plan" in transcript
    # Inspect the actual post-approval request, not just the scripted answer.
    # State follows carried instructions and must reinforce their handoff.
    _assert_execution_handoff(llm.requests[-1])

    # Full compact regenerates state after carried approval. Repeated
    # compaction must preserve the same execution signal without duplicates.
    engine = GraphEngine(summary_reminder_provider=runtime.collect_summary_reminders)
    for summary in ("First summary", "Second summary"):
        engine._persist_result(NodeResult(summary=summary), runtime.run, "compact", "summary", emit=lambda *_: None)
        builder, _ = runtime.build_context_builders()
        window = await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
        _assert_execution_handoff(window.llm_messages)


def _assert_execution_handoff(messages):
    users = [llm_text(message) for message in messages if message.role == "user"]
    assert sum("Begin executing that plan now" in text for text in users) == 1
    assert "Mode: inactive" in users[-1]
    assert "still-applicable plan approval" in users[-1]
    assert "proceed under that approval" in users[-1]
    assert "without asking for confirmation again" in " ".join(users[-1].split())
    assert "does not mean a plan was approved" not in users[-1]


@pytest.mark.asyncio
async def test_no_reminder_repeats_on_later_turns(tmp_path):
    # The nudge is same-turn only: nothing tracks execution afterwards, so
    # later user turns never re-demand an already handled plan.
    runtime = _plan_runtime(tmp_path)
    runtime.begin_plan_turn("ship the feature")
    await _run_plan_graph(runtime)
    reminders_after_run = sum(1 for item in runtime.history.items() if item.metadata.runtime_reminder)

    runtime.begin_turn("looks good")
    runtime.begin_turn("and something else")

    assert sum(1 for item in runtime.history.items() if item.metadata.runtime_reminder) == reminders_after_run


@pytest.mark.asyncio
async def test_crash_replay_restores_approved_file_and_reminder(tmp_path):
    # Crash window: same-batch write_plan + exit_plan_mode finished ok in the
    # journal, but the node-boundary autosave never ran — the persisted
    # snapshot still has plan mode active with an EMPTY file pointer (the
    # write_plan pointer update was in-memory only). Recovery must rebuild
    # the reminder from the exit record's data, not the lost pointer.
    from austere.core.persistence import SQLiteRunStore, SQLiteToolInvocationJournal, snapshot_run
    from austere.core.runtime.run import Run
    from austere.core.tools.contracts.call import ToolCall
    from austere.core.tools.contracts.provider import RiskLevel
    from austere.core.tools.flow.journal import ToolInvocationRecord

    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_exit_crash", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.data["plan"] = {"active": True, "task": "ship", "entered_by": "user", "file": ""}
    # This restored run has unfinished work without a visible task snapshot:
    # replay must restore task visibility like the live path.
    run.state.data["tasks"] = {"seq": 1, "items": {"1": _task("1", "pending", "existing work")}}
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name=WRITE_PLAN_TOOL, arguments=json.dumps({"content": "Plan"})),
        ToolCall(id="call_2", name=EXIT_PLAN_MODE_TOOL, arguments="{}"),
        ToolCall(id="call_3", name=WRITE_PLAN_TOOL, arguments=json.dumps({"content": "trailing"})),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    records = [
        (
            "run_exit_crash:step_tools:call_1:1",
            "call_1",
            0,
            WRITE_PLAN_TOOL,
            {"content": "Plan"},
            ToolResult(status="ok", text=f"wrote {plan_uri('plan-1.md')}"),
            True,
        ),
        (
            "run_exit_crash:step_tools:call_2:1",
            "call_2",
            1,
            EXIT_PLAN_MODE_TOOL,
            {},
            ToolResult(status="ok", text="approved", data={"approved_file": "plan-1.md"}),
            False,
        ),
    ]
    for invocation_id, call_id, batch_index, tool_name, arguments, result, continue_batch in records:
        journal.record_planned(
            ToolInvocationRecord(
                invocation_id=invocation_id,
                run_id="run_exit_crash",
                step_id="step_tools",
                node_id="tools",
                tool_call_id=call_id,
                batch_index=batch_index,
                tool_name=tool_name,
                arguments=arguments,
                risk=RiskLevel.SAFE,
                provider="local",
            )
        )
        journal.record_finished(invocation_id, result, continue_batch=continue_batch, continue_graph=True)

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
    runtime.load_run("run_exit_crash")

    assert is_plan_active(runtime.run.state) is False
    assert runtime.run.state.pending_tool_calls == []

    items = list(runtime.history.items())
    tool_indexes = [index for index, item in enumerate(items) if item.kind == HistoryItemKind.TOOL_RESULT]
    reminder_indexes = [index for index, item in enumerate(items) if item.metadata.runtime_reminder]
    # Restored batch: write_plan ok, exit ok, and the batch-stopped trailing
    # call; the re-injected plan reminder lands after all of them, followed
    # by the regenerated task snapshot (live-path mirror, no-carry) and the
    # crash-recovery notice the closed batch appends at load time.
    assert len(tool_indexes) == 3
    assert len(reminder_indexes) == 3
    assert reminder_indexes[0] > max(tool_indexes)
    reminder_text = llm_text(items[reminder_indexes[0]].content)
    assert "<runtime-reminder>" in reminder_text
    assert plan_uri("plan-1.md") in reminder_text
    assert "Begin executing" in reminder_text
    snapshot_item = items[reminder_indexes[1]]
    assert snapshot_item.metadata.runtime_reminder_no_carry is True
    assert "[1] (pending) existing work" in llm_text(snapshot_item.content)
    assert "restored from the invocation journal" in llm_text(items[reminder_indexes[2]].content)
    # Entry repair appends current state after the replayed approval and
    # recovery notices; the resulting LLM request still supports execution.
    ensure_plan_state_reminder(runtime)
    builder, _ = runtime.build_context_builders()
    window = await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    _assert_execution_handoff(window.llm_messages)
