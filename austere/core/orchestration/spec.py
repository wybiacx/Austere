from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.context.builders import ContextBuilder
from austere.core.orchestration.graph import Graph


@dataclass
class CompiledGraph:
    graph: Graph
    context_builder: ContextBuilder | None = None
    initial_state: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
