from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime import rollback as rollback_recovery
from austere.app.session import AgentSession
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.persistence import SQLiteRunStore, restore_run
from austere.core.persistence.checkpoint import FileMutationOperation, RunCheckpointRecord, WorkspaceMutation
from austere.core.persistence.rollback_operation import RollbackPendingError
from austere.core.persistence.run_data_store import RunDataStore
from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.runtime import rollback as rollback_files
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import PersistedToolOutput, ToolResult, ToolResultOutput
from austere.core.tools.flow.journal import ToolInvocationRecord
from tests.helpers.llm_messages import llm_from_dict, llm_text


@dataclass
class _Scenario:
    runtime: AgentRuntimeV2
    checkpoint: RunCheckpointRecord
    future: RunCheckpointRecord
    paths: tuple[Path, ...]
    outputs: tuple[Path, ...]
    invocation_ids: tuple[str, ...]


def _runtime(root: Path) -> AgentRuntimeV2:
    workspace = root / "workspace"
    workspace.mkdir(exist_ok=True)
    return AgentRuntimeV2(
        llm_config={},
        memory_enabled=False,
        skills_enabled=False,
        instruction_cwd=workspace,
        mcp_workspace=[str(workspace)],
        autosave=True,
        run_store=SQLiteRunStore(root / "runs"),
    )


def _scenario(root: Path, *, same_path: bool = False) -> _Scenario:
    runtime = _runtime(root)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    paths, outputs, invocation_ids = [], [], []
    for index in range(2):
        path = root / "workspace" / ("shared.txt" if same_path else f"file-{index}.txt")
        before = path.read_bytes() if path.exists() else f"original-{index}".encode()
        path.write_bytes(before)
        mode = path.stat().st_mode
        after = f"changed-{index}".encode()
        path.write_bytes(after)
        invocation_id = f"{runtime.run.id}:step-{index}:call-{index}:1"
        operation = FileMutationOperation(
            path=str(path),
            operation_type="overwrite",
            existed_before=True,
            before_hash=hashlib.sha256(before).hexdigest(),
            after_hash=hashlib.sha256(after).hexdigest(),
            before_content=before,
            before_mode=mode,
            after_mode=mode,
        )
        runtime.run_store.record_workspace_mutation(
            WorkspaceMutation(
                mutation_id=f"mutation-{index}",
                run_id=runtime.run.id,
                checkpoint_id=checkpoint.checkpoint_id,
                step_id=f"step-{index}",
                invocation_id=invocation_id,
                tool_name="write_file",
                operations=(operation,),
                created_at=time.time(),
            )
        )
        stored = runtime.tool_output_store.write_text(
            run_id=runtime.run.id, invocation_id=invocation_id, text=f"output-{index}"
        )
        runtime.tool_journal.record_planned(
            ToolInvocationRecord(
                invocation_id=invocation_id,
                run_id=runtime.run.id,
                step_id=f"step-{index}",
                node_id="tools",
                tool_call_id=f"call-{index}",
                batch_index=0,
                tool_name="write_file",
                arguments={"file_path": str(path)},
                provider="first_party",
            )
        )
        runtime.tool_journal.record_started(invocation_id)
        result = ToolResult(
            status="ok",
            text=f"output-{index}",
            output=ToolResultOutput(
                persisted=PersistedToolOutput(str(stored.path), stored.uri, stored.chars, stored.sha256)
            ),
        )
        runtime.tool_journal.record_finished(invocation_id, result)
        runtime.history.append_tool_observation(
            ToolObservation(
                tool_call_id=f"call-{index}",
                tool_name="write_file",
                arguments={"file_path": str(path)},
                result=result,
                invocation_id=invocation_id,
            ),
            metadata=HistoryMetadata(run_id=runtime.run.id, node_id="tools", step_id=f"step-{index}"),
        )
        paths.append(path)
        outputs.append(stored.path)
        invocation_ids.append(invocation_id)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    future = runtime.create_run_checkpoint(kind="turn_start")
    assert future is not None
    return _Scenario(runtime, checkpoint, future, tuple(paths), tuple(outputs), tuple(invocation_ids))


def _texts(runtime: AgentRuntimeV2) -> list[str]:
    return [llm_text(item.content) for item in runtime.history.items() if item.kind.value == "message"]


@pytest.mark.parametrize("autosave", [False, True])
def test_rollback_commit_failure_keeps_projection_and_all_recovery_records(monkeypatch, tmp_path, autosave):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime
    runtime.options.autosave = autosave
    original_write = RunDataStore._write_checkpoint

    def fail_result_checkpoint(data, conn, checkpoint):
        if checkpoint.kind == "rollback_result":
            raise OSError("injected rollback result checkpoint failure")
        return original_write(data, conn, checkpoint)

    with monkeypatch.context() as patch:
        patch.setattr(RunDataStore, "_write_checkpoint", fail_result_checkpoint)
        result = runtime.rollback(scenario.checkpoint.checkpoint_id)

    assert not result.applied
    assert runtime.rollback_recovery().pending
    assert _texts(runtime) == ["before", "after"]
    assert [path.read_text() for path in scenario.paths] == ["original-0", "original-1"]
    assert all(path.exists() for path in scenario.outputs)
    assert {record.checkpoint_id for record in runtime.list_checkpoints()} == {
        scenario.checkpoint.checkpoint_id,
        scenario.future.checkpoint_id,
    }
    assert len(runtime.run_store.list_workspace_mutations(runtime.run.id)) == 2
    assert {record.invocation_id for record in runtime.tool_journal.records_for_run(runtime.run.id)} == set(
        scenario.invocation_ids
    )
    restored = _runtime(tmp_path)
    restored.load_run(runtime.run.id)
    assert _texts(restored) == ["before", "after"]
    assert restored.rollback_recovery().pending
    assert restored.retry_rollback().applied
    assert _texts(restored) == ["before"]
    assert [record.kind for record in restored.list_checkpoints()] == ["turn_start", "rollback_result"]
    assert restored.run_store.list_workspace_mutations(runtime.run.id) == []
    assert restored.tool_journal.records_for_run(runtime.run.id) == []
    assert all(not path.exists() for path in scenario.outputs)
    checkpoint_ids = [record.checkpoint_id for record in restored.list_checkpoints()]
    assert restored.retry_rollback().applied
    assert [record.checkpoint_id for record in restored.list_checkpoints()] == checkpoint_ids


def test_rollback_schema_initializes_after_partial_legacy_migration(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.save_run()
    with sqlite3.connect(runtime.run_store.run_db_path(runtime.run.id)) as conn:
        conn.execute("DROP TABLE rollback_operations")
        conn.execute("DELETE FROM rollback_guard")

    reopened = SQLiteRunStore(tmp_path / "runs")

    assert reopened.rollback_operation(runtime.run.id) is None
    assert reopened.rollback_revision(runtime.run.id) == 0


_CRASH_CHILD = """
import os
import sys
from pathlib import Path
from austere.app.runtime import AgentRuntimeV2
from austere.core.persistence import SQLiteRunStore
from austere.core.runtime import rollback as files

root, run_id, checkpoint_id, point, force = sys.argv[1:]
root = Path(root)
runtime = AgentRuntimeV2(
    llm_config={}, memory_enabled=False, skills_enabled=False,
    instruction_cwd=root / 'workspace', mcp_workspace=[str(root / 'workspace')],
    autosave=True, run_store=SQLiteRunStore(root / 'runs'),
)
runtime.load_run(run_id)
restore = files.restore_operation
update = runtime.run_store.update_rollback
def interrupted_restore(operation):
    if point == 'before_restore':
        os._exit(73)
    restore(operation)
    if point == 'after_restore':
        os._exit(73)
def interrupted_update(operation):
    saved = update(operation)
    if point == 'after_progress' and saved.cursor == 1 and not saved.intent:
        os._exit(73)
    return saved
files.restore_operation = interrupted_restore
runtime.run_store.update_rollback = interrupted_update
runtime.rollback(checkpoint_id, force=force == 'true')
raise AssertionError('Expected process interruption was not reached')
"""


def _crash_rollback(root, scenario, point, *, force=False):
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            _CRASH_CHILD,
            str(root),
            scenario.runtime.run.id,
            scenario.checkpoint.checkpoint_id,
            point,
            "true" if force else "false",
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert child.returncode == 73, child.stdout + child.stderr


@pytest.mark.parametrize("point", ["before_restore", "after_restore", "after_progress"])
@pytest.mark.parametrize("same_path", [False, True])
def test_process_interruption_preserves_progress_and_can_retry_after_compact(tmp_path, point, same_path):
    scenario = _scenario(tmp_path, same_path=same_path)
    _crash_rollback(tmp_path, scenario, point)
    partial_bytes = [path.read_bytes() for path in scenario.paths]
    assert all(path.exists() for path in scenario.outputs)

    restored = _runtime(tmp_path)
    restored.load_run(scenario.runtime.run.id)

    assert restored.rollback_recovery().pending
    assert [path.read_bytes() for path in scenario.paths] == partial_bytes  # Loading never resumes file writes.
    assert _texts(restored) == ["before", "after"]
    assert len(restored.run_store.list_workspace_mutations(restored.run.id)) == 2
    restored.run_store.compact()
    result = restored.retry_rollback()
    assert result.applied
    assert _texts(restored) == ["before"]
    assert [path.read_text() for path in scenario.paths] == (
        ["original-0", "original-0"] if same_path else ["original-0", "original-1"]
    )
    assert all(not path.exists() for path in scenario.outputs)
    committed_ids = [record.checkpoint_id for record in restored.list_checkpoints()]
    assert restored.retry_rollback().applied
    assert [record.checkpoint_id for record in restored.list_checkpoints()] == committed_ids


def test_force_before_process_interruption_is_not_authorization_for_retry(tmp_path):
    scenario = _scenario(tmp_path)
    scenario.paths[-1].write_text("external edit before force")
    _crash_rollback(tmp_path, scenario, "before_restore", force=True)
    restored = _runtime(tmp_path)
    restored.load_run(scenario.runtime.run.id)

    rejected = restored.retry_rollback()

    assert not rejected.applied
    assert restored.rollback_recovery().pending
    assert scenario.paths[-1].read_text() == "external edit before force"
    assert restored.retry_rollback(force=True).applied
    assert [path.read_text() for path in scenario.paths] == ["original-0", "original-1"]


@pytest.mark.parametrize("failure_site", ["output", "index", "objects"])
def test_postcommit_cleanup_failure_warns_and_retries_without_reapplying_files(monkeypatch, tmp_path, failure_site):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime

    def fail_cleanup(*args, **kwargs):
        raise OSError("injected postcommit cleanup failure")

    with monkeypatch.context() as patch:
        if failure_site == "output":
            patch.setattr(ToolOutputStore, "delete_output_path", fail_cleanup)
        elif failure_site == "index":
            patch.setattr(runtime.run_store, "repair_rollback_index", fail_cleanup)
        else:
            patch.setattr(runtime.run_store, "cleanup_rollback_objects", fail_cleanup)
        result = runtime.rollback(scenario.checkpoint.checkpoint_id)

    assert result.applied
    assert result.warnings
    assert runtime.rollback_recovery().phase == "committed"
    assert _texts(runtime) == ["before"]
    assert runtime.tool_journal.records_for_run(runtime.run.id) == []
    assert runtime.run_store.list_workspace_mutations(runtime.run.id) == []
    checkpoint_ids = [record.checkpoint_id for record in runtime.list_checkpoints()]
    scenario.paths[0].write_text("new edit after committed rollback")

    retried = runtime.retry_rollback()

    assert retried.applied
    assert not retried.warnings
    assert scenario.paths[0].read_text() == "new edit after committed rollback"
    assert all(not path.exists() for path in scenario.outputs)
    assert [record.checkpoint_id for record in runtime.list_checkpoints()] == checkpoint_ids
    indexed = next(record for record in runtime.list_saved_run_records() if record.run_id == runtime.run.id)
    assert indexed.updated_at == runtime.run_store.load(runtime.run.id).updated_at


def test_abandon_after_partial_restore_retains_files_and_original_history(monkeypatch, tmp_path):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime
    restore = rollback_files.restore_operation
    calls = 0

    def fail_second(operation):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected second restore failure")
        restore(operation)

    with monkeypatch.context() as patch:
        patch.setattr(rollback_files, "restore_operation", fail_second)
        failed = runtime.rollback(scenario.checkpoint.checkpoint_id)
    assert not failed.applied
    partial = [path.read_bytes() for path in scenario.paths]

    abandoned = runtime.abandon_rollback()

    assert abandoned.phase == "abandoned"
    assert not runtime.rollback_recovery().pending
    assert [path.read_bytes() for path in scenario.paths] == partial
    assert _texts(runtime)[:2] == ["before", "after"]
    assert str(scenario.paths[-1]) in _texts(runtime)[-1]
    assert all(path.exists() for path in scenario.outputs)
    assert len(runtime.run_store.list_workspace_mutations(runtime.run.id)) == 2
    assert len(runtime.tool_journal.records_for_run(runtime.run.id)) == 2
    reloaded = _runtime(tmp_path)
    reloaded.load_run(runtime.run.id)
    assert reloaded.rollback_recovery().phase == "abandoned"
    assert "explicitly abandoned" in _texts(reloaded)[-1]


@pytest.mark.parametrize("failure_site", ["commit_acknowledgement", "memory_install"])
def test_failure_after_commit_requires_reload_and_never_repeats_file_restore(monkeypatch, tmp_path, failure_site):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime
    commit = runtime.run_store.commit_rollback

    def lose_acknowledgement(operation, snapshot):
        commit(operation, snapshot)
        raise OSError("injected lost commit acknowledgement")

    def fail_install(*args, **kwargs):
        raise OSError("injected memory installation failure")

    with monkeypatch.context() as patch:
        if failure_site == "commit_acknowledgement":
            patch.setattr(runtime.run_store, "commit_rollback", lose_acknowledgement)
        else:
            patch.setattr(runtime.rollbacks, "_install", fail_install)
        result = runtime.rollback(scenario.checkpoint.checkpoint_id)

    assert result.applied
    assert result.warnings
    assert runtime.rollback_recovery().phase == "committed"
    assert _texts(runtime) == ["before", "after"]
    assert all(path.exists() for path in scenario.outputs)
    with pytest.raises(RollbackPendingError):
        runtime.retry_rollback(force=True)
    with pytest.raises(RollbackPendingError):
        runtime.save_run()
    scenario.paths[0].write_text("new edit after successful commit")

    runtime.load_run(runtime.run.id)

    assert _texts(runtime) == ["before"]
    assert scenario.paths[0].read_text() == "new edit after successful commit"
    assert all(not path.exists() for path in scenario.outputs)
    assert [record.kind for record in runtime.list_checkpoints()] == ["turn_start", "rollback_result"]


@pytest.mark.parametrize("same_path", [False, True])
def test_explicit_retry_force_can_replace_new_edits_to_already_restored_paths(monkeypatch, tmp_path, same_path):
    scenario = _scenario(tmp_path, same_path=same_path)
    runtime = scenario.runtime

    def fail_commit(*args, **kwargs):
        raise OSError("injected commit failure after all files restored")

    with monkeypatch.context() as patch:
        patch.setattr(runtime.run_store, "commit_rollback", fail_commit)
        result = runtime.rollback(scenario.checkpoint.checkpoint_id)
    assert not result.applied
    scenario.paths[-1].write_text("new external edit after file recovery")
    blocked = runtime.retry_rollback()
    assert not blocked.applied
    assert scenario.paths[-1].read_text() == "new external edit after file recovery"

    forced = runtime.retry_rollback(force=True)

    assert forced.applied
    assert [path.read_text() for path in scenario.paths] == (
        ["original-0", "original-0"] if same_path else ["original-0", "original-1"]
    )
    assert _texts(runtime) == ["before"]


def test_progress_keeps_plan_bytes_immutable_and_commit_discards_recovery_preimages(monkeypatch, tmp_path):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime
    db_path = runtime.run_store.run_db_path(runtime.run.id)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TRIGGER prevent_pending_plan_rewrite BEFORE UPDATE OF payload_json ON rollback_operations "
            "WHEN NEW.phase IN ('prepared', 'restoring') "
            "BEGIN SELECT RAISE(FAIL, 'pending recovery plan must stay immutable'); END"
        )
    restore = rollback_files.restore_operation

    def fail_second_path(operation):
        if operation.path == str(scenario.paths[0]):
            raise OSError("injected restore failure")
        restore(operation)

    with monkeypatch.context() as patch:
        patch.setattr(rollback_files, "restore_operation", fail_second_path)
        failed = runtime.rollback(scenario.checkpoint.checkpoint_id)
    assert not failed.applied
    assert failed.restored_paths == (str(scenario.paths[1]),)
    pending = runtime.run_store.rollback_operation(runtime.run.id)
    assert pending.pending
    assert all(item.before_content is not None for item in pending.operations)
    assert runtime.run_store.has_pending_rollback(runtime.run.id)
    with sqlite3.connect(db_path) as conn:
        payload, progress = conn.execute("SELECT payload_json, progress_json FROM rollback_operations").fetchone()
    assert json.loads(progress)["cursor"] == 1
    runtime.run_store.update_rollback(replace(pending, warnings=("test progress annotation",)))
    with sqlite3.connect(db_path) as conn:
        updated_payload, updated_progress = conn.execute(
            "SELECT payload_json, progress_json FROM rollback_operations"
        ).fetchone()
    assert updated_payload == payload
    assert json.loads(updated_progress)["version"] > json.loads(progress)["version"]

    result = runtime.retry_rollback()

    assert result.applied
    assert result.restored_paths == (str(scenario.paths[1]), str(scenario.paths[0]))
    terminal = runtime.run_store.rollback_operation(runtime.run.id)
    assert terminal.phase == "committed"
    assert not runtime.run_store.has_pending_rollback(runtime.run.id)
    assert all(item.before_content is None for item in terminal.operations)
    retained = restore_run(terminal.original)
    assert [llm_text(item.content) for item in retained.history.items()] == ["before"]
    assert terminal.checkpoint.checkpoint_id == scenario.checkpoint.checkpoint_id
    assert terminal.checkpoint.sequence == scenario.checkpoint.sequence
    assert terminal.info().restored_paths == result.restored_paths
    assert runtime.retry_rollback().restored_paths == result.restored_paths


def test_repeated_rollback_removes_superseded_operation_snapshots(tmp_path):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "last turn"}))
    runtime.create_run_checkpoint(kind="turn_start")
    first = runtime.rollback(scenario.future.checkpoint_id, restore_workspace=False)
    assert first.applied
    assert _texts(runtime) == ["before", "after"]
    first_operation_id = first.recovery.operation_id

    second = runtime.rollback(scenario.checkpoint.checkpoint_id, restore_workspace=False)

    assert second.applied
    assert _texts(runtime) == ["before"]
    with sqlite3.connect(runtime.run_store.run_db_path(runtime.run.id)) as conn:
        rows = conn.execute("SELECT operation_id, payload_json FROM rollback_operations").fetchall()
    assert [row[0] for row in rows] == [second.recovery.operation_id]
    assert rows[0][0] != first_operation_id
    payload = json.loads(rows[0][1])
    assert len(payload["original"]["history"]) == 1
    assert len(payload["checkpoint"]["snapshot"]["history"]) == 1


@pytest.mark.parametrize("obstruction", ["directory", "unreadable"])
def test_abandon_keeps_uninspectable_inflight_path_and_records_uncertainty(monkeypatch, tmp_path, obstruction):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime

    def fail_restore(operation):
        raise OSError("injected failure after durable restore intent")

    with monkeypatch.context() as patch:
        patch.setattr(rollback_files, "restore_operation", fail_restore)
        result = runtime.rollback(scenario.checkpoint.checkpoint_id)
    assert not result.applied
    pending = runtime.run_store.rollback_operation(runtime.run.id)
    assert pending.intent
    target = scenario.paths[-1]
    original_state = rollback_recovery._file_state

    def unreadable(path):
        if path == str(target):
            raise PermissionError("cannot read in-flight file")
        return original_state(path)

    if obstruction == "directory":
        target.unlink()
        target.mkdir()
    with monkeypatch.context() as patch:
        if obstruction == "unreadable":
            patch.setattr(rollback_recovery, "_file_state", unreadable)
        abandoned = runtime.abandon_rollback()

    assert abandoned.phase == "abandoned"
    assert str(target) in abandoned.pending_paths
    assert not runtime.run_store.has_pending_rollback(runtime.run.id)
    assert _texts(runtime)[:2] == ["before", "after"]
    notice = _texts(runtime)[-1]
    assert str(target) in notice
    assert "confirm" in notice.lower()
    assert target.is_dir() if obstruction == "directory" else target.read_text() == "changed-1"
    assert all(path.exists() for path in scenario.outputs)


def test_session_rollback_rejects_legacy_store_before_calling_new_strict_signature(tmp_path):
    scenario = _scenario(tmp_path)
    runtime = scenario.runtime
    original_store = runtime.run_store
    reads = []

    class LegacyStore:
        def load_run_checkpoint(self, run_id, checkpoint_id):
            reads.append("checkpoint")
            return original_store.load_run_checkpoint(run_id, checkpoint_id)

        def list_workspace_mutations(self, run_id, *, after_sequence=-1):
            reads.append("mutations")
            return original_store.list_workspace_mutations(run_id, after_sequence=after_sequence)

    runtime.resources.run_store = LegacyStore()
    session = AgentSession(runtime)

    result = session.rollback(scenario.checkpoint.checkpoint_id, restore_workspace=True)

    assert result.status == "blocked"
    assert "does not support atomic rollback" in result.message
    assert reads == []
    assert [path.read_text() for path in scenario.paths] == ["changed-0", "changed-1"]
    assert all(path.exists() for path in scenario.outputs)
