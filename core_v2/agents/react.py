from __future__ import annotations

from core_v2.llm import BaseLLM
from core_v2.orchestration.context import GraphContextBuilder, NodeContextPolicy, full_history_messages, static_tools
from core_v2.orchestration.graph import Edge, Graph
from core_v2.orchestration.nodes import LLMNode, RouterNode, ToolNode
from core_v2.orchestration.nodes.router_node import react_route
from core_v2.orchestration.spec import CompiledGraph
from core_v2.tools.executor import ToolExecutor


def build_react_graph(llm: BaseLLM, tool_executor: ToolExecutor) -> CompiledGraph:
    nodes = {
        "llm": LLMNode("llm", llm),
        "router": RouterNode("router", react_route(tool_node="tools")),
        "tools": ToolNode("tools", tool_executor),
    }
    graph = Graph(
        nodes=nodes,
        entry="llm",
        edges=[
            Edge("llm", "router"),
            Edge("tools", "llm"),
        ],
    )
    return CompiledGraph(
        graph=graph,
        context_builder=GraphContextBuilder(
            {
                "llm": NodeContextPolicy(
                    build_messages=full_history_messages,
                    build_tools=static_tools(tool_executor.schemas()),
                )
            }
        ),
    )
