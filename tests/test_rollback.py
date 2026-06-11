from __future__ import annotations

import time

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
from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.journal import ToolInvocationRecord
from austere.core.tools.policy import PolicyDecision, PolicyResult
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.result import ToolResult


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


class _FailingMutationRecorder:
    def record_workspace_mutation(self, mutation) -> None:
        raise RuntimeError("mutation store unavailable")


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
async def test_runtime_rollback_removes_created_parent_directories(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"path": "nested/dir/created.txt", "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )

    assert outcome.result.status == "ok"
    created = tmp_path / "workspace" / "nested" / "dir" / "created.txt"
    assert created.exists()

    result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    assert not created.exists()
    assert not (tmp_path / "workspace" / "nested" / "dir").exists()
    assert not (tmp_path / "workspace" / "nested").exists()
    assert (tmp_path / "workspace").exists()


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
async def test_runtime_rollback_refreshes_saved_run_updated_at(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    original_updated_at = checkpoint.snapshot.updated_at

    time.sleep(0.001)
    result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    record = next(record for record in runtime.list_saved_run_records() if record.run_id == runtime.run.id)
    assert record.updated_at > original_updated_at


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


@pytest.mark.asyncio
async def test_runtime_rollback_warns_when_filesystem_write_tracking_fails(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.executor.mutation_recorder = _FailingMutationRecorder()
    invocation_id = f"{runtime.run.id}:step_1:call_1:1"
    runtime.tool_journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=runtime.run.id,
            step_id="step_1",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=1,
            tool_name="write_file",
            arguments={"path": "created.txt", "content": "new"},
            risk=RiskLevel.WRITES_FS,
            provider="first_party",
        )
    )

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
        invocation_id=invocation_id,
    )
    created = tmp_path / "workspace" / "created.txt"

    assert created.read_text(encoding="utf-8") == "new"
    assert outcome.result.status == "error"
    assert outcome.result.metadata["rollback_tracking_failed"] is True
    record = runtime.tool_journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.metadata["rollback_tracking_failed"] is True

    preview = runtime.preview_rollback(checkpoint.checkpoint_id)
    result = runtime.rollback(checkpoint.checkpoint_id)

    assert preview.changes == ()
    assert preview.unknown_side_effects == ("write_file",)
    assert result.applied is True
    assert created.read_text(encoding="utf-8") == "new"


@pytest.mark.asyncio
async def test_runtime_rollback_does_not_warn_for_legacy_tracked_filesystem_write(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    invocation_id = f"{runtime.run.id}:step_legacy:call_legacy:1"
    target = tmp_path / "workspace" / "legacy.txt"
    runtime.run_store.record_workspace_mutation(
        WorkspaceMutation(
            mutation_id="legacy_mutation",
            run_id=runtime.run.id,
            checkpoint_id=checkpoint.checkpoint_id,
            step_id="step_legacy",
            invocation_id=invocation_id,
            tool_name="write_file",
            operations=(
                FileMutationOperation(
                    path=str(target),
                    operation_type="create",
                    existed_before=False,
                    before_hash="",
                    after_hash="",
                ),
            ),
        )
    )
    runtime.tool_journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=runtime.run.id,
            step_id="step_legacy",
            node_id="tools",
            tool_call_id="call_legacy",
            batch_index=1,
            tool_name="write_file",
            arguments={"path": "legacy.txt", "content": "old"},
            risk=RiskLevel.WRITES_FS,
            provider="first_party",
        )
    )
    runtime.tool_journal.record_finished(invocation_id, ToolResult(status="ok", text="legacy success"))

    preview = runtime.preview_rollback(checkpoint.checkpoint_id)

    assert preview.changes
    assert preview.unknown_side_effects == ()


@pytest.mark.asyncio
async def test_runtime_rollback_does_not_warn_for_filesystem_write_before_write_failure(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    invocation_id = f"{runtime.run.id}:step_error:call_error:1"
    runtime.tool_journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=runtime.run.id,
            step_id="step_error",
            node_id="tools",
            tool_call_id="call_error",
            batch_index=1,
            tool_name="write_file",
            arguments={"path": "../outside.txt", "content": "new"},
            risk=RiskLevel.WRITES_FS,
            provider="first_party",
        )
    )

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"path": "../outside.txt", "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_error",
            tool_call_id="call_error",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=invocation_id,
    )

    assert outcome.result.status == "error"
    assert outcome.result.metadata["rollback_no_change"] is True
    assert not (tmp_path / "outside.txt").exists()
    preview = runtime.preview_rollback(checkpoint.checkpoint_id)
    assert preview.changes == ()
    assert preview.unknown_side_effects == ()


@pytest.mark.asyncio
async def test_runtime_rollback_does_not_warn_for_pre_start_filesystem_journal_records(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    for suffix in ("planned", "policy", "approval_required", "approved"):
        invocation_id = f"{runtime.run.id}:step_{suffix}:call_{suffix}:1"
        runtime.tool_journal.record_planned(
            ToolInvocationRecord(
                invocation_id=invocation_id,
                run_id=runtime.run.id,
                step_id=f"step_{suffix}",
                node_id="tools",
                tool_call_id=f"call_{suffix}",
                batch_index=1,
                tool_name="write_file",
                arguments={"path": f"{suffix}.txt", "content": "new"},
                risk=RiskLevel.WRITES_FS,
                provider="first_party",
            )
        )
        if suffix == "policy":
            runtime.tool_journal.record_policy_decided(
                invocation_id,
                PolicyResult(decision=PolicyDecision.ALLOW),
            )
        elif suffix == "approval_required":
            runtime.tool_journal.record_policy_decided(
                invocation_id,
                PolicyResult(decision=PolicyDecision.REQUIRE_APPROVAL),
            )
            runtime.tool_journal.record_approval_required(invocation_id)
        elif suffix == "approved":
            runtime.tool_journal.record_policy_decided(
                invocation_id,
                PolicyResult(decision=PolicyDecision.REQUIRE_APPROVAL),
            )
            runtime.tool_journal.record_approval_decided(
                invocation_id,
                ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True),
            )

    preview = runtime.preview_rollback(checkpoint.checkpoint_id)

    assert preview.changes == ()
    assert preview.unknown_side_effects == ()
