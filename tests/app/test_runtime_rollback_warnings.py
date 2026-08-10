from __future__ import annotations

import pytest

from austere.core.persistence import (
    FileMutationOperation,
    WorkspaceMutation,
)
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import FilesystemEffectKind, ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord
from austere.core.tools.flow.policy import PolicyDecision, PolicyResult
from tests.helpers.rollback import _started_runtime


class _FailingMutationRecorder:
    def record_workspace_mutation(self, mutation) -> None:
        raise RuntimeError("mutation store unavailable")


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
            arguments={"file_path": str(tmp_path / "workspace" / "created.txt"), "content": "new"},
            risk=RiskLevel.WRITES_FS,
            provider="first_party",
        )
    )

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"file_path": str(tmp_path / "workspace" / "created.txt"), "content": "new"},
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
    assert outcome.result.filesystem_effect is not None
    assert outcome.result.filesystem_effect.kind == FilesystemEffectKind.TRACKING_FAILED
    record = runtime.tool_journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.filesystem_effect is not None
    assert record.result.filesystem_effect.kind == FilesystemEffectKind.TRACKING_FAILED

    preview = runtime.preview_rollback(checkpoint.checkpoint_id)
    result = runtime.rollback(checkpoint.checkpoint_id)

    assert preview.changes == ()
    assert preview.unknown_side_effects == ("write_file",)
    assert result.applied is True
    assert created.read_text(encoding="utf-8") == "new"


@pytest.mark.asyncio
async def test_runtime_rollback_warns_for_manages_process_tools(tmp_path):
    # bash_kill/shell_kill are zero-approval but not side-effect free: the
    # killed process and the removed task log are irreversible, so rollback
    # must surface them as unknown side effects.
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    invocation_id = f"{runtime.run.id}:step_kill:call_kill:1"
    runtime.tool_journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=runtime.run.id,
            step_id="step_kill",
            node_id="tools",
            tool_call_id="call_kill",
            batch_index=1,
            tool_name="bash_kill",
            arguments={"task_id": "abc123"},
            risk=RiskLevel.MANAGES_PROCESS,
            provider="first_party",
        )
    )
    runtime.tool_journal.record_finished(
        invocation_id, ToolResult(status="ok", text="[killed background task 'abc123'; exit code -15]")
    )

    preview = runtime.preview_rollback(checkpoint.checkpoint_id)

    assert preview.unknown_side_effects == ("bash_kill",)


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
            arguments={"file_path": str(tmp_path / "workspace" / "legacy.txt"), "content": "old"},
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
    # A write that fails at resolution (NO_CHANGE) must leave no rollback trace.
    # An out-of-scope path no longer fails (step 2 allows it with approval), so
    # this uses an invalid null-byte path — still rejected by _resolve.
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    bad_path = str(tmp_path / "workspace") + "/bad\x00.txt"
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
            arguments={"file_path": bad_path, "content": "new"},
            risk=RiskLevel.WRITES_FS,
            provider="first_party",
        )
    )

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"file_path": bad_path, "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_error",
            tool_call_id="call_error",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=invocation_id,
    )

    assert outcome.result.status == "error"
    assert outcome.result.filesystem_effect is not None
    assert outcome.result.filesystem_effect.kind == FilesystemEffectKind.NO_CHANGE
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
                arguments={"file_path": str(tmp_path / "workspace" / f"{suffix}.txt"), "content": "new"},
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
