from __future__ import annotations

from core_v2.llm import BaseLLM
from core_v2.orchestration.context import GraphContextBuilder, NodeContextPolicy, full_history_messages, static_tools
from core_v2.orchestration.graph import ConditionalRoute, Edge, Graph
from core_v2.orchestration.nodes import LLMNode, ToolNode
from core_v2.orchestration.spec import CompiledGraph
from core_v2.runtime.run import Run
from core_v2.tools.executor import ToolExecutor


def _react_route(run: Run, _current: str, _result) -> str | None:
    return "tools" if run.state.pending_tool_calls else None


def build_react_graph(llm: BaseLLM, tool_executor: ToolExecutor) -> CompiledGraph:
    nodes = {
        "llm": LLMNode("llm", llm),
        "tools": ToolNode("tools", tool_executor),
    }
    graph = Graph(
        nodes=nodes,
        entry="llm",
        conditional_routes=[
            ConditionalRoute("llm", _react_route, name="react_route"),
        ],
        edges=[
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
