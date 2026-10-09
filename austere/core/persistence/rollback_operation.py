"""Durable rollback plans; payloads contain their own recovery bytes."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol, runtime_checkable

from austere.core.persistence.checkpoint import FileMutationOperation, RunCheckpoint, WorkspaceMutation
from austere.core.persistence.codec import snapshot_from_dict, snapshot_to_dict
from austere.core.persistence.errors import PersistenceError
from austere.core.persistence.snapshot import RunSnapshot
from austere.core.persistence.store import (
    _decode_checkpoint,
    _decode_workspace_mutation,
    _encode_checkpoint,
    _encode_workspace_mutation,
)

RollbackPhase = Literal["prepared", "restoring", "committed", "abandoned"]


class RollbackPendingError(PersistenceError):
    """An explicit rollback retry or abandonment is required before writing."""


@dataclass(frozen=True)
class RollbackRecoveryInfo:
    operation_id: str
    checkpoint_id: str
    phase: RollbackPhase
    restored_paths: tuple[str, ...] = ()
    pending_paths: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def pending(self) -> bool:
        return self.phase in {"prepared", "restoring"}


@dataclass(frozen=True)
class RollbackOperation:
    operation_id: str
    checkpoint: RunCheckpoint
    original: RunSnapshot
    mutations: tuple[WorkspaceMutation, ...] = ()
    invocation_ids: tuple[str, ...] = ()
    output_paths: tuple[str, ...] = ()
    unknown_side_effects: tuple[str, ...] = ()
    restore_workspace: bool = True
    phase: RollbackPhase = "prepared"
    cursor: int = 0
    intent: bool = False
    revision: int = 0
    version: int = 0
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    cleanup_paths: tuple[str, ...] = ()
    index_dirty: bool = True
    gc_pending: bool = True
    result_checkpoint_id: str = ""
    # Exact file state accepted before a forced step, for crash recovery.
    intent_state: dict = field(default_factory=dict)
    # SQLite's persisted projection at abandonment, excluding journal/progress.
    projection_fingerprint: str = ""

    @property
    def run_id(self) -> str:
        return self.checkpoint.run_id

    @property
    def pending(self) -> bool:
        return self.phase in {"prepared", "restoring"}

    @property
    def operations(self) -> tuple[FileMutationOperation, ...]:
        if not self.restore_workspace:
            return ()
        return tuple(op for mutation in reversed(self.mutations) for op in reversed(mutation.operations))

    def info(self) -> RollbackRecoveryInfo:
        operations = self.operations
        return RollbackRecoveryInfo(
            self.operation_id,
            self.checkpoint.checkpoint_id,
            self.phase,
            tuple(op.path for op in operations[: self.cursor]),
            tuple(op.path for op in operations[self.cursor :]),
            self.errors,
            self.warnings,
        )

    def to_dict(self) -> dict:
        return {
            **self.__dict__,
            "checkpoint": _encode_checkpoint(self.checkpoint),
            "original": snapshot_to_dict(self.original),
            "mutations": [_encode_workspace_mutation(m) for m in self.mutations],
        }

    @classmethod
    def from_dict(cls, data: dict) -> RollbackOperation:
        values = dict(data)
        values["checkpoint"] = _decode_checkpoint(values["checkpoint"])
        values["original"] = snapshot_from_dict(values["original"])
        values["mutations"] = tuple(_decode_workspace_mutation(m) for m in values["mutations"])
        for key in ("invocation_ids", "output_paths", "unknown_side_effects", "errors", "warnings", "cleanup_paths"):
            values[key] = tuple(values[key])
        operation = cls(**values)
        if operation.phase not in {"prepared", "restoring", "committed", "abandoned"}:
            raise PersistenceError("invalid rollback phase")
        if not 0 <= operation.cursor <= len(operation.operations):
            raise PersistenceError("invalid rollback progress")
        return operation


@runtime_checkable
class RollbackStore(Protocol):
    def rollback_operation(self, run_id: str) -> RollbackOperation | None: ...
    def rollback_revision(self, run_id: str) -> int: ...
    def has_pending_rollback(self, run_id: str) -> bool: ...
    def prepare_rollback(self, operation: RollbackOperation) -> RollbackOperation: ...
    def update_rollback(self, operation: RollbackOperation) -> RollbackOperation: ...
    def commit_rollback(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation: ...
    def abandon_rollback(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation: ...
    def save_rollback_projection(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation: ...
    def rollback_lock(self, run_id: str) -> AbstractContextManager[None]: ...
    def repair_rollback_index(
        self, run_id: str, *, operation: RollbackOperation | None = None
    ) -> RollbackOperation | None: ...
    def cleanup_rollback_objects(self, run_id: str) -> None: ...


def compact_terminal(operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation:
    return replace(
        operation,
        original=snapshot,
        checkpoint=replace(operation.checkpoint, snapshot=snapshot),
        mutations=tuple(
            replace(m, operations=tuple(replace(item, before_content=None) for item in m.operations))
            for m in operation.mutations
        ),
    )
