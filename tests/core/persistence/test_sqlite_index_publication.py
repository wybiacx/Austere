from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from austere.core.persistence import RunCheckpoint, SQLiteRunStore, restore_run, rollback_sqlite, snapshot_run
from austere.core.persistence.object_store import ContentObjectStore
from austere.core.persistence.rollback_operation import RollbackOperation
from austere.core.persistence.run_data_store import RunDataStore
from tests.helpers.sqlite_run_store import _make_run


def _seed(store, run, phase=None):
    snapshot = snapshot_run(run, graph_name="initial")
    store.save(snapshot)
    if phase is None:
        return
    checkpoint = RunCheckpoint(checkpoint_id="target", run_id=run.id, sequence=1, kind="manual_save", snapshot=snapshot)
    store.save_run_checkpoint(checkpoint)
    operation = store.prepare_rollback(
        RollbackOperation(
            operation_id="recovery",
            checkpoint=checkpoint,
            original=snapshot,
            restore_workspace=False,
            revision=store.rollback_revision(run.id),
        )
    )
    finish = store.commit_rollback if phase == "committed" else store.abandon_rollback
    operation = finish(operation, snapshot)
    store.repair_rollback_index(run.id, operation=operation)


@pytest.mark.parametrize("writer", ["save", "save_checkpoint"])
@pytest.mark.parametrize("phase", [None, "committed", "abandoned"])
def test_uncontended_index_publication_does_not_reload_full_payloads(tmp_path, monkeypatch, writer, phase):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("fast-index")
    _seed(store, run, phase)
    run.state.iteration = 7
    snapshot = snapshot_run(run, graph_name="latest")

    def unexpected_read(*_args, **_kwargs):
        raise AssertionError("uncontended index publication reloaded a complete persisted payload")

    with monkeypatch.context() as patch:
        patch.setattr(RunDataStore, "_load_snapshot", unexpected_read)
        patch.setattr(ContentObjectStore, "read_bytes", unexpected_read)
        patch.setattr(RollbackOperation, "from_dict", classmethod(unexpected_read))
        if writer == "save":
            store.save(snapshot)
        else:
            store.save_checkpoint(run, graph_name="latest")
        [indexed] = store.index.list_records()
        assert indexed.graph_name == "latest"

    loaded = store.load(run.id)
    assert loaded.graph.name == "latest" and loaded.state["iteration"] == 7
    assert restore_run(loaded).artifacts.get("artifact_1").content == b"report bytes"
    if phase is not None:
        operation = store.rollback_operation(run.id)
        assert operation.phase == phase
        assert operation.index_dirty is False


def test_index_publisher_holds_source_writer_lock_through_acknowledgement(tmp_path, monkeypatch):
    first = SQLiteRunStore(tmp_path / "runs")
    second = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("publication-lock")
    _seed(first, run, "committed")
    first_snapshot = snapshot_run(run, graph_name="first-publisher")
    second_snapshot = snapshot_run(run, graph_name="second-writer")
    index_entered, release_index = threading.Event(), threading.Event()
    ack_entered, release_ack = threading.Event(), threading.Event()
    source_attempted, source_written = threading.Event(), threading.Event()
    actor = threading.local()
    trace = []
    upsert = first.index.upsert_record
    connect = RunDataStore._connect
    write_snapshot = RunDataStore._write_snapshot
    acknowledge = rollback_sqlite.acknowledge_index

    def held_upsert(**values):
        trace.append("first:index-entered")
        index_entered.set()
        assert release_index.wait(timeout=3), "index publication was not released"
        upsert(**values)
        trace.append("first:index-published")

    def traced_connect(data):
        conn = connect(data)

        def sql_trace(statement):
            if getattr(actor, "name", "") == "second" and statement.startswith(
                "UPDATE rollback_guard SET revision=revision+1"
            ):
                trace.append("second:source-attempted")
                source_attempted.set()

        conn.set_trace_callback(sql_trace)
        return conn

    def traced_write(data, conn, snapshot):
        write_snapshot(data, conn, snapshot)
        if getattr(actor, "name", "") == "second":
            trace.append("second:source-written")
            source_written.set()

    def held_ack(conn, expected=None):
        if getattr(actor, "name", "") == "first":
            trace.append("first:ack-entered")
            ack_entered.set()
            assert release_ack.wait(timeout=3), "index acknowledgement was not released"
        result = acknowledge(conn, expected)
        if getattr(actor, "name", "") == "first":
            trace.append("first:ack-written")
        return result

    def save(name, store, snapshot):
        actor.name = name
        store.save(snapshot)

    def assert_source_is_locked():
        # A zero-timeout writer probe proves lock ownership without a sleep
        # or an assumption about how quickly the competing thread is scheduled.
        with sqlite3.connect(first.run_db_path(run.id), timeout=0) as conn:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                conn.execute("BEGIN IMMEDIATE")

    monkeypatch.setattr(first.index, "upsert_record", held_upsert)
    monkeypatch.setattr(RunDataStore, "_connect", traced_connect)
    monkeypatch.setattr(RunDataStore, "_write_snapshot", traced_write)
    monkeypatch.setattr(rollback_sqlite, "acknowledge_index", held_ack)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_save = pool.submit(save, "first", first, first_snapshot)
        try:
            assert index_entered.wait(timeout=3), "first publisher did not reach the index"
            second_save = pool.submit(save, "second", second, second_snapshot)
            assert source_attempted.wait(timeout=3), "second writer did not attempt its source transaction"
            assert_source_is_locked()
            assert not source_written.is_set()
            release_index.set()
            assert ack_entered.wait(timeout=3), "first publisher did not reach acknowledgement"
            assert_source_is_locked()
            assert not source_written.is_set()
        finally:
            release_index.set()
            release_ack.set()
        first_save.result(timeout=5)
        second_save.result(timeout=5)

    assert trace.index("second:source-attempted") < trace.index("first:index-published")
    assert trace.index("first:index-published") < trace.index("first:ack-written")
    assert trace.index("first:ack-written") < trace.index("second:source-written")
    assert second.load(run.id).graph.name == "second-writer"
    [indexed] = first.index.list_records()
    assert indexed.graph_name == "second-writer"
    assert first.rollback_operation(run.id).index_dirty is False
