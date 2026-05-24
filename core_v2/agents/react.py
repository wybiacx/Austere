from __future__ import annotations

from core_v2.llm import BaseLLM
from core_v2.context.builders.adaptive import (
    AdaptiveHistoryBuilder,
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
)
from core_v2.context.token_counter import TiktokenCounter
from core_v2.orchestration.context import DispatchContextBuilder
from core_v2.orchestration.graph import ConditionalRoute, Edge, Graph
from core_v2.orchestration.nodes import LLMNode, SummarizeNode, ToolNode
from core_v2.orchestration.spec import CompiledGraph
from core_v2.runtime.run import Run
from core_v2.tools.executor import ToolExecutor


def _needs_compact(run: Run) -> bool:
    if run.state.data.get("force_compact"):
        return True
    steps = run.state.steps
    if not steps:
        return False
    report = steps[-1].inputs.truncation_report
    return report is not None and report.overflow_tokens > 0


def _react_route(run: Run, _current: str, _result) -> str | None:
    if run.state.pending_tool_calls:
        return "tools"
    if _needs_compact(run):
        run.state.data["force_compact"] = False
        return "compact"
    return None


def build_react_graph(
    llm: BaseLLM,
    tool_executor: ToolExecutor,
    *,
    llm_context: AdaptiveHistoryBuilder | None = None,
    compact_context: AdaptiveHistoryBuilder | None = None,
) -> CompiledGraph:
    if llm_context is None:
        llm_context = AdaptiveHistoryBuilder(
            token_budget=800000,
            tools=tool_executor.schemas(),
            token_counter=TiktokenCounter(),
        )
    if compact_context is None:
        compact_context = AdaptiveHistoryBuilder(
            token_budget=1000000,
            system_prompt=COMPACT_SYSTEM_PROMPT,
            task_message=COMPACT_TASK_MESSAGE,
            token_counter=TiktokenCounter(),
        )

    nodes = {
        "llm": LLMNode("llm", llm),
        "tools": ToolNode("tools", tool_executor),
        "compact": SummarizeNode("compact", llm),
    }
    graph = Graph(
        nodes=nodes,
        entry="llm",
        conditional_routes=[
            ConditionalRoute("llm", _react_route, name="react_route"),
        ],
        edges=[
            Edge("tools", "llm"),
            Edge("compact", "llm"),
        ],
    )
    context_builder = DispatchContextBuilder({
        "llm": llm_context,
        "compact": compact_context,
    })
    return CompiledGraph(graph=graph, context_builder=context_builder)
