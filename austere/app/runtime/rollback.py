"""Rollback service: prepare, recover and commit user rollbacks without discarding
recovery evidence, plus the side-effect accounting a rollback preview reports.

Replacing the live run after a commit or an abandon is RunLifecycle's job
(adopt_snapshot / after_rollback); this service decides when.
"""

from __future__ import annotations

import hashlib
import logging
import stat
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from austere.app.runtime.persistence import PersistenceService
from austere.app.runtime.recovery import JournalRecovery
from austere.app.runtime.run_keys import flush_abandon_notices, stash_abandon_notice
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.app.runtime.workspace import WorkspaceService
from austere.core.persistence import (
    SUBAGENT_URI_PREFIX,
    RunCheckpoint,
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
from austere.core.tools.contracts.result import FilesystemEffectKind
from austere.core.tools.flow.journal import NullToolInvocationJournal, ToolInvocationStatus
from austere.core.tools.implementations.reminder.registry import invalidate_reminders
from austere.core.tools.providers import RiskLevel

if TYPE_CHECKING:
    from austere.app.runtime.lifecycle import RunLifecycle

logger = logging.getLogger(__name__)

_PRE_START_TOOL_STATUSES = frozenset(
    {
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.APPROVAL_REQUIRED,
        ToolInvocationStatus.APPROVED,
    }
)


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


class RollbackService:
    def __init__(
        self,
        slot: RunSlot,
        resources: RuntimeResources,
        workspace: WorkspaceService,
        persistence: PersistenceService,
        recovery: JournalRecovery,
    ) -> None:
        self._slot = slot
        self._resources = resources
        self._workspace = workspace
        self._persistence = persistence
        self._recovery = recovery
        self._lifecycle_ref: RunLifecycle | None = None
        # Set when a commit or abandon may have landed but the live run could
        # not be brought in line with it; every write is refused until reload.
        self.reload_required = False

    def attach_lifecycle(self, lifecycle: RunLifecycle) -> None:
        self._lifecycle_ref = lifecycle

    @property
    def _lifecycle(self) -> RunLifecycle:
        assert self._lifecycle_ref is not None, "RollbackService used before attach_lifecycle()"
        return self._lifecycle_ref

    def operation(self) -> RollbackOperation | None:
        if not isinstance(self._resources.run_store, RollbackStore):
            return None
        return self._resources.run_store.rollback_operation(self._slot.run.id)

    def require_resolved(self) -> None:
        pending = isinstance(
            self._resources.run_store, RollbackStore
        ) and self._resources.run_store.has_pending_rollback(self._slot.run.id)
        if pending or self.reload_required:
            raise RollbackPendingError(
                "rollback recovery requires /rollback --retry or /rollback --abandon (reload if already committed)"
            )

    def _supported_store(self) -> RollbackStore:
        store = self._resources.run_store
        if not isinstance(store, RollbackStore):
            raise RollbackPendingError("run store does not support atomic rollback recovery")
        if isinstance(store, SQLiteRunStore):
            journal = self._resources.tool_journal
            if not isinstance(journal, SQLiteToolInvocationJournal) or journal.store.db_path != store.db_path:
                raise RollbackPendingError("rollback requires the run store's SQLite journal")
        elif not isinstance(store, MemoryRollbackMixin) or not isinstance(
            self._resources.tool_journal, NullToolInvocationJournal
        ):
            raise RollbackPendingError("store/journal combination does not support atomic rollback")
        return store

    def start(self, checkpoint_id: str, *, restore_workspace: bool = True, force: bool = False) -> files.RollbackResult:
        store = self._supported_store()
        with store.rollback_lock(self._slot.run.id):
            self.require_resolved()
            previous = self.operation()
            if previous is not None and not previous.pending:
                previous = self.cleanup(previous)
                if previous.cleanup_paths or previous.index_dirty or previous.gc_pending:
                    raise RollbackPendingError("previous rollback cleanup is incomplete; use /rollback --retry")
            revision = store.rollback_revision(self._slot.run.id)
            checkpoint = store.load_run_checkpoint(self._slot.run.id, checkpoint_id)
            mutations = tuple(
                store.list_workspace_mutations(self._slot.run.id, after_sequence=checkpoint.sequence, strict=True)
            )
            _validate_plan(mutations)
            unknown = tuple(self.unknown_side_effects_after(checkpoint))
            preview = files.build_rollback_preview(checkpoint, list(mutations), unknown_side_effects=unknown)
            if restore_workspace and preview.conflicts and not force:
                return files.RollbackResult(preview=preview, applied=False)
            records = [
                r
                for r in self._resources.tool_journal.records_for_run(self._slot.run.id)
                if r.created_at > checkpoint.created_at
            ]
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
            if self._resources.tool_output_store is not None:
                root = self._resources.tool_output_store.output_dir(self._slot.run.id).resolve(strict=False)
                paths = [str(p) for p in paths if p and Path(p).resolve(strict=False).parent == root]
            else:
                paths = []
            current = RollbackOperation(
                operation_id=uuid.uuid4().hex,
                checkpoint=checkpoint,
                original=self._persistence.snapshot(),
                mutations=mutations,
                invocation_ids=tuple(r.invocation_id for r in records),
                output_paths=tuple(dict.fromkeys(paths)),
                unknown_side_effects=unknown,
                restore_workspace=restore_workspace,
                revision=revision,
            )
            current = store.prepare_rollback(current)
            return self._execute(current, force=force)

    def retry(self, *, force: bool = False) -> files.RollbackResult:
        store = self._supported_store()
        with store.rollback_lock(self._slot.run.id):
            current = self.operation()
            if current is None:
                raise RollbackPendingError("no rollback operation to retry")
            if self.reload_required:
                raise RollbackPendingError("rollback already committed; reload the run before retrying cleanup")
            if not current.pending:
                return _result(self.cleanup(current))
            return self._execute(current, force=force)

    def _execute(self, current: RollbackOperation, *, force: bool) -> files.RollbackResult:
        store = self._resources.run_store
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
                    current = store.update_rollback(
                        replace(current, phase="restoring", intent=True, intent_state=state)
                    )
                    files.restore_operation(item)
                else:
                    files.remove_created_dirs(item.created_dirs)
                current = store.update_rollback(replace(current, cursor=index + 1, intent=False, intent_state={}))
            _check_completed_paths(current)
            snapshot = self._candidate_snapshot(current)
            commit_attempted = True
            current = store.commit_rollback(current, snapshot)
            committed = True
            self._install(snapshot, current, rolled_back=True)
            return _result(self.cleanup(current))
        except Exception as exc:
            # A commit can succeed even if its caller loses the acknowledgement.
            # The durable operation is authoritative; never repeat file effects.
            try:
                saved = self.operation()
            except Exception as read_error:
                if commit_attempted:
                    self.reload_required = True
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
                self.reload_required = True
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

    def abandon(self) -> RollbackRecoveryInfo:
        store = self._supported_store()
        with store.rollback_lock(self._slot.run.id):
            current = self.operation()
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
            stash_abandon_notice(candidate.state, text)
            flush_abandon_notices(candidate)
            instructions = self._workspace.resolve() if self._workspace.owns_instructions else None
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
                self._install(snapshot, current, rolled_back=False)
                self.reload_required = True
                self._recovery.reconcile_after_load()
                flush_abandon_notices(self._slot.run)
                # Index maintenance remains post-commit cleanup. Its failure must
                # not turn a successful journal recovery into an unusable run.
                reconciled = snapshot_run(
                    self._slot.run,
                    graph_name=snapshot.graph.name,
                    graph_version=snapshot.graph.version,
                    graph_metadata=snapshot.graph.metadata,
                    runtime_instructions=snapshot.runtime_instructions,
                    created_at=snapshot.created_at,
                )
                current = store.save_rollback_projection(current, reconciled)
                self.reload_required = False
            except Exception as exc:
                try:
                    saved = self.operation()
                except Exception:
                    saved = None
                if saved is None or not saved.pending:
                    self.reload_required = True
                    raise PersistenceError(
                        "rollback abandonment may be committed; reload the run before continuing"
                    ) from exc
                raise
            return self.cleanup(current).info()

    def _candidate_snapshot(self, current: RollbackOperation) -> RunSnapshot:
        candidate = restore_run(current.checkpoint.snapshot)
        invalidate_reminders(candidate.state.data, reason="rollback")
        instructions = self._workspace.resolve() if self._workspace.owns_instructions else None
        return snapshot_run(
            candidate,
            graph_name=current.checkpoint.snapshot.graph.name,
            graph_version=current.checkpoint.snapshot.graph.version,
            graph_metadata=current.checkpoint.snapshot.graph.metadata,
            runtime_instructions=instructions,
            created_at=current.checkpoint.snapshot.created_at,
            updated_at=time.time(),
        )

    def _install(self, snapshot: RunSnapshot, current: RollbackOperation, *, rolled_back: bool) -> None:
        self._lifecycle.adopt_snapshot(snapshot)
        self.reload_required = False
        if rolled_back:
            self._lifecycle.after_rollback(current.result_checkpoint_id)

    def cleanup(self, current: RollbackOperation) -> RollbackOperation:
        if current.pending:
            return current
        paths = []
        warnings = []
        for path in current.cleanup_paths:
            try:
                if self._resources.tool_output_store is not None:
                    self._resources.tool_output_store.delete_output_path(current.run_id, path)
            except Exception as exc:
                paths.append(path)
                warnings.append(f"output cleanup pending: {path}: {exc}")
        index_dirty = current.index_dirty
        gc_pending = current.gc_pending
        if index_dirty:
            try:
                repaired = self._resources.run_store.repair_rollback_index(current.run_id, operation=current)
                if repaired is not None:
                    current = repaired
                    index_dirty = current.index_dirty
            except Exception as exc:
                warnings.append(f"rollback index repair pending: {exc}")
        if gc_pending:
            try:
                self._resources.run_store.cleanup_rollback_objects(current.run_id)
                gc_pending = False
            except Exception as exc:
                warnings.append(f"rollback object cleanup pending: {exc}")
        updated = replace(
            current,
            cleanup_paths=tuple(paths),
            index_dirty=index_dirty,
            gc_pending=gc_pending,
            warnings=tuple(warnings),
        )
        if updated != current:
            try:
                return self._resources.run_store.update_rollback(updated)
            except Exception as exc:
                return replace(updated, warnings=(*updated.warnings, f"rollback cleanup progress was not saved: {exc}"))
        return current

    def preview(self, checkpoint_id: str) -> files.RollbackPreview:
        self._supported_store()
        checkpoint = self._resources.run_store.load_run_checkpoint(self._slot.run.id, checkpoint_id)
        mutations = self._resources.run_store.list_workspace_mutations(
            self._slot.run.id, after_sequence=checkpoint.sequence, strict=True
        )
        return files.build_rollback_preview(
            checkpoint,
            mutations,
            unknown_side_effects=tuple(self.unknown_side_effects_after(checkpoint)),
        )

    def recovery_info(self) -> RollbackRecoveryInfo | None:
        current = self.operation()
        return current.info() if current is not None else None

    def prune_tool_outputs_after(self, run_id: str, *, created_after: float) -> None:
        if self._resources.tool_output_store is None:
            return
        try:
            records = self._resources.tool_journal.records_for_run(run_id)
        except Exception as exc:
            logger.warning("Failed to inspect tool journal while pruning tool outputs for run %s: %s", run_id, exc)
            return
        for record in records:
            if record.created_at <= created_after or record.result is None:
                continue
            outputs = []
            persisted = record.result.output.persisted
            if persisted is not None and not (
                isinstance(persisted.uri, str) and persisted.uri.startswith(SUBAGENT_URI_PREFIX)
            ):
                # Explore answers deliberately outlive rollback, unlike execution logs.
                outputs.append(persisted.path)
            diff = record.result.display_metadata.get("diff_output")
            saved_diff = diff.get("persisted") if isinstance(diff, dict) else None
            if isinstance(saved_diff, dict):
                outputs.append(saved_diff.get("path"))
            for full_output_path in outputs:
                if not isinstance(full_output_path, str) or not full_output_path:
                    continue
                try:
                    self._resources.tool_output_store.delete_output_path(run_id, full_output_path)
                except Exception as exc:
                    logger.warning(
                        "Failed to prune tool output %r for run %s during rollback: %s",
                        full_output_path,
                        run_id,
                        exc,
                    )

    def unknown_side_effects_after(self, checkpoint: RunCheckpoint) -> list[str]:
        records = self._resources.tool_journal.records_for_run(checkpoint.run_id)
        tracked_filesystem_invocations = self._tracked_filesystem_invocation_ids_after(checkpoint)
        unknown: list[str] = []
        for record in records:
            if record.created_at <= checkpoint.created_at:
                continue
            if record.status in _PRE_START_TOOL_STATUSES:
                continue
            if record.tool_name in {"write_file", "update_file"} and record.provider == "first_party":
                effect = record.result.filesystem_effect if record.result is not None else None
                if effect is not None and effect.kind == FilesystemEffectKind.TRACKING_FAILED:
                    unknown.append(record.tool_name)
                    continue
                if (
                    (
                        effect is not None
                        and effect.kind
                        in {
                            FilesystemEffectKind.TRACKED,
                            FilesystemEffectKind.MEMORY_MUTATION,
                            FilesystemEffectKind.NO_CHANGE,
                        }
                    )
                    or record.invocation_id in tracked_filesystem_invocations
                    or record.status in {ToolInvocationStatus.DENIED, ToolInvocationStatus.CANCELED}
                ):
                    continue
                unknown.append(record.tool_name)
                continue
            if record.risk in {
                RiskLevel.MANAGES_PROCESS,
                RiskLevel.RUNS_CODE,
                RiskLevel.NETWORK,
                RiskLevel.DANGEROUS,
            }:
                unknown.append(record.tool_name)
                continue
            if record.risk == RiskLevel.WRITES_FS and record.provider != "first_party":
                unknown.append(record.tool_name)
        return sorted(set(unknown))

    def _tracked_filesystem_invocation_ids_after(self, checkpoint: RunCheckpoint) -> set[str]:
        mutations = self._resources.run_store.list_workspace_mutations(
            checkpoint.run_id, after_sequence=checkpoint.sequence
        )
        return {
            mutation.invocation_id
            for mutation in mutations
            if mutation.tool_name in {"write_file", "update_file"} and mutation.invocation_id
        }
