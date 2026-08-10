from __future__ import annotations

import pytest

from austere.app.attachments import ingest_user_attachments
from austere.core.context.history_store import HistoryStore
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import (
    ImageBlock,
)
from austere.core.persistence import (
    FileMutationOperation,
    RunCheckpoint,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    WorkspaceMutation,
    restore_run,
    snapshot_run,
)
from austere.core.runtime.run import Run
from austere.core.tools.flow.journal import ToolInvocationRecord
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.persistence_snapshot import _make_run


def test_m5_file_run_store_saves_loads_lists_and_deletes(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run(), graph_name="react")

    store.save(snapshot)

    loaded = store.load("run_m5")
    assert loaded.run_id == "run_m5"
    assert loaded.graph.name == "react"
    assert [item.run_id for item in store.list()] == ["run_m5"]

    store.delete("run_m5")
    assert store.list() == []


def test_m5_file_run_store_preserves_user_attachment_content_from_snapshot(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="file_user_attachment", history=HistoryStore())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    run.history.append_message(ingest_user_attachments("describe", [image_path], run.artifacts))
    store.save(snapshot_run(run, graph_name="react"))
    image_path.unlink()

    restored = restore_run(store.load(run.id))
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_file_run_store_round_trips_checkpoints_and_workspace_mutations(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run()
    snapshot = snapshot_run(run, graph_name="react")
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_file",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        summary="make report",
    )
    store.save_run_checkpoint(checkpoint)
    store.record_workspace_mutation(
        WorkspaceMutation(
            mutation_id="mut_file",
            run_id=run.id,
            checkpoint_id=checkpoint.checkpoint_id,
            step_id="step_1",
            invocation_id="inv_1",
            tool_name="update_file",
            operations=(
                FileMutationOperation(
                    path=str(tmp_path / "report.txt"),
                    operation_type="update",
                    existed_before=True,
                    before_hash="before",
                    after_hash="after",
                    before_content=b"old",
                    before_mode=0o644,
                    after_mode=0o644,
                ),
            ),
        )
    )

    assert store.load_run_checkpoint(run.id, "cp_file").checkpoint_id == "cp_file"
    mutation = store.list_workspace_mutations(run.id, after_sequence=0)[0]

    assert mutation.tool_name == "update_file"
    assert mutation.operations[0].before_content == b"old"


def test_m5_file_run_store_delete_removes_tool_invocation_sidecar(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(Run(id="run_with_journal", history=HistoryStore()), graph_name="react")
    store.save(snapshot)
    store = SQLiteRunStore(tmp_path / "runs")
    journal = SQLiteToolInvocationJournal(store)
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id="run_with_journal:step_1:call_1:1",
            run_id="run_with_journal",
            step_id="step_1",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "echo ok"},
        )
    )

    store.delete("run_with_journal")

    assert not (tmp_path / "runs" / "run_with_journal").exists()


def test_m5_file_run_store_record_summary_falls_back_to_first_user_message(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "please inspect the parser\nand summarize risks"}))
    snapshot = snapshot_run(Run(id="run_summary_fallback", history=history), graph_name="react")
    store.save(snapshot)

    records = store.list_records()

    assert records[0].summary == "please inspect the parser and summarize risks"


def test_m5_file_run_store_rejects_path_like_run_ids(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")

    for run_id in ("../outside", "/tmp/outside", "nested/run", ".", ""):
        with pytest.raises(ValueError, match="invalid run id"):
            store.load(run_id)
