"""In-process rollback transactions for the built-in memory store."""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace

from austere.core.persistence.checkpoint import RunCheckpoint
from austere.core.persistence.errors import PersistenceError
from austere.core.persistence.rollback_operation import RollbackOperation, RollbackPendingError, compact_terminal
from austere.core.persistence.snapshot import RunSnapshot


class MemoryRollbackMixin:
    def _init_rollback(self) -> None:
        self._rollback_operations = {}
        self._rollback_revisions = {}
        self._rollback_locks = {}

    def _guard_memory_write(self, run_id: str) -> None:
        if self.has_pending_rollback(run_id):
            raise RollbackPendingError("rollback recovery is pending; retry or abandon before writing")
        self._rollback_revisions[run_id] = self.rollback_revision(run_id) + 1

    def has_pending_rollback(self, run_id: str) -> bool:
        operation = self._rollback_operations.get(run_id)
        return operation is not None and operation.pending

    def rollback_revision(self, run_id: str) -> int:
        return self._rollback_revisions.get(run_id, 0)

    def rollback_operation(self, run_id: str) -> RollbackOperation | None:
        return copy.deepcopy(self._rollback_operations.get(run_id))

    @contextmanager
    def rollback_lock(self, run_id: str) -> Iterator[None]:
        lock = self._rollback_locks.setdefault(run_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise RollbackPendingError("another rollback recovery is active")
        try:
            yield
        finally:
            lock.release()

    def prepare_rollback(self, operation: RollbackOperation) -> RollbackOperation:
        if operation.revision != self.rollback_revision(operation.run_id):
            raise PersistenceError("saved run changed; reload before rollback")
        existing = self.rollback_operation(operation.run_id)
        if existing is not None and existing.pending:
            raise RollbackPendingError("rollback recovery is already pending")
        operation = copy.deepcopy(replace(operation, revision=operation.revision + 1))
        snapshots = {**self._snapshots, operation.run_id: operation.original}
        operations = {**self._rollback_operations, operation.run_id: operation}
        revisions = {**self._rollback_revisions, operation.run_id: operation.revision}
        self._snapshots, self._rollback_operations, self._rollback_revisions = snapshots, operations, revisions
        return operation

    def update_rollback(self, operation: RollbackOperation) -> RollbackOperation:
        current = self._rollback_operations.get(operation.run_id)
        if current is None or current.operation_id != operation.operation_id or current.version != operation.version:
            raise PersistenceError("rollback progress changed; reload before retrying")
        operation = copy.deepcopy(replace(operation, version=operation.version + 1))
        self._rollback_operations[operation.run_id] = operation
        return operation

    def commit_rollback(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation:
        return self._finish_rollback(operation, snapshot, abandon=False)

    def abandon_rollback(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation:
        return self._finish_rollback(operation, snapshot, abandon=True)

    def save_rollback_projection(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation:
        current = self._rollback_operations.get(operation.run_id)
        if current is None or current.operation_id != operation.operation_id or current.phase != "abandoned":
            raise PersistenceError("no abandoned rollback to reconcile")
        if snapshot.run_id != operation.run_id or self._snapshots[operation.run_id] != operation.original:
            raise PersistenceError("saved run changed during abandonment; reload before continuing")
        self.save(snapshot)
        return self._rollback_operations[snapshot.run_id]

    def _finish_rollback(
        self, operation: RollbackOperation, snapshot: RunSnapshot, *, abandon: bool
    ) -> RollbackOperation:
        current = self._rollback_operations[operation.run_id]
        if not current.pending:
            return current
        if current.version != operation.version or operation.revision != self.rollback_revision(operation.run_id):
            raise PersistenceError("rollback progress or saved run changed")
        if not abandon and (operation.cursor != len(operation.operations) or operation.intent):
            raise PersistenceError("rollback file recovery is incomplete")
        run_id = operation.run_id
        checkpoints = list(self._checkpoints.get(run_id, []))
        mutations = list(self._mutations.get(run_id, []))
        result_id = ""
        if not abandon:
            checkpoints = [cp for cp in checkpoints if cp.sequence <= operation.checkpoint.sequence]
            mutation_ids = {m.mutation_id for m in operation.mutations}
            mutations = [m for m in mutations if m.mutation_id not in mutation_ids]
            sequence = max((cp.sequence for cp in checkpoints), default=0) + 1
            result_id = f"{sequence:06d}-{operation.operation_id[:8]}"
            checkpoints.append(
                RunCheckpoint(
                    checkpoint_id=result_id,
                    run_id=run_id,
                    sequence=sequence,
                    kind="rollback_result",
                    snapshot=snapshot,
                    graph_metadata=snapshot.graph.metadata,
                    created_at=snapshot.updated_at,
                )
            )
        operation = copy.deepcopy(
            replace(
                operation,
                phase="abandoned" if abandon else "committed",
                version=operation.version + 1,
                result_checkpoint_id=result_id,
                cleanup_paths=() if abandon else operation.output_paths,
                errors=(),
                intent=False,
                index_dirty=False,
                gc_pending=False,
            )
        )
        operation = compact_terminal(operation, snapshot)
        snapshots = {**self._snapshots, run_id: copy.deepcopy(snapshot)}
        all_checkpoints = {**self._checkpoints, run_id: checkpoints}
        all_mutations = {**self._mutations, run_id: mutations}
        operations = {**self._rollback_operations, run_id: operation}
        revisions = {**self._rollback_revisions, run_id: operation.revision + 1}
        self._snapshots, self._checkpoints, self._mutations = snapshots, all_checkpoints, all_mutations
        self._rollback_operations, self._rollback_revisions = operations, revisions
        return operation

    def repair_rollback_index(
        self, run_id: str, *, operation: RollbackOperation | None = None
    ) -> RollbackOperation | None:
        current = operation if operation is not None else self.rollback_operation(run_id)
        if current is not None and current.index_dirty:
            return self.update_rollback(replace(current, index_dirty=False))
        return current

    def cleanup_rollback_objects(self, run_id: str) -> None:
        pass
