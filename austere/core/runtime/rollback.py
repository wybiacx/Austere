from __future__ import annotations

import hashlib
import os
import stat as stat_module
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from austere.core.persistence.rollback_operation import RollbackRecoveryInfo

from austere.core.persistence.checkpoint import FileMutationOperation, RunCheckpoint, WorkspaceMutation


@dataclass(frozen=True)
class RollbackFileChange:
    path: str
    action: str
    conflict: str = ""


@dataclass(frozen=True)
class RollbackPreview:
    checkpoint: RunCheckpoint
    changes: tuple[RollbackFileChange, ...]
    conflicts: tuple[RollbackFileChange, ...] = ()
    unknown_side_effects: tuple[str, ...] = ()

    @property
    def can_apply(self) -> bool:
        return not self.conflicts


@dataclass(frozen=True)
class RollbackResult:
    preview: RollbackPreview
    applied: bool
    restored_paths: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    recovery: RollbackRecoveryInfo | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class _PlannedOperation:
    mutation: WorkspaceMutation
    operation: FileMutationOperation


@dataclass(frozen=True)
class _RollbackPlan:
    checkpoint: RunCheckpoint
    operations: tuple[_PlannedOperation, ...]
    unknown_side_effects: tuple[str, ...] = field(default_factory=tuple)


def build_rollback_preview(
    checkpoint: RunCheckpoint,
    mutations: list[WorkspaceMutation],
    *,
    unknown_side_effects: tuple[str, ...] = (),
) -> RollbackPreview:
    plan = _build_plan(checkpoint, mutations, unknown_side_effects=unknown_side_effects)
    conflict_operations = _latest_operations_by_path(plan.operations)
    changes: list[RollbackFileChange] = []
    conflicts: list[RollbackFileChange] = []
    for planned in plan.operations:
        operation = planned.operation
        action = "delete" if not operation.existed_before else "restore"
        conflict = _operation_conflict(operation) if conflict_operations.get(operation.path) is operation else ""
        change = RollbackFileChange(path=operation.path, action=action, conflict=conflict)
        changes.append(change)
        if conflict:
            conflicts.append(change)
    return RollbackPreview(
        checkpoint=checkpoint,
        changes=tuple(changes),
        conflicts=tuple(conflicts),
        unknown_side_effects=plan.unknown_side_effects,
    )


def apply_rollback(
    checkpoint: RunCheckpoint,
    mutations: list[WorkspaceMutation],
    *,
    force: bool = False,
    unknown_side_effects: tuple[str, ...] = (),
) -> RollbackResult:
    preview = build_rollback_preview(checkpoint, mutations, unknown_side_effects=unknown_side_effects)
    if preview.conflicts and not force:
        return RollbackResult(preview=preview, applied=False)
    restored: list[str] = []
    errors: list[str] = []
    for mutation in reversed(mutations):
        for operation in reversed(mutation.operations):
            try:
                _restore_operation(operation)
                restored.append(operation.path)
            except Exception as exc:
                errors.append(f"{operation.path}: {exc}")
                return RollbackResult(
                    preview=preview,
                    applied=False,
                    restored_paths=tuple(restored),
                    errors=tuple(errors),
                )
    return RollbackResult(preview=preview, applied=True, restored_paths=tuple(restored))


def _build_plan(
    checkpoint: RunCheckpoint,
    mutations: list[WorkspaceMutation],
    *,
    unknown_side_effects: tuple[str, ...],
) -> _RollbackPlan:
    operations = tuple(
        _PlannedOperation(mutation=mutation, operation=operation)
        for mutation in mutations
        for operation in mutation.operations
    )
    return _RollbackPlan(checkpoint=checkpoint, operations=operations, unknown_side_effects=unknown_side_effects)


def _latest_operations_by_path(operations: tuple[_PlannedOperation, ...]) -> dict[str, FileMutationOperation]:
    latest: dict[str, FileMutationOperation] = {}
    for planned in operations:
        latest[planned.operation.path] = planned.operation
    return latest


def _operation_conflict(operation: FileMutationOperation) -> str:
    path = Path(operation.path)
    if not path.exists():
        if operation.after_hash:
            return "file is missing; expected the post-change file"
        return ""
    if not path.is_file():
        return "path is not a regular file"
    current = path.read_bytes()
    current_hash = _digest(current)
    if current_hash != operation.after_hash:
        return "file content changed after this checkpoint"
    return ""


def _restore_operation(operation: FileMutationOperation) -> None:
    path = Path(operation.path)
    if not operation.existed_before:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        _remove_created_dirs(operation.created_dirs)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    data = operation.before_content or b""
    tmp = path.parent / f".austere_rollback_{os.getpid()}.tmp"
    try:
        tmp.write_bytes(data)
        mode = operation.before_mode
        if mode is not None:
            os.chmod(tmp, stat_module.S_IMODE(mode))
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _remove_created_dirs(created_dirs: tuple[str, ...]) -> None:
    for directory in created_dirs:
        try:
            Path(directory).rmdir()
        except (FileNotFoundError, OSError):
            pass
