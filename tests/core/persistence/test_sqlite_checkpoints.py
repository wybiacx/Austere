from __future__ import annotations

import sqlite3

import pytest

from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.persistence import (
    FileMutationOperation,
    GraphMetadata,
    RunCheckpoint,
    SQLiteRunStore,
    WorkspaceMutation,
    restore_run,
    snapshot_run,
)
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.sqlite_run_store import _encoded_user_message, _make_run


def test_sqlite_run_store_incremental_checkpoint_appends_new_runtime_rows(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint")

    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    run.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    run_event = Event(
        run_id="checkpoint",
        step_id="",
        node_id="",
        kind=EventKind.RUN_COMPLETED,
        payload={},
        ts=300.0,
    )
    run.events.append(run_event)
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    restored = restore_run(store.load("checkpoint"))

    assert [llm_text(item.content) for item in restored.history.items(kind=HistoryItemKind.MESSAGE)] == [
        "make report",
        "second",
    ]
    assert [event.kind for event in restored.events] == [
        EventKind.RUN_PAUSED,
        EventKind.RUN_COMPLETED,
    ]
    assert store.list_records()[0].summary == "<summary>report created</summary>"
    assert restored.state.steps[0].inputs.llm_messages == []


def test_sqlite_run_store_round_trips_checkpoints_and_workspace_mutations(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("rollback_sqlite")
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_1",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="make report",
        created_at=10.0,
    )
    store.save_run_checkpoint(checkpoint)
    mutation = WorkspaceMutation(
        mutation_id="mut_1",
        run_id=run.id,
        checkpoint_id="cp_1",
        step_id="step_1",
        invocation_id="inv_1",
        tool_name="write_file",
        operations=(
            FileMutationOperation(
                path="/workspace/report.txt",
                operation_type="create",
                existed_before=False,
                before_hash="",
                after_hash="abc",
                before_content=None,
                before_mode=None,
                after_mode=0o644,
            ),
            FileMutationOperation(
                path="/workspace/existing.txt",
                operation_type="update",
                existed_before=True,
                before_hash="before",
                after_hash="after",
                before_content=b"old",
                before_mode=0o644,
                after_mode=0o644,
            ),
        ),
        created_at=11.0,
    )
    store.record_workspace_mutation(mutation)

    assert store.load_run_checkpoint(run.id, "cp_1").summary == "make report"
    assert store.list_run_checkpoints(run.id)[0].checkpoint_id == "cp_1"
    restored_mutation = store.list_workspace_mutations(run.id, after_sequence=0)[0]

    assert restored_mutation.mutation_id == "mut_1"
    assert restored_mutation.operations == mutation.operations

    store.delete(run.id)

    assert store.list_run_checkpoints(run.id) == []
    assert store.list_workspace_mutations(run.id) == []


def test_sqlite_run_store_checkpoint_markers_reconstruct_boundary_snapshots(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("marker_checkpoint")
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    first = store.save_run_checkpoint_marker(
        run,
        checkpoint_id="cp_1",
        sequence=1,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="first",
        created_at=10.0,
    )

    run.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="cp_2",
        sequence=2,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="second",
        created_at=20.0,
    )

    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(run_checkpoints)").fetchall()}
        memory_refs = conn.execute(
            "SELECT COUNT(*) FROM checkpoint_history_refs WHERE checkpoint_id = ?",
            ("cp_1",),
        ).fetchone()[0]
        step_refs = conn.execute(
            "SELECT COUNT(*) FROM checkpoint_step_refs WHERE checkpoint_id = ?",
            ("cp_1",),
        ).fetchone()[0]
        run_event_refs = conn.execute(
            "SELECT COUNT(*) FROM checkpoint_event_refs WHERE checkpoint_id = ? AND scope = 'run'",
            ("cp_1",),
        ).fetchone()[0]
        history_entities = conn.execute("SELECT COUNT(*) FROM history_entities").fetchone()[0]
        step_entities = conn.execute("SELECT COUNT(*) FROM step_entities").fetchone()[0]

    first_snapshot = store.load_run_checkpoint(run.id, first.checkpoint_id).snapshot
    second_snapshot = store.load_run_checkpoint(run.id, "cp_2").snapshot

    assert "snapshot_json" not in columns
    assert "memory_count" not in columns
    assert (memory_refs, step_refs, run_event_refs) == (4, 1, 1)
    assert (history_entities, step_entities) == (5, 1)
    assert [item["content"] for item in first_snapshot.history if item["kind"] == "message"] == [
        _encoded_user_message("make report")
    ]
    assert first_snapshot.steps[0]["inputs"]["llm_messages"] == []
    assert first_snapshot.steps[0]["inputs"]["llm_tools"] is None
    assert "messages" not in first_snapshot.steps[0]["inputs"]
    assert "tools" not in first_snapshot.steps[0]["inputs"]
    assert [item["content"] for item in second_snapshot.history if item["kind"] == "message"] == [
        _encoded_user_message("make report"),
        _encoded_user_message("second"),
    ]
    assert store.next_run_checkpoint_sequence(run.id) == 3


def test_sqlite_run_store_checkpoint_snapshot_is_independent_of_current_projection(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    checkpoint_run = _make_run("independent_checkpoint")
    checkpoint_snapshot = snapshot_run(
        checkpoint_run,
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
    )
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_independent",
        run_id=checkpoint_snapshot.run_id,
        sequence=1,
        kind="turn_start",
        snapshot=checkpoint_snapshot,
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="checkpoint",
        created_at=10.0,
    )

    store.save(checkpoint_snapshot)
    store.save_run_checkpoint(checkpoint)
    current_memory = HistoryStore()
    current_memory.append_message(llm_from_dict({"role": "user", "content": "current only"}))
    current_run = Run(id=checkpoint_snapshot.run_id, history=current_memory)
    current_run.state.current_node = "human"
    store.save(snapshot_run(current_run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    loaded = store.load_run_checkpoint(checkpoint_snapshot.run_id, checkpoint.checkpoint_id).snapshot
    current = store.load(checkpoint_snapshot.run_id)

    assert [item["content"] for item in current.history] == [_encoded_user_message("current only")]
    assert [item["content"] for item in loaded.history if item["kind"] == "message"] == [
        _encoded_user_message("make report")
    ]
    assert loaded.steps[0]["id"] == "step_1"


def test_sqlite_run_store_rejects_checkpoint_for_unsaved_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint_only")
    snapshot = snapshot_run(run, graph_name="react")
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_unsaved",
        run_id=snapshot.run_id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
    )

    with pytest.raises(FileNotFoundError):
        store.save_run_checkpoint(checkpoint)

    assert store.list_records() == []


def test_sqlite_run_store_rejects_checkpoint_marker_for_unsaved_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("marker_only")

    with pytest.raises(FileNotFoundError):
        store.save_run_checkpoint_marker(
            run,
            checkpoint_id="cp_marker_only",
            sequence=1,
            kind="node_boundary",
            graph_name="react",
        )

    assert store.list_records() == []


def test_sqlite_run_store_checkpoint_preserves_snapshot_graph_metadata(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint_graph_metadata")
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(cwd="/snapshot"))
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_graph_metadata",
        run_id=snapshot.run_id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        graph_metadata=GraphMetadata(cwd="/checkpoint"),
    )

    store.save_run_checkpoint(checkpoint)
    loaded = store.load_run_checkpoint(snapshot.run_id, checkpoint.checkpoint_id)

    assert loaded.graph_metadata == GraphMetadata(cwd="/checkpoint")
    assert loaded.snapshot.graph.metadata == GraphMetadata(cwd="/snapshot")
