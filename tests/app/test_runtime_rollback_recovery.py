from __future__ import annotations

import hashlib

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.persistence import FileMutationOperation, SQLiteRunStore, WorkspaceMutation
from austere.core.persistence.rollback_operation import RollbackPendingError
from austere.core.persistence.run_data_store import RunDataStore
from austere.core.runtime import rollback as file_rollback
from tests.helpers.llm_messages import llm_from_dict, llm_text


def runtime_at(root, *, autosave=True):
    return AgentRuntimeV2(
        llm_config={},
        instruction_cwd=root,
        mcp_workspace=[str(root)],
        instructions=InstructionBundle(),
        memory_enabled=False,
        run_store=SQLiteRunStore(root / "runs"),
        autosave=autosave,
    )


def created_file(rt, checkpoint, path, index):
    path.write_bytes(b"new")
    rt.run_store.record_workspace_mutation(
        WorkspaceMutation(
            mutation_id=f"mutation_{index}",
            run_id=rt.run.id,
            checkpoint_id=checkpoint.checkpoint_id,
            step_id=f"step_{index}",
            invocation_id=f"invocation_{index}",
            tool_name="write_file",
            operations=(
                FileMutationOperation(
                    path=str(path),
                    operation_type="create",
                    existed_before=False,
                    before_hash="",
                    after_hash=hashlib.sha256(b"new").hexdigest(),
                ),
            ),
        )
    )


def messages(rt):
    return [llm_text(item.content) for item in rt.history.items()]


def test_commit_failure_keeps_old_projection_and_can_retry(tmp_path, monkeypatch):
    rt = runtime_at(tmp_path)
    rt.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    target = rt.create_run_checkpoint(kind="turn_start")
    rt.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    future = rt.create_run_checkpoint(kind="turn_start")
    original = RunDataStore._write_checkpoint
    with monkeypatch.context() as patch:
        patch.setattr(RunDataStore, "_write_checkpoint", lambda *a: (_ for _ in ()).throw(OSError("commit failed")))
        result = rt.rollback(target.checkpoint_id, restore_workspace=False)
    assert not result.applied
    assert messages(rt) == ["before", "after"]
    assert len(rt.run_store.load(rt.run.id).history) == 2
    assert future.checkpoint_id in {c.checkpoint_id for c in rt.list_checkpoints()}
    loaded = runtime_at(tmp_path)
    loaded.load_run(rt.run.id)
    assert loaded.rollback_recovery().pending
    assert not loaded.can_resume()
    with pytest.raises(RollbackPendingError, match="rollback"):
        loaded.begin_turn("must not run")
    assert RunDataStore._write_checkpoint is original
    assert loaded.retry_rollback().applied
    assert loaded.run_store.load(loaded.run.id).runtime_instructions is None
    assert messages(loaded) == ["before"]
    assert [c.kind for c in loaded.list_checkpoints()] == ["turn_start", "rollback_result"]
    assert loaded.retry_rollback().applied
    assert len(loaded.list_checkpoints()) == 2


def test_partial_restore_reload_and_abandon(tmp_path, monkeypatch):
    rt = runtime_at(tmp_path)
    rt.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    target = rt.create_run_checkpoint(kind="turn_start")
    first, second = tmp_path / "first", tmp_path / "second"
    created_file(rt, target, first, 1)
    created_file(rt, target, second, 2)
    rt.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    original = file_rollback._restore_operation

    def fail_first(operation):
        if operation.path == str(first):
            raise OSError("restore failed")
        original(operation)

    with monkeypatch.context() as patch:
        patch.setattr(file_rollback, "_restore_operation", fail_first)
        result = rt.rollback(target.checkpoint_id)
    assert not result.applied
    assert result.restored_paths == (str(second),)
    assert first.exists() and not second.exists()
    loaded = runtime_at(tmp_path)
    loaded.load_run(rt.run.id)
    assert first.exists() and not second.exists()
    assert loaded.rollback_recovery().pending_paths == (str(first),)
    loaded.abandon_rollback()
    assert loaded.run_store.load(loaded.run.id).runtime_instructions is None
    assert not loaded.rollback_recovery().pending
    assert messages(loaded)[:2] == ["before", "after"]
    assert "abandon" in messages(loaded)[-1].lower()
    loaded.begin_turn("continue")
    assert first.exists() and not second.exists()


@pytest.mark.parametrize("autosave", [False, True])
def test_rollback_result_always_saved(tmp_path, autosave):
    rt = runtime_at(tmp_path, autosave=autosave)
    target = rt.save_run()
    checkpoint = rt.list_checkpoints()[-1]
    rt.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    assert rt.rollback(checkpoint.checkpoint_id, restore_workspace=False).applied
    assert rt.list_checkpoints()[-1].kind == "rollback_result"
    assert len(rt.run_store.load(target.run_id).history) == 0
