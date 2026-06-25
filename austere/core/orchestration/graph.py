from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata
from austere.core.orchestration.node import Node, NodeResult

RouteFn = Callable[[Any, str, NodeResult], str | None]


@dataclass
class Edge:
    source: str
    target: str | None


@dataclass
class ConditionalRoute:
    source: str
    route: RouteFn
    path_map: dict[str, str | None] = field(default_factory=dict)
    name: str = ""

    def resolve(self, run: Any, current: str, result: NodeResult) -> tuple[bool, str | None]:
        key = self.route(run, current, result)
        if key is None:
            return False, None
        if not self.path_map:
            return True, key
        try:
            return True, self.path_map[key]
        except KeyError as exc:
            route_name = self.name or self.source
            raise KeyError(f"route {route_name!r} returned unknown path {key!r}") from exc


@dataclass
class Graph:
    nodes: dict[str, Node]
    entry: str
    edges: list[Edge] = field(default_factory=list)
    conditional_routes: list[ConditionalRoute] = field(default_factory=list)
    metadata: GraphMetadata = field(default_factory=GraphMetadata)

    def __post_init__(self) -> None:
        self.metadata = require_graph_metadata(self.metadata, owner="Graph.metadata")

    def get_node(self, node_id: str) -> Node:
        try:
            return self.nodes[node_id]
        except KeyError as exc:
            raise KeyError(f"unknown graph node: {node_id}") from exc

    def default_next(self, node_id: str) -> str | None:
        for edge in self.edges:
            if edge.source == node_id:
                return edge.target
        return None
