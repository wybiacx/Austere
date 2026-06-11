from __future__ import annotations

import pytest

from austere.app.factory import InMemoryRunStore
from austere.app.runtime import AgentRuntimeV2
from austere.core.context.memory_store import MemoryStore
from austere.core.persistence import (
    FileMutationOperation,
    FileRunStore,
    RunCheckpoint,
    SQLiteRunStore,
    WorkspaceMutation,
    snapshot_run,
)
from austere.core.runtime.run import Run
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.policy import PolicyDecision


async def _started_runtime(tmp_path) -> AgentRuntimeV2:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "local",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1:11434/v1",
        },
        instruction_cwd=workspace,
        mcp_workspace=[str(workspace)],
        autosave=True,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    await runtime.start(lambda _invocation: True)
    return runtime


def test_in_memory_run_store_includes_same_sequence_workspace_mutations():
    store = InMemoryRunStore()
    run = Run(id="memory_run", memory=MemoryStore())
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


@pytest.mark.parametrize("store_factory", [InMemoryRunStore, FileRunStore, SQLiteRunStore])
def test_run_store_prunes_future_checkpoints_and_reverted_mutations(tmp_path, store_factory):
    store = store_factory(tmp_path / "runs") if store_factory is not InMemoryRunStore else store_factory()
    run = Run(id="prune_run", memory=MemoryStore())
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


@pytest.mark.asyncio
async def test_runtime_rollback_removes_file_created_by_write_file(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"path": "created.txt", "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )

    assert outcome.result.status == "ok"
    created = tmp_path / "workspace" / "created.txt"
    assert created.read_text(encoding="utf-8") == "new"

    result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    assert not created.exists()


@pytest.mark.asyncio
async def test_runtime_rollback_prunes_future_checkpoints_and_mutations(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"path": "created.txt", "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )
    future = runtime.create_run_checkpoint(kind="turn_start")
    assert future is not None

    result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    checkpoints = runtime.list_checkpoints()
    assert [item.kind for item in checkpoints] == ["turn_start", "rollback_result"]
    assert future.checkpoint_id not in {item.checkpoint_id for item in checkpoints}
    assert runtime.latest_turn_checkpoint().checkpoint_id == checkpoint.checkpoint_id
    assert runtime.run_store.list_workspace_mutations(runtime.run.id, after_sequence=checkpoint.sequence) == []


@pytest.mark.asyncio
async def test_runtime_rollback_restores_file_updated_by_update_file(tmp_path):
    runtime = await _started_runtime(tmp_path)
    target = tmp_path / "workspace" / "existing.txt"
    target.write_text("old value\n", encoding="utf-8")
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="update_file",
            arguments={
                "path": "existing.txt",
                "edits": [{"old_text": "old value", "new_text": "new value"}],
            },
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )

    assert outcome.result.status == "ok"
    assert target.read_text(encoding="utf-8") == "new value\n"

    result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    assert target.read_text(encoding="utf-8") == "old value\n"


@pytest.mark.asyncio
async def test_runtime_rollback_allows_multiple_mutations_to_same_file(tmp_path):
    runtime = await _started_runtime(tmp_path)
    target = tmp_path / "workspace" / "existing.txt"
    target.write_text("one\n", encoding="utf-8")
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    await runtime.executor.execute(
        ToolInvocation(
            tool_name="update_file",
            arguments={
                "path": "existing.txt",
                "edits": [{"old_text": "one", "new_text": "two"}],
            },
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )
    await runtime.executor.execute(
        ToolInvocation(
            tool_name="update_file",
            arguments={
                "path": "existing.txt",
                "edits": [{"old_text": "two", "new_text": "three"}],
            },
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_2",
            tool_call_id="call_2",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_2:call_2:1",
    )

    assert target.read_text(encoding="utf-8") == "three\n"
    preview = runtime.preview_rollback(checkpoint.checkpoint_id)
    result = runtime.rollback(checkpoint.checkpoint_id)

    assert preview.conflicts == ()
    assert result.applied is True
    assert target.read_text(encoding="utf-8") == "one\n"


@pytest.mark.asyncio
async def test_runtime_rollback_blocks_when_file_changed_after_mutation(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"path": "created.txt", "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )
    target = tmp_path / "workspace" / "created.txt"
    target.write_text("user changed it", encoding="utf-8")

    preview = runtime.preview_rollback(checkpoint.checkpoint_id)
    result = runtime.rollback(checkpoint.checkpoint_id)

    assert preview.conflicts[0].path == str(target)
    assert result.applied is False
    assert target.read_text(encoding="utf-8") == "user changed it"
