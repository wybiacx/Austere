from __future__ import annotations

from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_store import HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.persistence import (
    SQLiteRunStore,
    snapshot_run,
)
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall


def _runtime_for_sqlite_journal(tmp_path, store: SQLiteRunStore) -> AgentRuntimeV2:
    return AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        run_store_path=tmp_path / "runs",
        run_store=store,
    )


def _save_pending_tool_run(store: SQLiteRunStore, run_id: str, *, call_id: str = "call_1") -> None:
    run = Run(id=run_id, history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id=call_id, name="bash", arguments='{"command": "touch x"}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))
