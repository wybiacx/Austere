from __future__ import annotations

import sqlite3

import pytest

from austere.core.persistence import (
    GraphMetadata,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
)
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from tests.helpers.sqlite_run_store import _make_run


def test_sqlite_tool_invocation_journal_round_trips_and_appends_events(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_journal")
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    journal = SQLiteToolInvocationJournal(store)
    record = ToolInvocationRecord(
        invocation_id="run_journal:step_1:call_1:1",
        run_id="run_journal",
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="make_artifact",
        arguments={"format": "txt"},
        risk=RiskLevel.WRITES_FS,
        provider="local",
    )

    journal.record_planned(record)
    journal.record_started(record.invocation_id)
    journal.record_finished(
        record.invocation_id,
        ToolResult(status="ok", text="done"),
        continue_batch=True,
        continue_graph=True,
    )

    restored = journal.get(record.invocation_id)
    assert restored is not None
    assert restored.status == ToolInvocationStatus.COMPLETED
    assert restored.result.text == "done"
    assert restored.continue_batch is True
    assert restored.continue_graph is True
    assert restored.risk == RiskLevel.WRITES_FS
    assert restored.arguments == {"format": "txt"}

    with sqlite3.connect(store.run_db_path("run_journal")) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM tool_invocation_events WHERE invocation_id = ?",
            (record.invocation_id,),
        ).fetchone()[0]
    assert count == 3


def test_sqlite_tool_invocation_journal_cascades_when_run_is_deleted(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_journal_delete")
    store.save_checkpoint(run, graph_name="react")
    journal = SQLiteToolInvocationJournal(store)
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id="run_journal_delete:step_1:call_1:1",
            run_id="run_journal_delete",
            step_id="step_1",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="make_artifact",
            arguments={"format": "txt"},
        )
    )

    store.delete("run_journal_delete")

    assert not store.run_db_path("run_journal_delete").exists()
    assert journal.records_for_run("run_journal_delete") == []
    assert journal.open_invocations("run_journal_delete") == []
    assert journal.mark_unknown_after_crash("run_journal_delete") == []
    journal.prune_after("run_journal_delete", created_after=0.0)
    assert not store.run_db_path("run_journal_delete").exists()


def test_sqlite_tool_invocation_journal_record_planned_propagates_persistence_errors(monkeypatch, tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_journal_error")
    store.save_checkpoint(run, graph_name="react")
    journal = SQLiteToolInvocationJournal(store)

    def fail_route(_invocation_id, _run_id):
        raise RuntimeError("route write failed")

    monkeypatch.setattr(store.index, "record_invocation_route", fail_route)

    with pytest.raises(RuntimeError, match="route write failed"):
        journal.record_planned(
            ToolInvocationRecord(
                invocation_id="run_journal_error:step_1:call_1:1",
                run_id="run_journal_error",
                step_id="step_1",
                node_id="tools",
                tool_call_id="call_1",
                batch_index=0,
                tool_name="echo",
                arguments={},
            )
        )
