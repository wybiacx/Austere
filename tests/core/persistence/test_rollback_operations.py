from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest

from austere.app.factory import InMemoryRunStore
from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.persistence import (
    FileMutationOperation,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    WorkspaceMutation,
)
from austere.core.persistence.rollback_operation import RollbackOperation, RollbackPendingError
from austere.core.runtime import rollback as file_rollback
from austere.core.tools.flow.journal import NullToolInvocationJournal, ToolInvocationRecord, ToolInvocationStatus
from tests.helpers.llm_messages import llm_from_dict, llm_text


def _runtime(root, store):
    journal = SQLiteToolInvocationJournal(store) if isinstance(store, SQLiteRunStore) else NullToolInvocationJournal()
    return AgentRuntimeV2(
        llm_config={},
        instruction_cwd=root,
        mcp_workspace=[str(root)],
        instructions=InstructionBundle(),
        memory_enabled=False,
        skills_enabled=False,
        autosave=False,
        run_store=store,
        tool_journal=journal,
    )


def _overwrite(runtime, checkpoint, path, index):
    path.write_bytes(b"after")
    mutation = WorkspaceMutation(
        mutation_id=f"mutation-{index}",
        run_id=runtime.run.id,
        checkpoint_id=checkpoint.checkpoint_id,
        step_id=f"step-{index}",
        invocation_id=f"invocation-{index}",
        tool_name="write_file",
        operations=(
            FileMutationOperation(
                path=str(path),
                operation_type="overwrite",
                existed_before=True,
                before_hash=hashlib.sha256(b"before").hexdigest(),
                after_hash=hashlib.sha256(b"after").hexdigest(),
                before_content=b"before",
            ),
        ),
        created_at=float(index),
    )
    runtime.run_store.record_workspace_mutation(mutation)
    return mutation


def _messages(runtime):
    return [llm_text(item.content) for item in runtime.history.items()]


@pytest.mark.parametrize("resolution", ["retry", "abandon"])
def test_memory_partial_rollback_survives_runtime_reload_without_autosave(tmp_path, monkeypatch, resolution):
    store = InMemoryRunStore()
    runtime = _runtime(tmp_path, store)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    target = runtime.create_run_checkpoint(kind="manual_save")
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    for index, path in enumerate((first, second), 1):
        path.write_bytes(b"before")
        _overwrite(runtime, target, path, index)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    original_run = runtime.run
    restore = file_rollback._restore_operation

    def fail_first(operation):
        if operation.path == str(first):
            raise OSError("file restore failed")
        restore(operation)

    with monkeypatch.context() as patch:
        patch.setattr(file_rollback, "_restore_operation", fail_first)
        result = runtime.rollback(target.checkpoint_id)
    assert not result.applied
    assert result.errors == ("file restore failed",)
    assert result.restored_paths == (str(second),)
    assert runtime.run is original_run
    assert first.read_bytes() == b"after" and second.read_bytes() == b"before"

    loaded = _runtime(tmp_path, store)
    loaded.load_run(original_run.id)
    recovery = loaded.rollback_recovery()
    assert recovery.pending and recovery.phase == "restoring"
    assert recovery.restored_paths == (str(second),)
    assert recovery.pending_paths == (str(first),)
    assert _messages(loaded) == ["before", "after"]
    assert not loaded.can_resume()
    with pytest.raises(RollbackPendingError):
        loaded.begin_turn("must not execute")
    with pytest.raises(RollbackPendingError):
        loaded.save_run()

    if resolution == "retry":
        assert loaded.retry_rollback().applied
        assert loaded.rollback_recovery().phase == "committed"
        assert _messages(loaded) == ["before"]
        assert first.read_bytes() == second.read_bytes() == b"before"
        checkpoints = store.list_run_checkpoints(original_run.id)
        assert [checkpoint.kind for checkpoint in checkpoints] == ["manual_save", "rollback_result"]
        assert store.list_workspace_mutations(original_run.id) == []
        assert loaded.retry_rollback().applied
        assert store.list_run_checkpoints(original_run.id) == checkpoints
    else:
        assert loaded.abandon_rollback().phase == "abandoned"
        assert _messages(loaded)[:2] == ["before", "after"]
        assert "explicitly abandoned" in _messages(loaded)[-1]
        assert str(first) in _messages(loaded)[-1] and str(second) in _messages(loaded)[-1]
        assert first.read_bytes() == b"after" and second.read_bytes() == b"before"
        assert len(store.list_workspace_mutations(original_run.id)) == 2
        assert [checkpoint.kind for checkpoint in store.list_run_checkpoints(original_run.id)] == ["manual_save"]
    assert not loaded.rollback_recovery().pending
    reloaded = _runtime(tmp_path, store)
    reloaded.load_run(original_run.id)
    assert _messages(reloaded) == _messages(loaded)
    assert reloaded.rollback_recovery().phase == loaded.rollback_recovery().phase


def test_pending_sqlite_rollback_rejects_writes_from_a_second_store(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    runtime = _runtime(tmp_path, store)
    target = runtime.create_run_checkpoint(kind="manual_save")
    second = SQLiteRunStore(tmp_path / "runs")
    stale_snapshot = second.load(runtime.run.id)
    checkpoint = store.load_run_checkpoint(runtime.run.id, target.checkpoint_id)
    existing = ToolInvocationRecord(
        invocation_id=f"{runtime.run.id}:existing",
        run_id=runtime.run.id,
        step_id="step",
        node_id="tools",
        tool_call_id="call",
        batch_index=0,
        tool_name="read_file",
        arguments={},
    )
    runtime.tool_journal.record_planned(existing)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "unsaved original"}))
    pending = store.prepare_rollback(
        RollbackOperation(
            operation_id="pending",
            checkpoint=checkpoint,
            original=runtime.snapshot(),
            restore_workspace=False,
            revision=store.rollback_revision(runtime.run.id),
        )
    )
    original = second.load(runtime.run.id)
    original_checkpoints = second.list_run_checkpoints(runtime.run.id)
    journal = SQLiteToolInvocationJournal(second)
    mutation = WorkspaceMutation(
        mutation_id="blocked",
        run_id=runtime.run.id,
        checkpoint_id=target.checkpoint_id,
        step_id="step",
        invocation_id="blocked",
        tool_name="write_file",
        operations=(),
    )
    writes = (
        lambda: second.save(stale_snapshot),
        lambda: second.save_checkpoint(runtime.run),
        lambda: second.save_run_checkpoint(replace(checkpoint, checkpoint_id="blocked", sequence=2)),
        lambda: second.record_workspace_mutation(mutation),
        lambda: journal.record_planned(replace(existing, invocation_id=f"{runtime.run.id}:blocked")),
        lambda: journal.record_started(existing.invocation_id),
    )
    for write in writes:
        with pytest.raises(RollbackPendingError):
            write()
    assert second.load(runtime.run.id) == original
    assert second.list_run_checkpoints(runtime.run.id) == original_checkpoints
    assert second.list_workspace_mutations(runtime.run.id) == []
    assert [record.invocation_id for record in journal.records_for_run(runtime.run.id)] == [existing.invocation_id]
    assert journal.get(existing.invocation_id).status is ToolInvocationStatus.PLANNED
    assert second.rollback_operation(runtime.run.id) == pending


def test_sqlite_rollback_lock_excludes_other_store_and_releases(tmp_path):
    first, second = SQLiteRunStore(tmp_path / "runs"), SQLiteRunStore(tmp_path / "runs")
    with first.rollback_lock("run-lock"):
        with pytest.raises(RollbackPendingError, match="another rollback recovery is active"):
            with second.rollback_lock("run-lock"):
                pytest.fail("another store acquired the active recovery lock")
        with second.rollback_lock("other-run"):
            pass
    with second.rollback_lock("run-lock"):
        pass


@pytest.mark.parametrize("corruption", ["invalid_json", "invalid_recovery_bytes"])
def test_corrupt_mutation_refuses_rollback_before_any_file_restore(tmp_path, monkeypatch, corruption):
    store = SQLiteRunStore(tmp_path / "runs")
    runtime = _runtime(tmp_path, store)
    target = runtime.create_run_checkpoint(kind="manual_save")
    paths = (tmp_path / "first.txt", tmp_path / "second.txt")
    for index, path in enumerate(paths, 1):
        path.write_bytes(b"before")
        _overwrite(runtime, target, path, index)
    original_snapshot = store.load(runtime.run.id)
    with sqlite3.connect(store.run_db_path(runtime.run.id)) as conn:
        payload = conn.execute(
            "SELECT operations_json FROM workspace_mutations WHERE mutation_id='mutation-1'"
        ).fetchone()[0]
        if corruption == "invalid_json":
            payload = "not-json"
        else:
            decoded = json.loads(payload)
            decoded["operations"][0]["before_hash"] = "incorrect"
            payload = json.dumps(decoded)
        conn.execute("UPDATE workspace_mutations SET operations_json=? WHERE mutation_id='mutation-1'", (payload,))
    restored = []
    restore = file_rollback._restore_operation

    def record_restore(operation):
        restored.append(operation.path)
        restore(operation)

    monkeypatch.setattr(file_rollback, "_restore_operation", record_restore)
    with pytest.raises(ValueError):
        runtime.rollback(target.checkpoint_id)
    assert restored == []
    assert all(path.read_bytes() == b"after" for path in paths)
    assert store.load(runtime.run.id) == original_snapshot
    assert runtime.rollback_recovery() is None
    assert [checkpoint.kind for checkpoint in store.list_run_checkpoints(runtime.run.id)] == ["manual_save"]
