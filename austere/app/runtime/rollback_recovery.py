"""Prepare, recover and commit user rollbacks without discarding recovery evidence."""

from __future__ import annotations

import hashlib
import stat
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from austere.app.runtime import rollback as rollback_helpers
from austere.app.runtime.recovery import reconcile_tool_journal_after_load
from austere.core.context import PendingReminders, RuntimeReminder, inject_reminders
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.persistence import (
    SUBAGENT_URI_PREFIX,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    restore_run,
    snapshot_run,
)
from austere.core.persistence.checkpoint import FileMutationOperation, WorkspaceMutation
from austere.core.persistence.errors import PersistenceError
from austere.core.persistence.rollback_memory import MemoryRollbackMixin
from austere.core.persistence.rollback_operation import (
    RollbackOperation,
    RollbackPendingError,
    RollbackRecoveryInfo,
    RollbackStore,
)
from austere.core.persistence.snapshot import RunSnapshot
from austere.core.runtime import rollback as files
from austere.core.runtime.run import Run
from austere.core.tools.flow.journal import NullToolInvocationJournal
from austere.core.tools.implementations.reminder.registry import invalidate_reminders

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2

_ABANDON_NOTICES_KEY = "_rollback_abandon_notices"


def flush_abandon_notices(run: Run, *, tool_batch_complete: bool = False) -> None:
    """Append the durable audit only once the assistant/tool batch is closed.

    The mailbox lives in run state (it must survive the snapshot), so this
    works on a Run, not the runtime; one message per notice.
    """
    notices = run.state.data.get(_ABANDON_NOTICES_KEY, ())
    batch_open = bool(run.state.pending_tool_calls) and not tool_batch_complete
    for text in notices:
        if not inject_reminders(
            run.history,
            PendingReminders((RuntimeReminder("rollback_recovery", text),)),
            run_id=run.id,
            batch_open=batch_open,
            extra=HistoryMetadata(source="rollback_recovery", reason="abandoned"),
        ):
            return
    run.state.data.pop(_ABANDON_NOTICES_KEY, None)


def operation(rt: AgentRuntimeV2) -> RollbackOperation | None:
    if not isinstance(rt.run_store, RollbackStore):
        return None
    return rt.run_store.rollback_operation(rt.run.id)


def require_resolved(rt: AgentRuntimeV2) -> None:
    pending = isinstance(rt.run_store, RollbackStore) and rt.run_store.has_pending_rollback(rt.run.id)
    if pending or rt._rollback_reload_required:
        raise RollbackPendingError(
            "rollback recovery requires /rollback --retry or /rollback --abandon (reload if already committed)"
        )


def _supported_store(rt: AgentRuntimeV2) -> RollbackStore:
    store = rt.run_store
    if not isinstance(store, RollbackStore):
        raise RollbackPendingError("run store does not support atomic rollback recovery")
    if isinstance(store, SQLiteRunStore):
        journal = rt.tool_journal
        if not isinstance(journal, SQLiteToolInvocationJournal) or journal.store.db_path != store.db_path:
            raise RollbackPendingError("rollback requires the run store's SQLite journal")
    elif not isinstance(store, MemoryRollbackMixin) or not isinstance(rt.tool_journal, NullToolInvocationJournal):
        raise RollbackPendingError("store/journal combination does not support atomic rollback")
    return store


def start(
    rt: AgentRuntimeV2, checkpoint_id: str, *, restore_workspace: bool = True, force: bool = False
) -> files.RollbackResult:
    store = _supported_store(rt)
    with store.rollback_lock(rt.run.id):
        require_resolved(rt)
        previous = operation(rt)
        if previous is not None and not previous.pending:
            previous = cleanup(rt, previous)
            if previous.cleanup_paths or previous.index_dirty or previous.gc_pending:
                raise RollbackPendingError("previous rollback cleanup is incomplete; use /rollback --retry")
        revision = store.rollback_revision(rt.run.id)
        checkpoint = store.load_run_checkpoint(rt.run.id, checkpoint_id)
        mutations = tuple(store.list_workspace_mutations(rt.run.id, after_sequence=checkpoint.sequence, strict=True))
        _validate_plan(mutations)
        unknown = tuple(rollback_helpers.unknown_side_effects_after(rt, checkpoint))
        preview = files.build_rollback_preview(checkpoint, list(mutations), unknown_side_effects=unknown)
        if restore_workspace and preview.conflicts and not force:
            return files.RollbackResult(preview=preview, applied=False)
        records = [r for r in rt.tool_journal.records_for_run(rt.run.id) if r.created_at > checkpoint.created_at]
        paths = []
        for record in records:
            if record.result is None:
                continue
            persisted = record.result.output.persisted
            if persisted is not None and not persisted.uri.startswith(SUBAGENT_URI_PREFIX):
                paths.append(persisted.path)
            diff = record.result.display_metadata.get("diff_output")
            saved = diff.get("persisted") if isinstance(diff, dict) else None
            if isinstance(saved, dict) and isinstance(saved.get("path"), str):
                paths.append(saved["path"])
        # Only the owning output namespace is eligible. Older malformed paths
        # must not prevent a rollback or grant deletion outside that namespace.
        if rt.tool_output_store is not None:
            root = rt.tool_output_store.output_dir(rt.run.id).resolve(strict=False)
            paths = [str(p) for p in paths if p and Path(p).resolve(strict=False).parent == root]
        else:
            paths = []
        current = RollbackOperation(
            operation_id=uuid.uuid4().hex,
            checkpoint=checkpoint,
            original=rt.snapshot(),
            mutations=mutations,
            invocation_ids=tuple(r.invocation_id for r in records),
            output_paths=tuple(dict.fromkeys(paths)),
            unknown_side_effects=unknown,
            restore_workspace=restore_workspace,
            revision=revision,
        )
        current = store.prepare_rollback(current)
        return _execute(rt, current, force=force)


def retry(rt: AgentRuntimeV2, *, force: bool = False) -> files.RollbackResult:
    store = _supported_store(rt)
    with store.rollback_lock(rt.run.id):
        current = operation(rt)
        if current is None:
            raise RollbackPendingError("no rollback operation to retry")
        if rt._rollback_reload_required:
            raise RollbackPendingError("rollback already committed; reload the run before retrying cleanup")
        if not current.pending:
            return _result(cleanup(rt, current))
        return _execute(rt, current, force=force)


def _execute(rt: AgentRuntimeV2, current: RollbackOperation, *, force: bool) -> files.RollbackResult:
    store = rt.run_store
    committed = False
    commit_attempted = False
    try:
        current = store.update_rollback(replace(current, errors=(), warnings=()))
        rewind = _check_completed_paths(current, force=force)
        if rewind < current.cursor:
            current = store.update_rollback(replace(current, cursor=rewind, intent=False, intent_state={}))
        for index in range(current.cursor, len(current.operations)):
            item = current.operations[index]
            state = _file_state(item.path)
            before = _before_state(item)
            # An intent surviving a crash may already have replaced/unlinked
            # the file. Only that recorded step gets this idempotent treatment.
            already_applied = current.intent and _matches(state, before)
            if not already_applied:
                expected = {"exists": bool(item.after_hash), "hash": item.after_hash, "mode": item.after_mode}
                if not _matches(state, expected) and not force:
                    raise OSError(f"{item.path}: file changed; explicit --force is required to overwrite")
                current = store.update_rollback(replace(current, phase="restoring", intent=True, intent_state=state))
                files._restore_operation(item)
            else:
                files._remove_created_dirs(item.created_dirs)
            current = store.update_rollback(replace(current, cursor=index + 1, intent=False, intent_state={}))
        _check_completed_paths(current)
        snapshot = _candidate_snapshot(rt, current)
        commit_attempted = True
        current = store.commit_rollback(current, snapshot)
        committed = True
        _install(rt, snapshot, current, rolled_back=True)
        return _result(cleanup(rt, current))
    except Exception as exc:
        # A commit can succeed even if its caller loses the acknowledgement.
        # The durable operation is authoritative; never repeat file effects.
        try:
            saved = operation(rt)
        except Exception as read_error:
            if commit_attempted:
                rt._rollback_reload_required = True
            return _result(
                replace(
                    current,
                    errors=(str(exc),),
                    warnings=(f"cannot determine saved rollback progress; reload required: {read_error}",),
                )
            )
        if committed or (
            saved is not None and saved.operation_id == current.operation_id and saved.phase == "committed"
        ):
            current = saved or current
            rt._rollback_reload_required = True
            current = replace(current, warnings=(*current.warnings, f"rollback committed; reload required: {exc}"))
            try:
                current = store.update_rollback(current)
            except Exception:
                pass
            return _result(current)
        current = saved or current
        current = replace(current, errors=(str(exc),))
        try:
            current = store.update_rollback(current)
        except Exception as persist_error:
            current = replace(current, warnings=(f"could not save rollback error: {persist_error}",))
        return _result(current)


def abandon(rt: AgentRuntimeV2) -> RollbackRecoveryInfo:
    store = _supported_store(rt)
    with store.rollback_lock(rt.run.id):
        current = operation(rt)
        if current is None or not current.pending:
            raise RollbackPendingError("no unfinished rollback to abandon")
        # Resolve a write whose completion acknowledgement was interrupted.
        if current.intent and current.cursor < len(current.operations):
            item = current.operations[current.cursor]
            try:
                confirmed = _matches(_file_state(item.path), _before_state(item))
            except OSError as exc:
                # Abandon means keep the actual files, including paths that
                # cannot now be inspected. Do not make inspection a new gate.
                confirmed = False
                current = replace(current, errors=(*current.errors, f"restore could not be confirmed: {exc}"))
            if confirmed:
                current = store.update_rollback(replace(current, cursor=current.cursor + 1, intent=False))
        candidate = restore_run(current.original)
        restored = current.info().restored_paths
        text = (
            f"Rollback {current.operation_id} was explicitly abandoned. Conversation history is retained. "
            "Workspace files remain as they are; completed file restores were not undone.\n"
            + "Restored paths:\n"
            + ("\n".join(restored) or "(none confirmed)")
            + "\nRemaining paths:\n"
            + ("\n".join(current.info().pending_paths) or "(none)")
            + "\nLast failure: "
            + ("; ".join(current.errors) or "user abandoned recovery")
        )
        # This snapshot may still contain pending calls whose terminal results
        # only exist in the journal. Persist the audit without inserting a
        # user-role message between the assistant call and its tool results.
        candidate.state.data.setdefault(_ABANDON_NOTICES_KEY, []).append(text)
        flush_abandon_notices(candidate)
        instructions = rt._resolve_runtime_instructions() if rt._runtime_owned_instructions else None
        snapshot = snapshot_run(
            candidate,
            graph_name=current.original.graph.name,
            graph_version=current.original.graph.version,
            graph_metadata=current.original.graph.metadata,
            runtime_instructions=instructions,
            created_at=current.original.created_at,
            updated_at=time.time(),
        )
        try:
            current = store.abandon_rollback(current, snapshot)
            _install(rt, snapshot, current, rolled_back=False)
            rt._rollback_reload_required = True
            reconcile_tool_journal_after_load(rt)
            flush_abandon_notices(rt.run)
            # Index maintenance remains post-commit cleanup. Its failure must
            # not turn a successful journal recovery into an unusable run.
            reconciled = snapshot_run(
                rt.run,
                graph_name=snapshot.graph.name,
                graph_version=snapshot.graph.version,
                graph_metadata=snapshot.graph.metadata,
                runtime_instructions=snapshot.runtime_instructions,
                created_at=snapshot.created_at,
            )
            current = store.save_rollback_projection(current, reconciled)
            rt._rollback_reload_required = False
        except Exception as exc:
            try:
                saved = operation(rt)
            except Exception:
                saved = None
            if saved is None or not saved.pending:
                rt._rollback_reload_required = True
                raise PersistenceError(
                    "rollback abandonment may be committed; reload the run before continuing"
                ) from exc
            raise
        return cleanup(rt, current).info()


def _candidate_snapshot(rt: AgentRuntimeV2, current: RollbackOperation) -> RunSnapshot:
    candidate = restore_run(current.checkpoint.snapshot)
    invalidate_reminders(candidate.state.data, reason="rollback")
    instructions = rt._resolve_runtime_instructions() if rt._runtime_owned_instructions else None
    return snapshot_run(
        candidate,
        graph_name=current.checkpoint.snapshot.graph.name,
        graph_version=current.checkpoint.snapshot.graph.version,
        graph_metadata=current.checkpoint.snapshot.graph.metadata,
        runtime_instructions=instructions,
        created_at=current.checkpoint.snapshot.created_at,
        updated_at=time.time(),
    )


def _install(rt: AgentRuntimeV2, snapshot: RunSnapshot, current: RollbackOperation, *, rolled_back: bool) -> None:
    candidate = restore_run(snapshot)
    rt.run = candidate
    rt.history = candidate.history
    if rt._runtime_owned_instructions:
        rt.instructions = snapshot.runtime_instructions
    rt._rollback_reload_required = False
    if rolled_back:
        if rt.reminder_registry is not None:
            rt.reminder_registry.reset()
        rt._reset_turn_notices()
        if rt.subagent_registry is not None:
            rt.subagent_registry.settle_tasks_not_in(rt.run.id, rollback_helpers.history_spawned_subagent_ids(rt))
        rt._stash_lost_subagent_notice(cause="rollback")
        rt.force_compact = False
        rt._active_checkpoint_id = current.result_checkpoint_id


def cleanup(rt: AgentRuntimeV2, current: RollbackOperation) -> RollbackOperation:
    if current.pending:
        return current
    paths = []
    warnings = []
    for path in current.cleanup_paths:
        try:
            if rt.tool_output_store is not None:
                rt.tool_output_store.delete_output_path(current.run_id, path)
        except Exception as exc:
            paths.append(path)
            warnings.append(f"output cleanup pending: {path}: {exc}")
    index_dirty = current.index_dirty
    gc_pending = current.gc_pending
    if index_dirty:
        try:
            repaired = rt.run_store.repair_rollback_index(current.run_id, operation=current)
            if repaired is not None:
                current = repaired
                index_dirty = current.index_dirty
        except Exception as exc:
            warnings.append(f"rollback index repair pending: {exc}")
    if gc_pending:
        try:
            rt.run_store.cleanup_rollback_objects(current.run_id)
            gc_pending = False
        except Exception as exc:
            warnings.append(f"rollback object cleanup pending: {exc}")
    updated = replace(
        current, cleanup_paths=tuple(paths), index_dirty=index_dirty, gc_pending=gc_pending, warnings=tuple(warnings)
    )
    if updated != current:
        try:
            return rt.run_store.update_rollback(updated)
        except Exception as exc:
            return replace(updated, warnings=(*updated.warnings, f"rollback cleanup progress was not saved: {exc}"))
    return current


def _result(current: RollbackOperation) -> files.RollbackResult:
    # A failed file restore may itself make the original preview conflict.
    # The frozen operation, rather than a new preview, owns recovery progress.
    changes = tuple(
        files.RollbackFileChange(op.path, "restore" if op.existed_before else "delete") for op in current.operations
    )
    preview = files.RollbackPreview(current.checkpoint, changes, unknown_side_effects=current.unknown_side_effects)
    return files.RollbackResult(
        preview=preview,
        applied=current.phase == "committed",
        restored_paths=current.info().restored_paths,
        errors=current.errors,
        recovery=current.info(),
        warnings=current.warnings,
    )


def _validate_plan(mutations: tuple[WorkspaceMutation, ...]) -> None:
    for mutation in mutations:
        for item in mutation.operations:
            if item.existed_before:
                digest = hashlib.sha256(item.before_content or b"").hexdigest()
                if digest != item.before_hash:
                    raise ValueError(f"invalid rollback recovery bytes: {item.path}")


def _file_state(path: str) -> dict:
    target = Path(path)
    if target.is_symlink():
        raise OSError(f"{path}: rollback does not overwrite a substituted symlink")
    try:
        metadata = target.stat()
    except FileNotFoundError:
        return {"exists": False, "hash": "", "mode": None}
    if not stat.S_ISREG(metadata.st_mode):
        raise OSError(f"{path}: path is not a regular file")
    return {
        "exists": True,
        "hash": hashlib.sha256(target.read_bytes()).hexdigest(),
        "mode": stat.S_IMODE(metadata.st_mode),
    }


def _before_state(item: FileMutationOperation) -> dict:
    return {
        "exists": item.existed_before,
        "hash": item.before_hash if item.existed_before else "",
        "mode": item.before_mode,
    }


def _matches(actual: dict, expected: dict) -> bool:
    return (
        actual["exists"] == expected["exists"]
        and actual["hash"] == expected["hash"]
        and (not expected["exists"] or expected["mode"] is None or actual["mode"] == stat.S_IMODE(expected["mode"]))
    )


def _check_completed_paths(current: RollbackOperation, *, force: bool = False) -> int:
    expected = {}
    first_index = {}
    for index, item in enumerate(current.operations[: current.cursor]):
        expected[item.path] = _before_state(item)
        first_index.setdefault(item.path, index)
    if current.intent and current.cursor < len(current.operations):
        expected.pop(current.operations[current.cursor].path, None)
    rewind = current.cursor
    for path, state in expected.items():
        if not _matches(_file_state(path), state):
            if not force:
                raise OSError(f"{path}: a previously restored file changed; explicit --force is required")
            rewind = min(rewind, first_index[path])
    return rewind
