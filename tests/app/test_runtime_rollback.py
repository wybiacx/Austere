from __future__ import annotations

import sqlite3
import time
from dataclasses import replace

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_metadata import node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.persistence import (
    SQLiteRunStore,
)
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import FilesystemEffectKind, ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord
from austere.core.tools.flow.policy import PolicyDecision
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.rollback import _encoded_user_message, _started_runtime


def _message_texts(history: HistoryStore) -> list[str]:
    return [llm_text(item.content) for item in history.items()]


@pytest.mark.asyncio
async def test_runtime_rollback_removes_file_created_by_write_file(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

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
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )

    assert outcome.result.status == "ok"
    created = tmp_path / "workspace" / "created.txt"
    assert created.read_text(encoding="utf-8") == "new"

    result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    assert not created.exists()


@pytest.mark.asyncio
async def test_runtime_rollback_does_not_track_out_of_scope_write(tmp_path):
    # An out-of-scope write records NO content-based rollback (approving the
    # write is not consent to persist the target's bytes). It is surfaced as a
    # non-auto-reversible unknown side effect and rollback leaves it in place.
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    outside = tmp_path / "outside.txt"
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
            arguments={"file_path": str(outside), "content": "new"},
            risk=RiskLevel.DANGEROUS,
            provider="first_party",
        )
    )

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"file_path": str(outside), "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=invocation_id,
    )

    assert outcome.result.status == "ok"
    assert outcome.result.filesystem_effect is not None
    assert outcome.result.filesystem_effect.kind == FilesystemEffectKind.UNTRACKED
    assert outside.read_text(encoding="utf-8") == "new"
    # No workspace mutation was persisted for the out-of-scope write.
    assert runtime.run_store.list_workspace_mutations(runtime.run.id) == []

    preview = runtime.preview_rollback(checkpoint.checkpoint_id)
    assert "write_file" in preview.unknown_side_effects

    result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    # Not auto-reverted: the out-of-scope file stays (its old bytes were never
    # stored, so there is nothing to restore).
    assert outside.exists()


@pytest.mark.asyncio
async def test_runtime_rollback_removes_created_parent_directories(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    outcome = await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"file_path": str(tmp_path / "workspace" / "nested/dir/created.txt"), "content": "new"},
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
            arguments={"file_path": str(tmp_path / "workspace" / "created.txt"), "content": "new"},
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
async def test_runtime_rollback_conversation_only_keeps_files_and_prunes_history(tmp_path):
    runtime = await _started_runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    await runtime.executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"file_path": str(tmp_path / "workspace" / "created.txt"), "content": "new"},
            run_id=runtime.run.id,
            node_id="tools",
            step_id="step_1",
            tool_call_id="call_1",
        ),
        policy_result=PolicyDecision.ALLOW,
        invocation_id=f"{runtime.run.id}:step_1:call_1:1",
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    future = runtime.create_run_checkpoint(kind="turn_start")
    assert future is not None
    created = tmp_path / "workspace" / "created.txt"

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.applied is True
    assert result.restored_paths == ()
    assert created.read_text(encoding="utf-8") == "new"
    assert _message_texts(runtime.history) == ["before"]
    checkpoints = runtime.list_checkpoints()
    assert [item.kind for item in checkpoints] == ["turn_start", "rollback_result"]
    assert future.checkpoint_id not in {item.checkpoint_id for item in checkpoints}
    assert runtime.run_store.list_workspace_mutations(runtime.run.id, after_sequence=checkpoint.sequence) == []


@pytest.mark.asyncio
async def test_runtime_rollback_replaces_saved_sqlite_projection_before_resume(tmp_path):
    runtime = await _started_runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    observation = ToolObservation(
        tool_call_id="future_call",
        tool_name="write_file",
        arguments={"file_path": str(tmp_path / "workspace" / "future.txt"), "content": "future"},
        result=ToolResult(status="ok", text="future result"),
    )
    runtime.history.append_tool_observation(
        observation,
        metadata=node_metadata(runtime.run.id, "tools", "future_step"),
    )
    step_event = Event(
        run_id=runtime.run.id,
        step_id="future_step",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={"name": "write_file"},
        ts=123.0,
    )
    runtime.run.state.steps.append(
        Step(
            id="future_step",
            node_id="tools",
            inputs=ContextWindow(llm_messages=[llm_from_dict(message) for message in []]),
            output=StepOutput(tool_observations=[observation]),
            usage=Usage(),
            events=[step_event],
        )
    )
    runtime.run.events.append(
        Event(
            run_id=runtime.run.id,
            step_id="",
            node_id="",
            kind=EventKind.RUN_PAUSED,
            payload={},
            ts=124.0,
        )
    )
    future = runtime.create_run_checkpoint(kind="turn_start", summary="future")
    assert future is not None

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.applied is True
    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1:11434/v1",
        },
        instruction_cwd=tmp_path / "workspace",
        mcp_workspace=[str(tmp_path / "workspace")],
        run_store=runtime.run_store,
    )
    restored.load_run(runtime.run.id)
    assert _message_texts(restored.history) == ["before"]
    assert restored.run.state.steps == []
    assert restored.run.events == []
    assert future.checkpoint_id not in {item.checkpoint_id for item in restored.list_checkpoints()}


@pytest.mark.asyncio
async def test_runtime_rollback_synchronizes_active_memory_and_sqlite_projection(tmp_path):
    runtime = await _started_runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    future = runtime.create_run_checkpoint(kind="turn_start", summary="future")
    assert future is not None

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.applied is True
    assert runtime.history is runtime.run.history
    assert _message_texts(runtime.history) == ["before"]
    assert _message_texts(runtime.run.history) == ["before"]
    saved = runtime.run_store.load(runtime.run.id)
    assert [item["content"] for item in saved.history] == [_encoded_user_message("before")]
    assert isinstance(runtime.run_store, SQLiteRunStore)
    with sqlite3.connect(runtime.run_store.run_db_path(runtime.run.id)) as conn:
        rows = conn.execute(
            """
            SELECT r.position, m.kind, m.content_json
            FROM current_history_refs AS r
            JOIN history_entities AS m ON m.entity_hash = r.entity_hash
            ORDER BY r.position
            """,
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == 0
    assert rows[0][1] == "message"
    assert '"before"' in rows[0][2]
    assert '"after"' not in rows[0][2]


@pytest.mark.asyncio
async def test_runtime_rollback_prunes_future_tool_journal_records(tmp_path):
    runtime = await _started_runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    invocation_id = f"{runtime.run.id}:future_step:future_call:1"
    runtime.tool_journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=runtime.run.id,
            step_id="future_step",
            node_id="tools",
            tool_call_id="future_call",
            batch_index=0,
            tool_name="update_file",
            arguments={"file_path": "notes.txt"},
            created_at=checkpoint.created_at + 1.0,
        )
    )
    runtime.tool_journal.record_started(invocation_id)
    runtime.tool_journal.record_finished(invocation_id, ToolResult(status="ok", text="stale future result"))

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.applied is True
    assert runtime.tool_journal.get(invocation_id) is None
    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1:11434/v1",
        },
        instruction_cwd=tmp_path / "workspace",
        mcp_workspace=[str(tmp_path / "workspace")],
        run_store=runtime.run_store,
    )
    restored.load_run(runtime.run.id)

    assert _message_texts(restored.history) == ["before"]


@pytest.mark.asyncio
async def test_runtime_load_syncs_memory_to_latest_rollback_result(tmp_path):
    runtime = await _started_runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    observation = ToolObservation(
        tool_call_id="stale_call",
        tool_name="update_file",
        arguments={"file_path": "notes.txt"},
        result=ToolResult(status="ok", text="stale update"),
    )
    runtime.history.append_tool_observation(
        observation,
        metadata=node_metadata(runtime.run.id, "tools", "stale_step"),
    )
    stale_item = runtime.snapshot().history[-1]

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.applied is True
    rollback_checkpoint = runtime.list_checkpoints()[-1]
    assert rollback_checkpoint.kind == "rollback_result"
    rollback_snapshot = runtime.run_store.load_run_checkpoint(
        rollback_checkpoint.run_id,
        rollback_checkpoint.checkpoint_id,
    ).snapshot
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after rollback"}))
    after_item = runtime.snapshot().history[-1]
    dirty_snapshot = replace(
        runtime.snapshot(),
        history=[*rollback_snapshot.history, stale_item, after_item],
    )
    runtime.run_store.save(dirty_snapshot)
    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1:11434/v1",
        },
        instruction_cwd=tmp_path / "workspace",
        mcp_workspace=[str(tmp_path / "workspace")],
        run_store=runtime.run_store,
    )

    restored.load_run(runtime.run.id)

    assert _message_texts(restored.history) == ["before", "after rollback"]
    reloaded = restored.run_store.load(runtime.run.id)
    assert [item["content"] for item in reloaded.history] == [
        _encoded_user_message("before"),
        _encoded_user_message("after rollback"),
    ]


@pytest.mark.asyncio
async def test_runtime_rollback_refreshes_saved_run_updated_at(tmp_path):
    runtime = await _started_runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    original_updated_at = runtime.run_store.load_run_checkpoint(
        checkpoint.run_id,
        checkpoint.checkpoint_id,
    ).snapshot.updated_at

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
                "file_path": str(tmp_path / "workspace" / "existing.txt"),
                "old_string": "old value",
                "new_string": "new value",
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
                "file_path": str(tmp_path / "workspace" / "existing.txt"),
                "old_string": "one",
                "new_string": "two",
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
                "file_path": str(tmp_path / "workspace" / "existing.txt"),
                "old_string": "two",
                "new_string": "three",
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
            arguments={"file_path": str(tmp_path / "workspace" / "created.txt"), "content": "new"},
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
