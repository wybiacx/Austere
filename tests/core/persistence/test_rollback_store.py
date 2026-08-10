from __future__ import annotations

import pytest

from austere.app.factory import InMemoryRunStore
from austere.core.context.history_store import HistoryStore
from austere.core.persistence import (
    FileMutationOperation,
    GraphMetadata,
    IncrementalRunStore,
    RunCheckpoint,
    SQLiteRunStore,
    WorkspaceMutation,
    snapshot_run,
)
from austere.core.runtime.run import Run
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.rollback import _encoded_user_message


def _checkpoint(run: Run, sequence: int, kind: str = "turn_start") -> RunCheckpoint:
    return RunCheckpoint(
        checkpoint_id=f"cp_{sequence}",
        run_id=run.id,
        sequence=sequence,
        kind=kind,
        snapshot=snapshot_run(run),
    )


def _mutation(run: Run, checkpoint: RunCheckpoint, mutation_id: str) -> WorkspaceMutation:
    return WorkspaceMutation(
        mutation_id=mutation_id,
        run_id=run.id,
        checkpoint_id=checkpoint.checkpoint_id,
        step_id=f"step_{mutation_id}",
        invocation_id=f"inv_{mutation_id}",
        tool_name="write_file",
        operations=(
            FileMutationOperation(
                path=f"/tmp/{mutation_id}.txt",
                operation_type="create",
                existed_before=False,
                before_hash="",
                after_hash=mutation_id,
            ),
        ),
    )


def test_in_memory_run_store_includes_same_sequence_workspace_mutations():
    store = InMemoryRunStore()
    run = Run(id="memory_run", history=HistoryStore())
    snapshot = snapshot_run(run)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_memory",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
    )
    mutation = WorkspaceMutation(
        mutation_id="mut_memory",
        run_id=run.id,
        checkpoint_id=checkpoint.checkpoint_id,
        step_id="step_1",
        invocation_id="inv_1",
        tool_name="write_file",
        operations=(
            FileMutationOperation(
                path="/tmp/example.txt",
                operation_type="create",
                existed_before=False,
                before_hash="",
                after_hash="after",
            ),
        ),
    )
    store.save(snapshot)
    store.save_run_checkpoint(checkpoint)
    store.record_workspace_mutation(mutation)

    assert store.list_workspace_mutations(run.id, after_sequence=checkpoint.sequence) == [mutation]


def test_in_memory_run_store_satisfies_incremental_protocol():
    store = InMemoryRunStore()
    run = Run(id="memory_incremental", history=HistoryStore())
    run.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))

    store.save_checkpoint(
        run,
        graph_name="plannable_react",
        graph_version=2,
        graph_metadata=GraphMetadata(workspaces=("/tmp/workspace",)),
    )

    assert isinstance(store, IncrementalRunStore)
    snapshot = store.load(run.id)
    assert snapshot.graph.name == "plannable_react"
    assert snapshot.graph.version == 2
    assert snapshot.graph.metadata == GraphMetadata(workspaces=("/tmp/workspace",))
    assert snapshot.history[0]["content"] == _encoded_user_message("hello")

    record = store.save_run_checkpoint_marker(
        run,
        checkpoint_id="cp_memory_incremental",
        sequence=1,
        kind="turn_start",
        graph_name="plannable_react",
        graph_version=2,
        graph_metadata=GraphMetadata(workspaces=("/tmp/workspace",)),
        summary="hello",
        created_at=123.0,
    )

    assert record.checkpoint_id == "cp_memory_incremental"
    checkpoint = store.load_run_checkpoint(run.id, record.checkpoint_id)
    assert checkpoint.snapshot.graph.name == "plannable_react"
    assert checkpoint.snapshot.graph.version == 2
    assert checkpoint.graph_metadata == GraphMetadata(workspaces=("/tmp/workspace",))
    assert checkpoint.summary == "hello"
    assert checkpoint.created_at == 123.0


@pytest.mark.parametrize("store_factory", [InMemoryRunStore, SQLiteRunStore])
def test_run_store_prunes_future_checkpoints_and_reverted_mutations(tmp_path, store_factory):
    store = store_factory(tmp_path / "runs") if store_factory is not InMemoryRunStore else store_factory()
    run = Run(id="prune_run", history=HistoryStore())
    snapshot = snapshot_run(run)
    cp1 = _checkpoint(run, 1, "turn_start")
    cp2 = _checkpoint(run, 2, "node_boundary")
    mut1 = _mutation(run, cp1, "mut1")
    mut2 = _mutation(run, cp2, "mut2")
    store.save(snapshot)
    store.save_run_checkpoint(cp1)
    store.save_run_checkpoint(cp2)
    store.record_workspace_mutation(mut1)
    store.record_workspace_mutation(mut2)

    store.prune_rollback_history(run.id, from_sequence=cp1.sequence)

    assert [checkpoint.checkpoint_id for checkpoint in store.list_run_checkpoints(run.id)] == [cp1.checkpoint_id]
    assert store.list_workspace_mutations(run.id, after_sequence=cp1.sequence) == []
