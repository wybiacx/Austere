from __future__ import annotations

from collections.abc import Sequence

from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.context.token_counter import TiktokenCounter
from austere.core.llm import ModelRouter
from austere.core.orchestration.context import DispatchContextBuilder, NullContextBuilder
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeResult
from austere.core.orchestration.nodes import ContextGateNode, HumanNode, LLMNode, SummarizeNode, ToolNode
from austere.core.orchestration.spec import CompiledGraph
from austere.core.prompts.profiles import compact_profile, react_profile
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor


def _gate_route(_run: Run, _current: str, result) -> str:
    if result.outcome == "compact":
        return "compact"
    return "llm"


# A final LLM reply with no tool call and no visible text (e.g. a reasoning
# model that emits its whole answer into the thinking channel and returns empty
# content) is a degenerate turn: routing it to `human` pauses the run on a blank
# turn. Loop back through `gate` to let the model retry instead — bounded, so a
# persistently-empty model cannot spin forever.
_EMPTY_REPLY_RETRIES_KEY = "empty_reply_retries"
_MAX_EMPTY_REPLY_RETRIES = 2


def _llm_route(run: Run, _current: str, result: NodeResult) -> str | None:
    if run.state.pending_tool_calls:
        run.state.data.pop(_EMPTY_REPLY_RETRIES_KEY, None)
        return "tools"
    if not result.stop and not result.output_text.strip():
        retries = int(run.state.data.get(_EMPTY_REPLY_RETRIES_KEY, 0))
        if retries < _MAX_EMPTY_REPLY_RETRIES:
            run.state.data[_EMPTY_REPLY_RETRIES_KEY] = retries + 1
            return "gate"
    run.state.data.pop(_EMPTY_REPLY_RETRIES_KEY, None)
    return "human"


def _tools_route(_run: Run, _current: str, result) -> str | None:
    if result.outcome == "approval_canceled":
        return "human"
    return None


def build_react_graph(
    model_router: ModelRouter,
    tool_executor: ToolExecutor,
    *,
    llm_context: ContextBuilder | None = None,
    compact_context: ContextBuilder | None = None,
    retry_delays: Sequence[float] | None = None,
) -> CompiledGraph:
    if llm_context is None:
        llm_context = AdaptiveHistoryBuilder(
            token_budget=200000,
            prompt_profile=react_profile(),
            tools=tool_executor.llm_tools(),
            token_counter=TiktokenCounter(),
        )
    if compact_context is None:
        compact_context = AdaptiveHistoryBuilder(
            token_budget=200000,
            prompt_profile=compact_profile(),
            token_counter=TiktokenCounter(),
        )

    nodes = {
        "gate": ContextGateNode("gate"),
        "llm": LLMNode("llm", model_router, purpose="react", retry_delays=retry_delays),
        "tools": ToolNode("tools", tool_executor),
        "compact": SummarizeNode("compact", model_router, purpose="compact", retry_delays=retry_delays),
        "human": HumanNode("human"),
    }
    graph = Graph(
        nodes=nodes,
        entry="gate",
        conditional_routes=[
            ConditionalRoute("gate", _gate_route, {"llm": "llm", "compact": "compact"}, name="gate_route"),
            ConditionalRoute("llm", _llm_route, {"tools": "tools", "human": "human", "gate": "gate"}, name="llm_route"),
            ConditionalRoute("tools", _tools_route, {"human": "human"}, name="tools_route"),
        ],
        edges=[
            Edge("tools", "gate"),
            Edge("compact", "gate"),
            Edge("human", "gate"),
        ],
    )
    context_builder = DispatchContextBuilder(
        {
            "gate": llm_context,
            "llm": llm_context,
            "tools": NullContextBuilder(),
            "compact": compact_context,
            "human": NullContextBuilder(),
        }
    )
    return CompiledGraph(graph=graph, context_builder=context_builder)


def build_manual_compact_graph(
    model_router: ModelRouter,
    *,
    compact_context: ContextBuilder | None = None,
    retry_delays: Sequence[float] | None = None,
) -> CompiledGraph:
    if compact_context is None:
        compact_context = AdaptiveHistoryBuilder(
            token_budget=200000,
            prompt_profile=compact_profile(),
            token_counter=TiktokenCounter(),
        )

    graph = Graph(
        nodes={
            "compact": SummarizeNode("compact", model_router, purpose="compact", retry_delays=retry_delays),
            "human": HumanNode("human"),
        },
        entry="compact",
        edges=[Edge("compact", "human")],
    )
    context_builder = DispatchContextBuilder(
        {
            "compact": compact_context,
            "human": NullContextBuilder(),
        }
    )
    return CompiledGraph(graph=graph, context_builder=context_builder)
