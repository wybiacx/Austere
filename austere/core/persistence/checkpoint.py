from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal, Protocol

from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata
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
    graph_metadata: GraphMetadata = field(default_factory=GraphMetadata)
    summary: str = ""
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "graph_metadata",
            require_graph_metadata(self.graph_metadata, owner="RunCheckpoint.graph_metadata"),
        )


@dataclass(frozen=True)
class RunCheckpointRecord:
    checkpoint_id: str
    run_id: str
    sequence: int
    kind: CheckpointKind
    graph_metadata: GraphMetadata = field(default_factory=GraphMetadata)
    summary: str = ""
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "graph_metadata",
            require_graph_metadata(self.graph_metadata, owner="RunCheckpointRecord.graph_metadata"),
        )

    @classmethod
    def from_checkpoint(cls, checkpoint: RunCheckpoint) -> RunCheckpointRecord:
        return cls(
            checkpoint_id=checkpoint.checkpoint_id,
            run_id=checkpoint.run_id,
            sequence=checkpoint.sequence,
            kind=checkpoint.kind,
            graph_metadata=checkpoint.graph_metadata,
            summary=checkpoint.summary,
            created_at=checkpoint.created_at,
        )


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
