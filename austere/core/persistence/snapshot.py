from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from austere.core.instructions import InstructionBundle
from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata

SNAPSHOT_SCHEMA_VERSION = 5


@dataclass(frozen=True)
class SnapshotGraph:
    name: str = ""
    version: int = 1
    metadata: GraphMetadata = field(default_factory=GraphMetadata)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", require_graph_metadata(self.metadata, owner="SnapshotGraph.metadata"))


@dataclass(frozen=True)
class RunSnapshot:
    schema_version: int
    run_id: str
    graph: SnapshotGraph = field(default_factory=SnapshotGraph)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    state: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    runtime_instructions: InstructionBundle | None = None
