from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


SNAPSHOT_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class SnapshotGraph:
    name: str = ""
    version: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RunSnapshot:
    schema_version: int
    run_id: str
    graph: SnapshotGraph = field(default_factory=SnapshotGraph)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    state: dict[str, Any] = field(default_factory=dict)
    memory: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

