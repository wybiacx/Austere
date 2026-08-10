from __future__ import annotations

import sqlite3

from austere.core.instructions import InstructionBundle
from austere.core.persistence import (
    GraphMetadata,
    SQLiteRunStore,
)
from austere.core.prompts.model import PromptLayer
from tests.helpers.sqlite_run_store import _make_run


def test_sqlite_incremental_checkpoint_round_trips_runtime_instructions(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_runtime_instructions")
    instructions = InstructionBundle(
        layers=(
            PromptLayer(
                name="instructions.environment",
                role="system",
                content="current date: 2099-01-01",
                priority=10,
                source="runtime",
                tags=frozenset({"instructions", "environment"}),
            ),
        )
    )

    store.save_checkpoint(
        run,
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )

    restored = store.load(run.id)

    assert restored.runtime_instructions == instructions
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.row_factory = sqlite3.Row
        meta = conn.execute(
            "SELECT runtime_instructions_hash FROM run_meta WHERE run_id = ?",
            (run.id,),
        ).fetchone()
        entities = conn.execute(
            "SELECT instruction_hash, instruction_json FROM runtime_instruction_entities"
        ).fetchall()
    assert meta["runtime_instructions_hash"] == entities[0]["instruction_hash"]
    assert len(entities) == 1


def test_sqlite_runtime_instruction_checkpoints_reuse_instruction_entities(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_runtime_instruction_checkpoints")
    instructions = InstructionBundle(
        layers=(
            PromptLayer(
                name="instructions.environment",
                role="system",
                content="current date: 2099-01-01",
                priority=10,
                source="runtime",
                tags=frozenset({"instructions", "environment"}),
            ),
        )
    )

    store.save_checkpoint(
        run,
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="000001-test",
        sequence=1,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="000002-test",
        sequence=2,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )

    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.row_factory = sqlite3.Row
        entity_count = conn.execute("SELECT COUNT(*) AS count FROM runtime_instruction_entities").fetchone()["count"]
        checkpoint_rows = conn.execute(
            """
            SELECT snapshot_runtime_instructions_hash
            FROM run_checkpoints
            ORDER BY sequence
            """
        ).fetchall()

    assert entity_count == 1
    assert len(checkpoint_rows) == 2
    assert len({row["snapshot_runtime_instructions_hash"] for row in checkpoint_rows}) == 1
