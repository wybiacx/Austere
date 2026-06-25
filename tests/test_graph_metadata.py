from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.orchestration import CompiledGraph, Graph, GraphMetadata
from austere.core.persistence import RunCheckpoint, RunCheckpointRecord, SnapshotGraph, snapshot_run
from austere.core.runtime.run import Run


def test_graph_metadata_round_trips_through_json_dict():
    metadata = GraphMetadata(cwd="/repo", workspaces=("/repo", "/other"), plan_mode=True, tool_mode="host")

    encoded = metadata.to_dict()
    decoded = GraphMetadata.from_dict(encoded)

    assert encoded == {
        "cwd": "/repo",
        "workspaces": ["/repo", "/other"],
        "plan_mode": True,
        "tool_mode": "host",
    }
    assert decoded == metadata
    assert decoded.workspaces == ("/repo", "/other")


def test_graph_metadata_rejects_unknown_json_fields():
    with pytest.raises(TypeError, match="unknown GraphMetadata field"):
        GraphMetadata.from_dict({"cwd": "/repo", "extra": True})


def test_graph_metadata_requires_tuple_workspaces_in_memory():
    with pytest.raises(TypeError, match="workspaces"):
        GraphMetadata(workspaces=["/repo"])  # type: ignore[arg-type]


def test_graph_models_reject_dict_metadata_in_memory():
    with pytest.raises(TypeError, match="Graph.metadata"):
        Graph(nodes={}, entry="start", metadata={"cwd": "/repo"})  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="CompiledGraph.metadata"):
        CompiledGraph(graph=Graph(nodes={}, entry="start"), metadata={"cwd": "/repo"})  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="SnapshotGraph.metadata"):
        SnapshotGraph(metadata={"cwd": "/repo"})  # type: ignore[arg-type]


def test_checkpoint_models_reject_dict_metadata_in_memory():
    snapshot = snapshot_run(Run(id="metadata_reject", history=HistoryStore()))

    with pytest.raises(TypeError, match="RunCheckpoint.graph_metadata"):
        RunCheckpoint(
            checkpoint_id="cp_metadata_reject",
            run_id=snapshot.run_id,
            sequence=1,
            kind="turn_start",
            snapshot=snapshot,
            graph_metadata={"cwd": "/repo"},  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError, match="RunCheckpointRecord.graph_metadata"):
        RunCheckpointRecord(
            checkpoint_id="cp_record_metadata_reject",
            run_id=snapshot.run_id,
            sequence=1,
            kind="turn_start",
            graph_metadata={"cwd": "/repo"},  # type: ignore[arg-type]
        )
