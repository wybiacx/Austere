from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core_v2.context.builders import ContextBuilder
from core_v2.orchestration.graph import Graph


@dataclass
class CompiledGraph:
    graph: Graph
    context_builder: ContextBuilder | None = None
    initial_state: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
