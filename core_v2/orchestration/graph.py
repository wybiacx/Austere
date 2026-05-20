from __future__ import annotations

from dataclasses import dataclass, field

from core_v2.orchestration.node import Node

@dataclass
class Edge:
    source: str
    target: str
    condition: str | None = None

@dataclass
class Graph:
    nodes: dict[str, Node]
    entry: str
    edges: list[Edge] = field(default_factory=list)

    def get_node(self, node_id: str) -> Node:
        try:
            return self.nodes[node_id]
        except KeyError as exc:
            raise KeyError(f"unknown graph node: {node_id}") from exc

    def default_next(self, node_id: str) -> str | None:
        for edge in self.edges:
            if edge.source == node_id and edge.condition is None:
                return edge.target
        return None
