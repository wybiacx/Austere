from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from austere.core.persistence.snapshot import RunSnapshot

CheckpointKind = Literal["turn_start", "node_boundary", "manual_save", "rollback_result"]
WorkspaceOperationType = Literal["create", "overwrite", "update"]


@dataclass(frozen=True)
class RunCheckpoint:
    checkpoint_id: str
    run_id: str
    sequence: int
    kind: CheckpointKind
    snapshot: RunSnapshot
    graph_metadata: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    created_at: float = field(default_factory=time.time)


@dataclass(frozen=True)
class FileMutationOperation:
    path: str
    operation_type: WorkspaceOperationType
    existed_before: bool
    before_hash: str
    after_hash: str
    before_content: bytes | None = None
    before_mode: int | None = None
    after_mode: int | None = None
    encoding: str = "utf-8"
    created_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkspaceMutation:
    mutation_id: str
    run_id: str
    checkpoint_id: str
    step_id: str
    invocation_id: str
    tool_name: str
    operations: tuple[FileMutationOperation, ...]
    created_at: float = field(default_factory=time.time)


class WorkspaceMutationRecorder(Protocol):
    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None: ...
