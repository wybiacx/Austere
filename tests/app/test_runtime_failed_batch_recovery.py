from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.persistence import SQLiteRunStore, SQLiteToolInvocationJournal, snapshot_run
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.result import ToolResult, ToolTerminationKind
from austere.core.tools.flow.journal import ToolInvocationRecord
from tests.helpers.runtime_recovery import _runtime_for_sqlite_journal


@pytest.mark.parametrize("started_only", [False, True])
@pytest.mark.parametrize("historical", [False, True])
def test_failed_step_journal_recovery_respects_active_batch(tmp_path, started_only, historical):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="failed_batch", history=HistoryStore())
    calls = [
        ToolCall(id="a", name="echo", arguments='{"command":"same"}'),
        ToolCall(id="b", name="echo", arguments='{"command":"tail"}'),
    ]
    run.state.current_node = "tools"
    run.state.pending_tool_calls = calls
    run.state.steps.append(
        Step(
            id="failed_step",
            node_id="tools",
            inputs=ContextWindow(),
            output=StepOutput(error="callback failed"),
            usage=Usage(),
        )
    )
    if historical:
        run.state.steps.append(
            Step(
                id="new_batch",
                node_id="llm",
                inputs=ContextWindow(),
                output=StepOutput(tool_calls=calls),
                usage=Usage(),
            )
        )
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "failed_batch:failed_step:a:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=run.id,
            step_id="failed_step",
            node_id="tools",
            tool_call_id="a",
            batch_index=0,
            tool_name="echo",
            arguments={"command": "same"},
        )
    )
    journal.record_started(invocation_id)
    if not started_only:
        journal.record_finished(invocation_id, ToolResult(status="ok", text="same"))
    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    for _ in range(2):
        runtime.load_run(run.id)
        assert [call.id for call in runtime.run.state.pending_tool_calls] == (["a", "b"] if historical else ["b"])
        items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
        assert len(items) == 1
        assert items[0].content.invocation_id == invocation_id
        if started_only:
            assert items[0].content.result.termination.kind == ToolTerminationKind.UNKNOWN_AFTER_CRASH
