from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata

if TYPE_CHECKING:
    # 仅注解用途，预防性解耦：运行时边 snapshot→instructions 会经
    # sources→resources→plan_file→store 绕回 persistence 包自身（潜在回边）。
    # 运行时导入形式当前不会炸，但那依赖两个包外事实——instructions/__init__
    # 在导入 sources 之前已绑定 InstructionBundle，且常规入口
    # （austere/__init__→api→app.runtime）总是先加载 instructions。
    # TYPE_CHECKING 化让 persistence 的可导入性不再依赖这些顺序；
    # 不变式由 tests/core/persistence/test_import_hygiene.py 钉住。
    from austere.core.instructions import InstructionBundle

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
