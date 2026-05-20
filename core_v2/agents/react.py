from __future__ import annotations

from core_v2.llm import BaseLLM
from core_v2.orchestration.graph import Edge, Graph
from core_v2.orchestration.nodes import LLMNode, RouterNode, ToolNode
from core_v2.orchestration.nodes.router_node import react_route
from core_v2.tools.executor import ToolExecutor


def build_react_graph(llm: BaseLLM, tool_executor: ToolExecutor) -> Graph:
    nodes = {
        "llm": LLMNode("llm", llm, tool_executor),
        "router": RouterNode("router", react_route(tool_node="tools")),
        "tools": ToolNode("tools", tool_executor),
    }
    return Graph(
        nodes=nodes,
        entry="llm",
        edges=[
            Edge("llm", "router"),
            Edge("tools", "llm"),
        ],
    )
