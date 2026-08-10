from __future__ import annotations

import json
import sqlite3

import pytest

from austere.core.persistence import (
    GraphMetadata,
    PersistenceError,
    RunCheckpoint,
    SnapshotVersionError,
    SQLiteRunStore,
    snapshot_run,
)
from austere.core.persistence.run_data_store import RunDataStore
from tests.helpers.sqlite_run_store import _make_run


def test_run_data_store_rejects_legacy_v4_snapshot(tmp_path):
    run_id = "run_legacy_runtime_instructions"
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    db_path = run_dir / "run.sqlite3"
    state = {
        "iteration": 0,
        "current_node": None,
        "done": True,
        "pending_tool_calls": [],
        "data": {},
    }
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE run_meta (
                run_id TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL,
                graph_name TEXT NOT NULL,
                graph_version INTEGER NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE state_entities (
                entity_hash TEXT PRIMARY KEY,
                state_json TEXT NOT NULL
            );
            CREATE TABLE current_state (
                state_hash TEXT NOT NULL REFERENCES state_entities(entity_hash)
            );
            CREATE TABLE history_entities (
                entity_hash TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                ts REAL NOT NULL,
                metadata_json TEXT NOT NULL,
                content_json TEXT NOT NULL
            );
            CREATE TABLE artifact_entities (
                entity_hash TEXT PRIMARY KEY,
                artifact_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                uri TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                content_hash TEXT NOT NULL
            );
            CREATE TABLE step_entities (
                entity_hash TEXT PRIMARY KEY,
                step_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                inputs_json TEXT NOT NULL,
                output_json TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                duration_ms INTEGER NOT NULL
            );
            CREATE TABLE event_entities (
                entity_hash TEXT PRIMARY KEY,
                step_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                ts REAL NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE current_history_refs (
                position INTEGER PRIMARY KEY,
                item_id TEXT NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES history_entities(entity_hash)
            );
            CREATE TABLE current_artifact_refs (
                position INTEGER PRIMARY KEY,
                artifact_id TEXT NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES artifact_entities(entity_hash)
            );
            CREATE TABLE current_step_refs (
                position INTEGER PRIMARY KEY,
                step_id TEXT NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES step_entities(entity_hash)
            );
            CREATE TABLE current_event_refs (
                scope TEXT NOT NULL,
                position INTEGER NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES event_entities(entity_hash),
                PRIMARY KEY (scope, position)
            );
            CREATE TABLE run_checkpoints (
                checkpoint_id TEXT PRIMARY KEY,
                sequence INTEGER NOT NULL,
                kind TEXT NOT NULL,
                created_at REAL NOT NULL,
                summary TEXT NOT NULL,
                graph_name TEXT NOT NULL,
                graph_version INTEGER NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                snapshot_graph_metadata_json TEXT NOT NULL,
                snapshot_created_at REAL NOT NULL,
                snapshot_updated_at REAL NOT NULL,
                state_hash TEXT NOT NULL REFERENCES state_entities(entity_hash)
            );
            """
        )
        conn.execute(
            """
            INSERT INTO run_meta (
                run_id, schema_version, graph_name, graph_version, graph_metadata_json, created_at, updated_at
            )
            VALUES (?, 4, 'react', 1, '{}', 1.0, 1.0)
            """,
            (run_id,),
        )
        conn.execute(
            "INSERT INTO state_entities (entity_hash, state_json) VALUES ('state_1', ?)",
            (json.dumps(state),),
        )
        conn.execute("INSERT INTO current_state (state_hash) VALUES ('state_1')")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version: 4"):
        RunDataStore.open_existing(run_dir, run_id).load_snapshot()


def test_sqlite_run_store_marks_unsupported_schema_version_as_corrupted(tmp_path):
    store = SQLiteRunStore(tmp_path / "sqlite")
    store.save(snapshot_run(_make_run("old_schema"), graph_name="sqlite"))
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE runs SET schema_version = 999 WHERE run_id = 'old_schema'")

    records = [record for record in store.list_records() if record.run_id == "old_schema"]

    assert len(records) == 1
    assert records[0].status == "corrupted"
    assert "unsupported snapshot schema version: 999" in records[0].error
    assert records[0].graph_name == "sqlite"


def test_sqlite_run_store_rejects_obsolete_checkpoint_schema(tmp_path):
    db_path = tmp_path / "runs.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL,
                graph_name TEXT NOT NULL,
                graph_version INTEGER NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                status TEXT NOT NULL,
                current_node TEXT NOT NULL,
                workspace TEXT NOT NULL,
                workspaces_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                deleted_at REAL
            );
            CREATE TABLE artifacts (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                artifact_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                uri TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                content_blob BLOB,
                PRIMARY KEY (run_id, artifact_id)
            );
            CREATE TABLE run_checkpoints (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                checkpoint_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                kind TEXT NOT NULL,
                created_at REAL NOT NULL,
                summary TEXT NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                PRIMARY KEY (run_id, checkpoint_id)
            );
            """
        )

    with pytest.raises(PersistenceError, match="obsolete SQLite run store schema"):
        SQLiteRunStore(db_path)


def test_sqlite_run_store_rejects_count_marker_checkpoint_schema(tmp_path):
    db_path = tmp_path / "runs.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL,
                graph_name TEXT NOT NULL,
                graph_version INTEGER NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                status TEXT NOT NULL,
                current_node TEXT NOT NULL,
                workspace TEXT NOT NULL,
                workspaces_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                deleted_at REAL
            );
            CREATE TABLE artifacts (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                artifact_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                uri TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                content_blob BLOB,
                PRIMARY KEY (run_id, artifact_id)
            );
            CREATE TABLE run_checkpoints (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                checkpoint_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                kind TEXT NOT NULL,
                created_at REAL NOT NULL,
                summary TEXT NOT NULL,
                graph_name TEXT NOT NULL,
                graph_version INTEGER NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                snapshot_created_at REAL NOT NULL,
                snapshot_updated_at REAL NOT NULL,
                state_json TEXT NOT NULL,
                memory_count INTEGER NOT NULL,
                artifact_count INTEGER NOT NULL,
                step_count INTEGER NOT NULL,
                step_event_count INTEGER NOT NULL,
                run_event_count INTEGER NOT NULL,
                PRIMARY KEY (run_id, checkpoint_id)
            );
            """
        )

    with pytest.raises(PersistenceError, match="checkpoint count markers"):
        SQLiteRunStore(db_path)


def test_sqlite_run_store_checkpoint_load_rejects_unsupported_run_schema(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint_old_schema")
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_old_schema",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="checkpoint",
    )
    store.save_run_checkpoint(checkpoint)
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.execute("UPDATE run_meta SET schema_version = 999")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version"):
        store.load_run_checkpoint(run.id, checkpoint.checkpoint_id)


def test_sqlite_run_store_rejects_old_per_run_schema_before_history_refs(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("old_per_run_schema")
    store.save(snapshot_run(run))
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.execute("UPDATE run_meta SET schema_version = 3")
        conn.execute("DROP TABLE current_history_refs")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version: 3"):
        store.load(run.id)
