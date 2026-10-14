from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.persistence import (
    GraphMetadata,
    RunCheckpoint,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    WorkspaceMutation,
    restore_run,
    rollback_sqlite,
    snapshot_run,
)
from austere.core.persistence.errors import PersistenceError
from austere.core.persistence.index_store import RunIndexStore
from austere.core.persistence.rollback_operation import RollbackOperation
from austere.core.persistence.run_data_store import RunDataStore
from austere.core.runtime.human import mark_awaiting_human
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus


def _saved_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="index-recovery", history=HistoryStore())
    run.history.append_message(LLMMessage(role="user", content=[TextBlock("before")]))
    snapshot = snapshot_run(
        run, graph_name="plannable_react", graph_metadata=GraphMetadata(workspaces=(str(tmp_path),))
    )
    store.save(snapshot)
    return store, run, snapshot


def _settled_rollback(tmp_path, phase="committed"):
    store, run, target = _saved_run(tmp_path)
    checkpoint = RunCheckpoint("target", run.id, 1, "turn_start", target, target.graph.metadata)
    store.save_run_checkpoint(checkpoint)
    run.history.append_message(LLMMessage(role="user", content=[TextBlock("after")]))
    original = snapshot_run(run, graph_name="plannable_react", graph_metadata=target.graph.metadata)
    store.save(original)
    operation = store.prepare_rollback(
        RollbackOperation(
            "index-operation", checkpoint, original, restore_workspace=False, revision=store.rollback_revision(run.id)
        )
    )
    snapshot = target if phase == "committed" else original
    finish = store.commit_rollback if phase == "committed" else store.abandon_rollback
    operation = finish(operation, snapshot)
    operation = store.update_rollback(replace(operation, warnings=("previous index repair failure",)))
    return store, operation, snapshot


def _index_trigger(store, *, enabled):
    with sqlite3.connect(store.db_path) as conn:
        if enabled:
            conn.execute(
                "CREATE TRIGGER deny_index_write BEFORE INSERT ON runs "
                "BEGIN SELECT RAISE(FAIL, 'injected index write failure'); END"
            )
        else:
            conn.execute("DROP TRIGGER deny_index_write")


@pytest.mark.parametrize("phase", ["committed", "abandoned"])
@pytest.mark.parametrize("failure", ["os_error", "sqlite_error"])
def test_index_repair_failure_allows_reopen_load_and_explicit_retry(tmp_path, monkeypatch, caplog, phase, failure):
    store, operation, snapshot = _settled_rollback(tmp_path, phase)

    def fail_index(*_args, **_kwargs):
        raise OSError("injected index write failure")

    with monkeypatch.context() as patch:
        if failure == "os_error":
            patch.setattr(SQLiteRunStore, "_upsert_snapshot_index", fail_index)
        else:
            _index_trigger(store, enabled=True)
        reopened = SQLiteRunStore(tmp_path / "runs")
        assert reopened.load(operation.run_id).history == snapshot.history
        deferred = reopened.rollback_operation(operation.run_id)
        assert deferred.index_dirty
        assert deferred.warnings == operation.warnings
        assert any(
            "index repair deferred" in record.message and operation.run_id in record.message
            for record in caplog.records
        )
        runtime = AgentRuntimeV2(
            llm_config={},
            run_store=reopened,
            instruction_cwd=tmp_path,
            instructions=InstructionBundle(),
            memory_enabled=False,
        )
        runtime.load_run(operation.run_id)
        assert runtime.run_store.rollback_operation(operation.run_id).index_dirty
    if failure == "sqlite_error":
        _index_trigger(store, enabled=False)

    result = runtime.retry_rollback()

    assert result.recovery.phase == phase
    assert not result.warnings
    assert not reopened.rollback_operation(operation.run_id).index_dirty
    assert reopened.load(operation.run_id).history == snapshot.history


def test_missing_index_loads_valid_run_when_index_write_is_unavailable(tmp_path, caplog):
    store, run, snapshot = _saved_run(tmp_path)
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("DELETE FROM runs WHERE run_id = ?", (run.id,))
    _index_trigger(store, enabled=True)

    reopened = SQLiteRunStore(tmp_path / "runs")

    assert not reopened.index.run_record_exists(run.id)
    assert reopened.load(run.id).history == snapshot.history
    assert not reopened.index.run_record_exists(run.id)
    assert "index repair deferred" in caplog.text
    _index_trigger(store, enabled=False)
    assert reopened.repair_orphan_run_indexes(run_id=run.id) == 1
    assert reopened.index.run_exists(run.id)


def test_index_dirty_acknowledgement_failure_keeps_valid_run_readable(tmp_path, caplog):
    store, operation, snapshot = _settled_rollback(tmp_path)
    with sqlite3.connect(store.run_db_path(operation.run_id)) as conn:
        conn.execute(
            "CREATE TRIGGER deny_repair_marker BEFORE UPDATE ON rollback_operations "
            "BEGIN SELECT RAISE(FAIL, 'injected repair marker failure'); END"
        )

    reopened = SQLiteRunStore(tmp_path / "runs")

    assert reopened.load(operation.run_id).history == snapshot.history
    assert reopened.rollback_operation(operation.run_id).index_dirty
    assert "index repair deferred" in caplog.text
    with sqlite3.connect(store.run_db_path(operation.run_id)) as conn:
        conn.execute("DROP TRIGGER deny_repair_marker")
    assert reopened.repair_orphan_run_indexes(run_id=operation.run_id) == 1
    assert not reopened.rollback_operation(operation.run_id).index_dirty


def test_missing_index_does_not_translate_corrupt_run_data_to_not_found(tmp_path):
    store, run, _snapshot = _saved_run(tmp_path)
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("DELETE FROM runs WHERE run_id = ?", (run.id,))
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.execute("DROP TABLE run_meta")
    reopened = SQLiteRunStore(tmp_path / "runs")

    with pytest.raises(sqlite3.DatabaseError, match="run_meta"):
        reopened.load(run.id)


def test_automatic_repair_does_not_revive_explicitly_deleted_run(tmp_path):
    store, operation, _snapshot = _settled_rollback(tmp_path)
    store.index.delete_record(operation.run_id)

    reopened = SQLiteRunStore(tmp_path / "runs")

    assert reopened.index.run_record_exists(operation.run_id)
    assert not reopened.index.run_exists(operation.run_id)
    with pytest.raises(FileNotFoundError):
        reopened.load(operation.run_id)
    assert reopened.run_db_path(operation.run_id).exists()


def test_automatic_repair_does_not_hide_rollback_read_failure(tmp_path, monkeypatch):
    _settled_rollback(tmp_path)

    def fail_read(*_args):
        raise sqlite3.DatabaseError("rollback data unreadable")

    monkeypatch.setattr(SQLiteRunStore, "rollback_operation", fail_read)
    with pytest.raises(sqlite3.DatabaseError, match="rollback data unreadable"):
        SQLiteRunStore(tmp_path / "runs")


def test_automatic_repair_does_not_hide_non_io_failures(tmp_path, monkeypatch):
    _settled_rollback(tmp_path)

    def fail_index(*_args, **_kwargs):
        raise RuntimeError("unexpected repair failure")

    monkeypatch.setattr(SQLiteRunStore, "_upsert_snapshot_index", fail_index)
    with pytest.raises(RuntimeError, match="unexpected repair failure"):
        SQLiteRunStore(tmp_path / "runs")


@pytest.mark.parametrize("phase", ["committed", "abandoned"])
def test_index_repair_version_conflict_defers_without_blocking_reopen(tmp_path, monkeypatch, caplog, phase):
    writer, operation, snapshot = _settled_rollback(tmp_path, phase)
    original_update = SQLiteRunStore.update_rollback
    original_upsert = SQLiteRunStore._upsert_snapshot_index
    interleaved = []

    def publish_after_other_store(self, stale_snapshot, data, **kwargs):
        assert self is not writer
        assert not interleaved
        current = writer.rollback_operation(operation.run_id)
        advanced = original_update(
            writer, replace(current, gc_pending=False, warnings=("other store completed object cleanup",))
        )
        interleaved.append(advanced)
        # Both updates use the real SQLite compare-and-swap. Only their
        # scheduling is controlled: the constructor now owns stale progress.
        return original_upsert(self, stale_snapshot, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteRunStore, "_upsert_snapshot_index", publish_after_other_store)
        reopened = SQLiteRunStore(tmp_path / "runs")

    assert len(interleaved) == 1
    saved = reopened.rollback_operation(operation.run_id)
    assert saved == interleaved[0]
    assert saved.index_dirty
    assert not saved.gc_pending
    assert "rollback progress changed" in caplog.text
    assert "index repair deferred" in caplog.text
    assert reopened.load(operation.run_id).history == snapshot.history
    assert reopened.repair_orphan_run_indexes(run_id=operation.run_id) == 1
    repaired = reopened.rollback_operation(operation.run_id)
    assert not repaired.index_dirty
    assert repaired.version == saved.version + 1
    assert repaired.warnings == saved.warnings
    assert not repaired.gc_pending


def test_index_repair_does_not_hide_unrelated_persistence_failures(tmp_path, monkeypatch):
    _settled_rollback(tmp_path)

    def fail_update(*_args, **_kwargs):
        raise PersistenceError("invalid rollback state")

    monkeypatch.setattr(SQLiteRunStore, "_upsert_snapshot_index", fail_update)
    with pytest.raises(PersistenceError, match="invalid rollback state"):
        SQLiteRunStore(tmp_path / "runs")


def _waiting_snapshot(snapshot):
    run = restore_run(snapshot)
    run.state.current_node = "human"
    run.state.done = False
    mark_awaiting_human(run.state)
    run.history.append_message(LLMMessage(role="user", content=[TextBlock("newer concurrent conversation")]))
    return snapshot_run(
        run,
        graph_name=snapshot.graph.name,
        graph_metadata=snapshot.graph.metadata,
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
    )


def _assert_waiting_projection_and_index(store, snapshot):
    loaded = store.load(snapshot.run_id)
    assert loaded.history == snapshot.history
    assert loaded.state == snapshot.state
    # Inspect the index directly before another automatic repair can mask a
    # stale publication. Both explicit load and run discovery must agree.
    record = next(item for item in store.index.list_records() if item.run_id == snapshot.run_id)
    assert (record.status, record.current_node) == ("waiting", "human")
    assert [item.run_id for item in store.index.list_resumable_records((), limit=10)] == [snapshot.run_id]


@pytest.mark.parametrize("phase", ["committed", "abandoned"])
@pytest.mark.parametrize("competing_save", ["save", "save_checkpoint"])
def test_startup_index_repair_does_not_overwrite_newer_saved_projection(tmp_path, monkeypatch, phase, competing_save):
    writer, operation, stale_snapshot = _settled_rollback(tmp_path, phase)
    newer = _waiting_snapshot(stale_snapshot)
    original_upsert = SQLiteRunStore._upsert_snapshot_index
    interleaved = []

    def publish_after_newer_save(self, snapshot, data, **kwargs):
        if self is not writer and not interleaved:
            assert snapshot.state == stale_snapshot.state
            interleaved.append(snapshot)
            if competing_save == "save":
                writer.save(newer)
            else:
                writer.save_checkpoint(
                    restore_run(newer), graph_name=newer.graph.name, graph_metadata=newer.graph.metadata
                )
            _assert_waiting_projection_and_index(writer, newer)
        return original_upsert(self, snapshot, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteRunStore, "_upsert_snapshot_index", publish_after_newer_save)
        reopened = SQLiteRunStore(tmp_path / "runs")

    assert len(interleaved) == 1
    _assert_waiting_projection_and_index(reopened, newer)
    assert not reopened.rollback_operation(operation.run_id).index_dirty
    _assert_waiting_projection_and_index(SQLiteRunStore(tmp_path / "runs"), newer)


@pytest.mark.parametrize("phase", ["committed", "abandoned"])
def test_explicit_index_repair_does_not_publish_snapshot_older_than_current_run(tmp_path, monkeypatch, phase):
    writer = SQLiteRunStore(tmp_path / "runs")
    repairing, operation, stale_snapshot = _settled_rollback(tmp_path, phase)
    newer = _waiting_snapshot(stale_snapshot)
    original_upsert = SQLiteRunStore._upsert_snapshot_index
    interleaved = []

    def publish_after_newer_save(self, snapshot, data, **kwargs):
        if self is repairing and not interleaved:
            assert snapshot.state == stale_snapshot.state
            interleaved.append(snapshot)
            writer.save(newer)
        return original_upsert(self, snapshot, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteRunStore, "_upsert_snapshot_index", publish_after_newer_save)
        repairing.repair_rollback_index(operation.run_id)

    assert len(interleaved) == 1
    _assert_waiting_projection_and_index(repairing, newer)
    _assert_waiting_projection_and_index(SQLiteRunStore(tmp_path / "runs"), newer)


@pytest.mark.parametrize("delayed_save", ["save", "save_checkpoint"])
def test_delayed_save_index_publication_does_not_overwrite_newer_save(tmp_path, monkeypatch, delayed_save):
    writer = SQLiteRunStore(tmp_path / "runs")
    delayed, old_run, stale_snapshot = _saved_run(tmp_path)
    newer = _waiting_snapshot(stale_snapshot)
    interleaved = []
    if delayed_save == "save":
        original_save = RunDataStore.save_snapshot

        def save_then_interleave(data, snapshot):
            result = original_save(data, snapshot)
            if snapshot is stale_snapshot:
                assert not interleaved
                interleaved.append(snapshot)
                writer.save(newer)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(RunDataStore, "save_snapshot", save_then_interleave)
            delayed.save(stale_snapshot)
    else:
        original_save = RunDataStore.save_run_projection

        def save_then_interleave(data, run, **kwargs):
            result = original_save(data, run, **kwargs)
            if run is old_run:
                assert not interleaved
                interleaved.append(run)
                writer.save(newer)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(RunDataStore, "save_run_projection", save_then_interleave)
            delayed.save_checkpoint(
                old_run, graph_name=stale_snapshot.graph.name, graph_metadata=stale_snapshot.graph.metadata
            )

    assert len(interleaved) == 1
    _assert_waiting_projection_and_index(delayed, newer)
    _assert_waiting_projection_and_index(SQLiteRunStore(tmp_path / "runs"), newer)


def test_startup_repair_checks_only_marked_rollbacks_while_explicit_repair_needs_no_marker(tmp_path):
    store, operation, previous = _settled_rollback(tmp_path)
    run_dir = store.run_db_path(operation.run_id).parent
    assert rollback_sqlite.has_marker(run_dir)
    store.repair_orphan_run_indexes(run_id=operation.run_id)
    newer = _waiting_snapshot(previous)
    _index_trigger(store, enabled=True)
    with pytest.raises(sqlite3.IntegrityError, match="injected index write failure"):
        store.save(newer)
    _index_trigger(store, enabled=False)
    (run_dir / rollback_sqlite.ROLLBACK_MARKER_NAME).unlink()

    reopened = SQLiteRunStore(tmp_path / "runs")

    assert reopened.rollback_operation(operation.run_id).index_dirty
    assert reopened.repair_orphan_run_indexes(run_id=operation.run_id) == 1
    assert not reopened.rollback_operation(operation.run_id).index_dirty
    _assert_waiting_projection_and_index(reopened, newer)


@pytest.mark.parametrize("phase", ["committed", "abandoned"])
@pytest.mark.parametrize("saving", ["save", "save_checkpoint"])
def test_ordinary_save_index_failure_remains_repairable_after_rollback(tmp_path, phase, saving):
    store, operation, previous = _settled_rollback(tmp_path, phase)
    store.repair_orphan_run_indexes(run_id=operation.run_id)
    clean = store.rollback_operation(operation.run_id)
    assert not clean.index_dirty
    newer = _waiting_snapshot(previous)
    _index_trigger(store, enabled=True)

    with pytest.raises(sqlite3.IntegrityError, match="injected index write failure"):
        if saving == "save":
            store.save(newer)
        else:
            store.save_checkpoint(restore_run(newer), graph_name=newer.graph.name, graph_metadata=newer.graph.metadata)

    saved = store.load(operation.run_id)
    assert saved.history == newer.history
    assert saved.state == newer.state
    pending = store.rollback_operation(operation.run_id)
    assert pending.phase == phase
    assert pending.index_dirty
    assert pending.version == clean.version + 1
    record = next(item for item in store.index.list_records() if item.run_id == operation.run_id)
    assert (record.status, record.current_node) == ("incomplete", "-")
    _index_trigger(store, enabled=False)

    reopened = SQLiteRunStore(tmp_path / "runs")

    _assert_waiting_projection_and_index(reopened, newer)
    assert not reopened.rollback_operation(operation.run_id).index_dirty
    _assert_waiting_projection_and_index(SQLiteRunStore(tmp_path / "runs"), newer)


@pytest.mark.parametrize("repairing", ["startup", "explicit"])
def test_index_repair_preserves_tombstone_inserted_before_index_publication(tmp_path, monkeypatch, repairing):
    writer = SQLiteRunStore(tmp_path / "runs")
    repairer, operation, _snapshot = _settled_rollback(tmp_path)
    original_upsert = RunIndexStore.upsert_record
    interleaved = []

    def publish_after_tombstone(index, **kwargs):
        if index is not writer.index and not interleaved:
            interleaved.append(kwargs["run_id"])
            # Only the index transaction participates here, so this also
            # works while the repair publisher holds its source writer lock.
            writer.index.delete_record(operation.run_id)
            assert not writer.index.run_exists(operation.run_id)
        return original_upsert(index, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(RunIndexStore, "upsert_record", publish_after_tombstone)
        if repairing == "startup":
            repairer = SQLiteRunStore(tmp_path / "runs")
        else:
            repairer.repair_rollback_index(operation.run_id)

    assert interleaved == [operation.run_id]
    assert repairer.index.run_record_exists(operation.run_id)
    assert not repairer.index.run_exists(operation.run_id)
    assert repairer.index.list_resumable_records((), limit=10) == []
    with pytest.raises(FileNotFoundError):
        repairer.load(operation.run_id)
    assert repairer.run_db_path(operation.run_id).exists()
    reopened = SQLiteRunStore(tmp_path / "runs")
    assert not reopened.index.run_exists(operation.run_id)
    with pytest.raises(FileNotFoundError):
        reopened.load(operation.run_id)


def _run_with_journal_and_checkpoint(tmp_path, *, completed=True):
    store, run, snapshot = _saved_run(tmp_path)
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="call", name="echo", arguments="{}")]
    snapshot = snapshot_run(run, graph_name="plannable_react", graph_metadata=snapshot.graph.metadata)
    store.save(snapshot)
    checkpoint = RunCheckpoint("journal-checkpoint", run.id, 7, "turn_start", snapshot, snapshot.graph.metadata)
    store.save_run_checkpoint(checkpoint)
    mutation = WorkspaceMutation(
        mutation_id="mutation",
        run_id=run.id,
        checkpoint_id=checkpoint.checkpoint_id,
        step_id="step",
        invocation_id="invocation",
        tool_name="write_file",
        operations=(),
    )
    store.record_workspace_mutation(mutation)
    journal = SQLiteToolInvocationJournal(store)
    record = ToolInvocationRecord("invocation", run.id, "step", "tools", "call", 0, "echo", {})
    journal.record_planned(record)
    journal.record_started(record.invocation_id)
    if completed:
        journal.record_finished(record.invocation_id, ToolResult(status="ok", text="already executed"))
    return store, run, checkpoint, mutation, record


@pytest.mark.parametrize("completed", [False, True])
def test_missing_index_runtime_recovers_journal_before_resuming_tools(tmp_path, completed):
    store, run, checkpoint, _mutation, record = _run_with_journal_and_checkpoint(tmp_path, completed=completed)
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("DELETE FROM runs WHERE run_id = ?", (run.id,))
    _index_trigger(store, enabled=True)
    reopened = SQLiteRunStore(tmp_path / "runs")
    runtime = AgentRuntimeV2(
        llm_config={},
        run_store=reopened,
        instruction_cwd=tmp_path,
        instructions=InstructionBundle(),
        memory_enabled=False,
    )

    runtime.load_run(run.id)

    assert not reopened.index.run_record_exists(run.id)
    assert runtime.run.state.pending_tool_calls == []
    assert runtime.persistence.active_checkpoint_id == checkpoint.checkpoint_id
    observations = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(observations) == 1
    assert observations[0].content.tool_call_id == record.tool_call_id
    recovered = runtime.tool_journal.records_for_run(run.id)
    assert len(recovered) == 1
    assert recovered[0].status == (
        ToolInvocationStatus.COMPLETED if completed else ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    )
    assert runtime.tool_journal.get(record.invocation_id).status == recovered[0].status


def test_missing_index_preserves_checkpoint_and_mutation_read_queries(tmp_path):
    store, run, checkpoint, mutation, _record = _run_with_journal_and_checkpoint(tmp_path)
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("DELETE FROM runs WHERE run_id = ?", (run.id,))
    _index_trigger(store, enabled=True)
    reopened = SQLiteRunStore(tmp_path / "runs")

    assert [item.checkpoint_id for item in reopened.list_run_checkpoints(run.id)] == [checkpoint.checkpoint_id]
    assert reopened.load_run_checkpoint(run.id, checkpoint.checkpoint_id).checkpoint_id == checkpoint.checkpoint_id
    assert reopened.next_run_checkpoint_sequence(run.id) == checkpoint.sequence + 1
    assert reopened.list_workspace_mutations(run.id, strict=True) == [mutation]


def test_deleted_run_keeps_journal_checkpoint_and_mutation_reads_hidden(tmp_path):
    store, run, checkpoint, _mutation, _record = _run_with_journal_and_checkpoint(tmp_path)
    store.index.delete_record(run.id)
    reopened = SQLiteRunStore(tmp_path / "runs")
    journal = SQLiteToolInvocationJournal(reopened)

    assert journal.records_for_run(run.id) == []
    assert journal.open_invocations(run.id) == []
    assert journal.mark_unknown_after_crash(run.id) == []
    assert reopened.list_run_checkpoints(run.id) == []
    assert reopened.next_run_checkpoint_sequence(run.id) == 1
    assert reopened.list_workspace_mutations(run.id, strict=True) == []
    with pytest.raises(FileNotFoundError):
        reopened.load_run_checkpoint(run.id, checkpoint.checkpoint_id)
