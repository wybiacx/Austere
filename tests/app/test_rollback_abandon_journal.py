from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItemKind
from austere.core.context.window import ContextWindow
from austere.core.instructions import InstructionBundle
from austere.core.llm.messages import LLMMessage, LLMToolCall, TextBlock, llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import Graph
from austere.core.orchestration.metadata import GraphMetadata
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.persistence import SQLiteRunStore, SQLiteToolInvocationJournal
from austere.core.persistence.errors import PersistenceError
from austere.core.persistence.rollback_operation import RollbackOperation, RollbackPendingError
from austere.core.runtime.event import EventKind
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult, ToolTerminationKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.providers.local import LocalToolProvider


@dataclass
class _Case:
    runtime: AgentRuntimeV2
    checkpoint_id: str
    provider: LocalToolProvider
    counts: dict[str, int]


def _runtime(root, provider):
    runtime = AgentRuntimeV2(
        llm_config={},
        instruction_cwd=root,
        mcp_workspace=[str(root)],
        instructions=InstructionBundle(),
        memory_enabled=False,
        skills_enabled=False,
        run_store=SQLiteRunStore(root / "runs"),
        autosave=True,
    )
    runtime.tooling.provider = provider
    runtime.tooling.executor = ToolExecutor(provider, journal=runtime.tool_journal)
    return runtime


def _case(root, *, tail=False):
    counts = {}
    provider = LocalToolProvider()

    async def counter(key):
        counts[key] = counts.get(key, 0) + 1
        return f"{key}: {counts[key]}"

    provider.register(
        "counter",
        "Count a local effect",
        {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]},
        counter,
        risk=RiskLevel.SAFE,
    )
    runtime = _runtime(root, provider)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    calls = [ToolCall(id="head", name="counter", arguments='{"key":"head"}')]
    if tail:
        calls.append(ToolCall(id="tail", name="counter", arguments='{"key":"tail"}'))
    runtime.run.state.current_node = "tools"
    runtime.run.state.pending_tool_calls = calls
    runtime.history.append_message(
        LLMMessage(
            role="assistant",
            tool_calls=[
                LLMToolCall(id=call.id, name=call.name, arguments=json.loads(call.arguments)) for call in calls
            ],
        )
    )
    return _Case(runtime, checkpoint.checkpoint_id, provider, counts)


async def _execute_head_without_history(case):
    def interrupted_audit(kind, payload):
        if kind == EventKind.TOOL_CALL_COMPLETED:
            raise OSError("interrupted after durable tool result, before node history commit")

    runtime = case.runtime
    context = NodeContext(
        window=ContextWindow(llm_messages=[]),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="interrupted_step",
        node_id="tools",
        emit=interrupted_audit,
        artifacts=runtime.run.artifacts,
    )
    with pytest.raises(OSError, match="interrupted after durable"):
        await ToolNode("tools", runtime.executor).run(context)
    assert case.counts == {"head": 1}
    assert not list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert runtime.tool_journal.records_for_run(runtime.run.id)[0].status == ToolInvocationStatus.COMPLETED


def _load_pending_rollback(root, case, *, original=None):
    runtime = case.runtime
    store = runtime.run_store
    # Model a process exit after rollback preparation but before file/commit
    # work. The original projection still has an interrupted tools batch.
    store.prepare_rollback(
        RollbackOperation(
            operation_id=uuid.uuid4().hex,
            checkpoint=store.load_run_checkpoint(runtime.run.id, case.checkpoint_id),
            original=original if original is not None else runtime.snapshot(),
            restore_workspace=False,
            revision=store.rollback_revision(runtime.run.id),
        )
    )
    restored = _runtime(root, case.provider)
    restored.load_run(runtime.run.id)
    assert restored.rollback_recovery().pending
    assert not restored.can_resume()
    return restored


async def _resume_tools(runtime):
    assert runtime.can_resume()
    await GraphEngine(tool_reminder_provider=runtime.collect_tool_reminders).run(
        Graph(nodes={"tools": ToolNode("tools", runtime.executor)}, entry="tools"),
        runtime.run,
        checkpoint=runtime.checkpoint_run if runtime.autosave else None,
    )


def _observations(runtime):
    return [item.content for item in runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)]


def _abandon_notices(runtime):
    return [
        item
        for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)
        if item.metadata.source == "rollback_recovery" and item.metadata.reason == "abandoned"
    ]


def _assert_tool_message_order(runtime):
    pending = set()
    for item in runtime.history.items():
        if item.kind == HistoryItemKind.TOOL_RESULT:
            pending.discard(item.content.tool_call_id)
        elif item.kind == HistoryItemKind.MESSAGE:
            assert not pending, f"message inserted before results for {sorted(pending)}"
            pending.update(call.id for call in item.content.tool_calls)


@pytest.mark.asyncio
async def test_abandon_reconciles_completed_tool_before_resuming(tmp_path):
    case = _case(tmp_path)
    await _execute_head_without_history(case)
    original = case.runtime.snapshot(graph_name="manual_compact", graph_version=2)
    original = replace(
        original,
        graph=replace(
            original.graph,
            metadata=GraphMetadata(cwd=str(tmp_path), workspaces=(str(tmp_path),), tool_mode="sandbox"),
        ),
        created_at=123.0,
    )
    restored = _load_pending_rollback(tmp_path, case, original=original)

    restored.abandon_rollback()
    saved_after_abandon = restored.run_store.load(restored.run.id)
    terminal = restored.run_store.rollback_operation(restored.run.id)
    assert saved_after_abandon.graph == terminal.original.graph == original.graph
    assert saved_after_abandon.created_at == terminal.original.created_at == 123.0
    assert saved_after_abandon.runtime_instructions is None
    assert terminal.original.runtime_instructions is None
    await _resume_tools(restored)

    assert case.counts == {"head": 1}
    assert [observation.tool_call_id for observation in _observations(restored)] == ["head"]
    assert _observations(restored)[0].recovery is not None
    assert len(_abandon_notices(restored)) == 1
    _assert_tool_message_order(restored)
    assert saved_after_abandon.state["pending_tool_calls"] == []


@pytest.mark.asyncio
async def test_abandon_allows_concurrent_index_and_journal_maintenance(tmp_path, monkeypatch):
    case = _case(tmp_path)
    await _execute_head_without_history(case)
    restored = _load_pending_rollback(tmp_path, case)
    publish = restored.run_store.save_rollback_projection

    def maintain_then_publish(operation, snapshot):
        other = SQLiteRunStore(tmp_path / "runs")
        maintained = other.rollback_operation(restored.run.id)
        assert maintained.version > operation.version
        assert not maintained.index_dirty
        revision = other.rollback_revision(restored.run.id)
        assert SQLiteToolInvocationJournal(other).mark_unknown_after_crash(restored.run.id) == []
        assert other.rollback_revision(restored.run.id) > revision
        return publish(operation, snapshot)

    monkeypatch.setattr(restored.run_store, "save_rollback_projection", maintain_then_publish)
    assert restored.abandon_rollback().phase == "abandoned"
    restored.load_run(restored.run.id)
    assert restored.run.state.pending_tool_calls == []
    assert case.counts == {"head": 1}
    assert len(_observations(restored)) == 1
    assert len(_abandon_notices(restored)) == 1
    _assert_tool_message_order(restored)


@pytest.mark.parametrize("autosave", [False, True])
@pytest.mark.asyncio
async def test_abandon_preserves_unexecuted_tail_and_defers_notice_until_results(tmp_path, autosave):
    case = _case(tmp_path, tail=True)
    await _execute_head_without_history(case)
    restored = _load_pending_rollback(tmp_path, case)
    restored.options.autosave = autosave

    restored.abandon_rollback()

    assert [call.id for call in restored.run.state.pending_tool_calls] == ["tail"]
    assert not _abandon_notices(restored)
    _assert_tool_message_order(restored)
    await _resume_tools(restored)
    assert case.counts == {"head": 1, "tail": 1}
    assert [observation.tool_call_id for observation in _observations(restored)] == ["head", "tail"]
    assert len(_abandon_notices(restored)) == 1
    _assert_tool_message_order(restored)


@pytest.mark.parametrize("ending", ["denied", "canceled", "stop_batch"])
@pytest.mark.asyncio
async def test_abandon_replays_terminal_batch_controls_without_running_tail(tmp_path, ending):
    case = _case(tmp_path, tail=True)
    runtime = case.runtime
    record = _record(runtime)
    runtime.tool_journal.record_planned(record)
    if ending == "canceled":
        runtime.tool_journal.record_canceled(record.invocation_id, "user stop")
    else:
        runtime.tool_journal.record_finished(
            record.invocation_id,
            ToolResult(status="denied" if ending == "denied" else "ok", text=ending),
            continue_batch=False,
            continue_graph=True,
        )
    restored = _load_pending_rollback(tmp_path, case)

    restored.abandon_rollback()

    assert restored.run.state.pending_tool_calls == []
    observations = _observations(restored)
    assert [observation.tool_call_id for observation in observations] == ["head", "tail"]
    assert observations[1].result.termination.kind in {
        ToolTerminationKind.CANCELED,
        ToolTerminationKind.SKIPPED_AFTER_DENIAL,
    }
    await _resume_tools(restored)
    assert not case.counts
    _assert_tool_message_order(restored)


def _record(runtime, *, step_id="interrupted_step"):
    return ToolInvocationRecord(
        invocation_id=f"{runtime.run.id}:{step_id}:head:0",
        run_id=runtime.run.id,
        step_id=step_id,
        node_id="tools",
        tool_call_id="head",
        batch_index=0,
        tool_name="counter",
        arguments={"key": "head"},
        risk=RiskLevel.SAFE,
        provider="local",
    )


@pytest.mark.asyncio
async def test_abandon_marks_started_tool_unknown_instead_of_retrying_effect(tmp_path):
    case = _case(tmp_path)
    record = _record(case.runtime)
    case.runtime.tool_journal.record_planned(record)
    case.runtime.tool_journal.record_started(record.invocation_id)
    await case.provider.invoke("counter", {"key": "head"})
    restored = _load_pending_rollback(tmp_path, case)

    restored.abandon_rollback()
    await _resume_tools(restored)

    assert case.counts == {"head": 1}
    assert restored.tool_journal.get(record.invocation_id).status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    assert _observations(restored)[0].result.termination.kind == ToolTerminationKind.UNKNOWN_AFTER_CRASH
    assert any(event.kind == EventKind.TOOL_INVOCATION_UNKNOWN for event in restored.run.events)
    _assert_tool_message_order(restored)


@pytest.mark.asyncio
async def test_abandon_does_not_remove_later_call_reusing_completed_call_id(tmp_path):
    case = _case(tmp_path)
    runtime = case.runtime
    record = _record(runtime, step_id="older_tools")
    result = ToolResult(status="ok", text="old result")
    runtime.tool_journal.record_planned(record)
    runtime.tool_journal.record_finished(record.invocation_id, result)
    runtime.history.append_tool_observation(
        ToolObservation(
            tool_call_id="head",
            tool_name="counter",
            arguments={"key": "head"},
            result=result,
            invocation_id=record.invocation_id,
        ),
        metadata=HistoryMetadata(run_id=runtime.run.id, step_id=record.step_id, node_id="tools"),
    )
    runtime.run.state.steps.extend(
        [
            Step(
                id="older_tools",
                node_id="tools",
                inputs=ContextWindow(llm_messages=[]),
                output=StepOutput(),
                usage=Usage(),
            ),
            Step(
                id="newer_llm", node_id="llm", inputs=ContextWindow(llm_messages=[]), output=StepOutput(), usage=Usage()
            ),
        ]
    )
    runtime.history.append_message(
        LLMMessage(role="assistant", tool_calls=[LLMToolCall(id="head", name="counter", arguments={"key": "head"})])
    )
    restored = _load_pending_rollback(tmp_path, case)

    restored.abandon_rollback()

    assert [call.id for call in restored.run.state.pending_tool_calls] == ["head"]
    await _resume_tools(restored)
    assert case.counts == {"head": 1}
    assert len(_observations(restored)) == 2
    _assert_tool_message_order(restored)


@pytest.mark.parametrize("failure_point", ["reconcile", "save_reconciled_projection"])
@pytest.mark.asyncio
async def test_abandon_reconciliation_failure_blocks_graph_until_reload(monkeypatch, tmp_path, failure_point):
    case = _case(tmp_path)
    await _execute_head_without_history(case)
    restored = _load_pending_rollback(tmp_path, case)

    def fail_reconcile(run_id):
        raise OSError("injected journal reconciliation failure")

    def fail_save(operation, snapshot):
        raise OSError("injected reconciled projection save failure")

    with monkeypatch.context() as patch:
        if failure_point == "reconcile":
            patch.setattr(restored.tool_journal, "mark_unknown_after_crash", fail_reconcile)
        else:
            patch.setattr(restored.run_store, "save_rollback_projection", fail_save)
        with pytest.raises(PersistenceError, match="reload"):
            restored.abandon_rollback()
    assert restored.rollback_recovery().phase == "abandoned"
    assert not restored.can_resume()
    with pytest.raises(RollbackPendingError):
        restored.begin_turn("do not run")
    with pytest.raises(RollbackPendingError):
        restored.save_run()

    restored.load_run(restored.run.id)
    await _resume_tools(restored)
    assert case.counts == {"head": 1}
    assert len(_observations(restored)) == 1
    assert len(_abandon_notices(restored)) == 1
    _assert_tool_message_order(restored)
    restored.save_run()
    restored.load_run(restored.run.id)
    assert len(_abandon_notices(restored)) == 1
    assert "abandon" in llm_message_text(_abandon_notices(restored)[0].content).lower()


@pytest.mark.parametrize("interleave", ["before_journal", "before_publish"])
@pytest.mark.parametrize("save_kind", ["snapshot", "checkpoint"])
@pytest.mark.asyncio
async def test_abandon_preserves_history_saved_by_another_instance(tmp_path, monkeypatch, interleave, save_kind):
    case = _case(tmp_path)
    await _execute_head_without_history(case)
    restored = _load_pending_rollback(tmp_path, case)
    other = _runtime(tmp_path, case.provider)
    marker = "Message saved by the other instance during abandonment"

    def concurrent_save():
        assert other.run_store.rollback_operation(restored.run.id).phase == "abandoned"
        other.load_run(restored.run.id)
        other.history.append_message(LLMMessage(role="user", content=[TextBlock(marker)]))
        if save_kind == "snapshot":
            saved = other.run_store.load(other.run.id)
            # Keep the timestamp unchanged: the content must be checked too.
            other.run_store.save(replace(other.snapshot(), updated_at=saved.updated_at))
        else:
            other.checkpoint_run()
        assert any(marker in str(item) for item in other.run_store.load(other.run.id).history)

    target = restored.tool_journal if interleave == "before_journal" else restored.run_store
    method = "mark_unknown_after_crash" if interleave == "before_journal" else "save_rollback_projection"
    original = getattr(target, method)

    def save_then_continue(*args, **kwargs):
        concurrent_save()
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(target, method, save_then_continue)
        with pytest.raises(PersistenceError, match="reload"):
            restored.abandon_rollback()

    assert restored.rollback_recovery().phase == "abandoned"
    assert not restored.can_resume()
    with pytest.raises(RollbackPendingError):
        restored.save_run()
    assert any(marker in str(item) for item in other.run_store.load(other.run.id).history)
    restored.load_run(other.run.id)
    assert any(
        marker in llm_message_text(item.content) for item in restored.history.items(kind=HistoryItemKind.MESSAGE)
    )
    assert restored.run.state.pending_tool_calls == []
    assert case.counts == {"head": 1}
    assert len(_observations(restored)) == 1
    assert len(_abandon_notices(restored)) == 1
