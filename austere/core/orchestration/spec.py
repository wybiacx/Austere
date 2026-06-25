from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.context.builders import ContextBuilder
from austere.core.orchestration.graph import Graph
from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata


@dataclass
class CompiledGraph:
    graph: Graph
    context_builder: ContextBuilder | None = None
    initial_state: dict[str, Any] = field(default_factory=dict)
    metadata: GraphMetadata = field(default_factory=GraphMetadata)

    def __post_init__(self) -> None:
        self.metadata = require_graph_metadata(self.metadata, owner="CompiledGraph.metadata")
