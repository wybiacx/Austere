from __future__ import annotations

import sqlite3

from austere.app.attachments import ingest_user_attachments
from austere.core.artifacts import Artifact
from austere.core.context.history_store import HistoryStore
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import ImageBlock
from austere.core.persistence import (
    GraphMetadata,
    RunCheckpoint,
    SQLiteRunStore,
    restore_run,
    snapshot_run,
)
from austere.core.runtime.run import Run


def test_sqlite_run_store_checkpoint_artifact_entities_are_content_addressed(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="artifact_versions", history=HistoryStore())
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    first_snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    first_snapshot.artifacts.append(
        {
            "id": "a1",
            "name": "report.txt",
            "kind": "file",
            "mime_type": "text/plain",
            "uri": "/tmp/report.txt",
            "content": "v1",
            "metadata": {},
        }
    )
    second_snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    second_snapshot.artifacts.append(
        {
            "id": "a1",
            "name": "report.txt",
            "kind": "file",
            "mime_type": "text/plain",
            "uri": "/tmp/report.txt",
            "content": "v2",
            "metadata": {},
        }
    )

    store.save_run_checkpoint(
        RunCheckpoint(
            checkpoint_id="cp_v1",
            run_id=run.id,
            sequence=1,
            kind="turn_start",
            snapshot=first_snapshot,
            graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        )
    )
    store.save_run_checkpoint(
        RunCheckpoint(
            checkpoint_id="cp_v2",
            run_id=run.id,
            sequence=2,
            kind="turn_start",
            snapshot=second_snapshot,
            graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        )
    )

    first = store.load_run_checkpoint(run.id, "cp_v1").snapshot
    second = store.load_run_checkpoint(run.id, "cp_v2").snapshot

    assert first.artifacts[0]["id"] == "a1"
    assert second.artifacts[0]["id"] == "a1"
    assert first.artifacts[0]["content"] == "v1"
    assert second.artifacts[0]["content"] == "v2"


def test_sqlite_incremental_artifact_upsert_updates_current_projection(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="artifact_current", history=HistoryStore())
    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v1",
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v2",
            metadata={"version": 2},
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    loaded = store.load(run.id)

    assert loaded.artifacts[0]["content"] == "v2"
    assert loaded.artifacts[0]["metadata"] == {"version": 2}


def test_sqlite_user_attachment_artifact_content_survives_missing_source_file(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="user_attachment", history=HistoryStore())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    run.history.append_message(ingest_user_attachments("describe", [image_path], run.artifacts))
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    image_path.unlink()

    restored = restore_run(store.load(run.id))
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert image_block.mime_type == "image/png"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_sqlite_save_snapshot_preserves_user_attachment_content(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="snapshot_user_attachment", history=HistoryStore())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    run.history.append_message(ingest_user_attachments("describe", [image_path], run.artifacts))
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))
    image_path.unlink()

    restored = restore_run(store.load(run.id))
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_sqlite_compact_removes_objects_for_orphan_artifact_entities(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="artifact_gc", history=HistoryStore())
    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v1",
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        first_hash = conn.execute("SELECT content_hash FROM artifact_entities").fetchone()[0]

    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v2",
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        hashes = {row[0] for row in conn.execute("SELECT content_hash FROM artifact_entities")}
        current_hash = conn.execute(
            """
            SELECT e.content_hash
            FROM current_artifact_refs AS r
            JOIN artifact_entities AS e ON e.entity_hash = r.entity_hash
            """
        ).fetchone()[0]

    assert len(hashes) == 2
    assert first_hash != current_hash
    assert (tmp_path / "runs" / "runs" / run.id / "objects" / "sha256" / first_hash[:2] / first_hash).exists()

    store.compact()

    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        remaining_hashes = {row[0] for row in conn.execute("SELECT content_hash FROM artifact_entities")}
    assert remaining_hashes == {current_hash}
    assert not (tmp_path / "runs" / "runs" / run.id / "objects" / "sha256" / first_hash[:2] / first_hash).exists()
    assert (tmp_path / "runs" / "runs" / run.id / "objects" / "sha256" / current_hash[:2] / current_hash).exists()


def test_sqlite_tool_image_artifact_round_trips_and_reprojects_image_block(tmp_path):
    # read_file image path: the engine stores the bytes-bearing artifact in
    # run.artifacts and the observation keeps an ArtifactRef; a restored run
    # must re-project the ImageBlock and re-materialize the bytes even when
    # the source file is gone.
    from austere.core.llm.messages import tool_observation_to_llm_message
    from austere.core.tools.contracts.observation import ToolObservation
    from austere.core.tools.contracts.result import ToolResult

    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="tool_image", history=HistoryStore())
    artifact = run.artifacts.put(
        Artifact(
            name="shot.png",
            kind="image",
            mime_type="image/png",
            content=b"png bytes",
            metadata={"source": "read_file", "size_bytes": 9, "local_path": str(tmp_path / "gone.png")},
        )
    )
    run.history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="read_file",
            arguments={"file_path": "shot.png"},
            result=ToolResult(status="ok", text="Read image file: shot.png", artifacts=[artifact.to_ref()]),
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    restored = restore_run(store.load(run.id))
    observation = next(item.content for item in restored.history.items() if item.kind.value == "tool_result")
    message = tool_observation_to_llm_message(observation)
    assert any(isinstance(block, ImageBlock) for block in message.tool_result.content)

    [resolved] = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved.tool_result.content if isinstance(block, ImageBlock))
    assert image_block.source == "base64"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"
