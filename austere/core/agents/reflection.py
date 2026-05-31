from __future__ import annotations

from austere.core.agents.prompts import CRITIC_PROMPT, GENERATOR_PROMPT, IMPROVER_PROMPT
from austere.core.context.memory_store import MemoryStore
from austere.core.llm import BaseLLM
from austere.core.orchestration.context import (
    DispatchContextBuilder,
    NullContextBuilder,
    PolicyContextBuilder,
    latest_any_node_text,
    latest_node_text,
    latest_user_text,
    phase_history_messages,
    static_tools,
)
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeResult
from austere.core.orchestration.nodes import LLMNode, ToolNode
from austere.core.orchestration.spec import CompiledGraph
from austere.core.runtime.run import Run
from austere.core.tools.executor import ToolExecutor


def _done_outcome(text: str) -> str:
    return "done" if "<done" in text else ""


def _generator_route(run: Run, _current: str, result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if result.outcome == "done":
        if int(run.state.data.get("reflection_rounds", 0)) > 0:
            return "critic"
        return "end"
    return "loop"


def _completed_improver_rounds(run: Run) -> int:
    return sum(1 for step in run.state.steps if step.node_id == "improver" and step.output.outcome == "done")


def _improver_route(run: Run, _current: str, result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if result.outcome != "done":
        return "loop"
    completed = _completed_improver_rounds(run)
    if completed < int(run.state.data.get("reflection_rounds", 0)):
        return "critic"
    return "end"


def _current_answer(store: MemoryStore, run_id: str | None) -> str:
    return latest_any_node_text(store, ["generator", "improver"], run_id)


def _generator_messages(store: MemoryStore, run_id: str | None) -> list[dict]:
    return [
        {"role": "system", "content": GENERATOR_PROMPT},
        {"role": "user", "content": latest_user_text(store)},
        *phase_history_messages(
            store,
            message_node_id="generator",
            tool_node_id="generator_tools",
            run_id=run_id,
        ),
    ]


def _critic_messages(store: MemoryStore, run_id: str | None) -> list[dict]:
    return [
        {"role": "system", "content": CRITIC_PROMPT},
        {"role": "user", "content": _current_answer(store, run_id)},
    ]


def _improver_messages(store: MemoryStore, run_id: str | None) -> list[dict]:
    answer = _current_answer(store, run_id)
    critique = latest_node_text(store, "critic", run_id)
    return [
        {"role": "system", "content": IMPROVER_PROMPT},
        {"role": "user", "content": f"{answer}\n\n{critique}\n\n"},
        *phase_history_messages(
            store,
            message_node_id="improver",
            tool_node_id="improver_tools",
            after_latest_node_id="critic",
            run_id=run_id,
        ),
    ]


def build_reflection_graph(
    llm: BaseLLM,
    tool_executor: ToolExecutor,
    *,
    reflection_rounds: int = 2,
) -> CompiledGraph:
    nodes = {
        "generator": LLMNode("generator", llm, outcome_extractor=_done_outcome),
        "generator_tools": ToolNode("generator_tools", tool_executor),
        "critic": LLMNode("critic", llm),
        "improver": LLMNode("improver", llm, outcome_extractor=_done_outcome),
        "improver_tools": ToolNode("improver_tools", tool_executor),
    }
    context_builder = DispatchContextBuilder(
        {
            "generator": PolicyContextBuilder(
                build_messages=_generator_messages,
                build_tools=static_tools(tool_executor.schemas()),
            ),
            "generator_tools": NullContextBuilder(),
            "critic": PolicyContextBuilder(build_messages=_critic_messages),
            "improver": PolicyContextBuilder(
                build_messages=_improver_messages,
                build_tools=static_tools(tool_executor.schemas()),
            ),
            "improver_tools": NullContextBuilder(),
        }
    )
    graph = Graph(
        nodes=nodes,
        entry="generator",
        conditional_routes=[
            ConditionalRoute(
                "generator",
                _generator_route,
                {"tools": "generator_tools", "critic": "critic", "end": None, "loop": "generator"},
                name="generator_route",
            ),
            ConditionalRoute(
                "improver",
                _improver_route,
                {"tools": "improver_tools", "critic": "critic", "end": None, "loop": "improver"},
                name="improver_route",
            ),
        ],
        edges=[
            Edge("generator_tools", "generator"),
            Edge("critic", "improver"),
            Edge("improver_tools", "improver"),
        ],
    )
    return CompiledGraph(
        graph=graph,
        context_builder=context_builder,
        initial_state={"reflection_rounds": reflection_rounds},
    )
