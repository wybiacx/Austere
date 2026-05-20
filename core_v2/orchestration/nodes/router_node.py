from __future__ import annotations

from collections.abc import Callable

from core_v2.orchestration.node import NodeContext, NodeResult


RouteFn = Callable[[NodeContext], str | None]


class RouterNode:
    def __init__(self, id: str, route: RouteFn):
        self.id = id
        self.route = route

    async def run(self, ctx: NodeContext) -> NodeResult:
        next_node = self.route(ctx)
        return NodeResult(next_node=next_node, stop=next_node is None)


def react_route(*, tool_node: str, done_node: str | None = None) -> RouteFn:
    def route(ctx: NodeContext) -> str | None:
        if ctx.state.pending_tool_calls:
            return tool_node
        return done_node

    return route
