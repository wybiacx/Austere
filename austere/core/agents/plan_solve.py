from __future__ import annotations

from austere.core.agents.prompts import EXECUTE_PROMPT, PLAN_PROMPT, SUMMARY_PROMPT
from austere.core.context.memory_store import MemoryStore
from austere.core.llm import BaseLLM
from austere.core.orchestration.context import (
    DispatchContextBuilder,
    NullContextBuilder,
    PolicyContextBuilder,
    all_node_text,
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


def _plan_outcome(text: str) -> str:
    if "<plan" in text:
        return "plan"
    if "<clarification>" in text:
        return "clarification"
    return ""


def _executor_outcome(text: str) -> str:
    if "<done" in text:
        return "done"
    return ""


def _planner_route(_run: Run, _current: str, result: NodeResult) -> str | None:
    if result.outcome in ("plan", "clarification"):
        return result.outcome
    return None


def _executor_route(run: Run, _current: str, result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if result.outcome == "done":
        return "summarize"
    return "loop"


def _planner_messages(store: MemoryStore, _run_id: str | None) -> list[dict]:
    return [
        {"role": "system", "content": PLAN_PROMPT},
        {"role": "user", "content": latest_user_text(store)},
    ]


def _executor_messages(store: MemoryStore, run_id: str | None) -> list[dict]:
    plan = latest_node_text(store, "planner", run_id)
    return [
        {"role": "system", "content": EXECUTE_PROMPT},
        {"role": "user", "content": plan},
        *phase_history_messages(
            store,
            message_node_id="executor",
            tool_node_id="executor_tools",
            run_id=run_id,
        ),
    ]


def _summarizer_messages(store: MemoryStore, run_id: str | None) -> list[dict]:
    task = latest_user_text(store)
    plan = latest_node_text(store, "planner", run_id)
    execution = all_node_text(store, "executor", run_id)
    return [
        {"role": "system", "content": SUMMARY_PROMPT},
        {
            "role": "user",
            "content": (f"Original task:\n{task}\n\nPlan:\n{plan}\n\nExecution report:\n{execution}"),
        },
    ]


def build_plan_solve_graph(llm: BaseLLM, tool_executor: ToolExecutor) -> CompiledGraph:
    nodes = {
        "planner": LLMNode("planner", llm, outcome_extractor=_plan_outcome),
        "executor": LLMNode("executor", llm, outcome_extractor=_executor_outcome),
        "executor_tools": ToolNode("executor_tools", tool_executor),
        "summarizer": LLMNode("summarizer", llm),
    }
    context_builder = DispatchContextBuilder(
        {
            "planner": PolicyContextBuilder(build_messages=_planner_messages),
            "executor": PolicyContextBuilder(
                build_messages=_executor_messages,
                build_tools=static_tools(tool_executor.schemas()),
            ),
            "executor_tools": NullContextBuilder(),
            "summarizer": PolicyContextBuilder(build_messages=_summarizer_messages),
        }
    )
    graph = Graph(
        nodes=nodes,
        entry="planner",
        conditional_routes=[
            ConditionalRoute(
                "planner",
                _planner_route,
                {"plan": "executor", "clarification": None},
                name="planner_route",
            ),
            ConditionalRoute(
                "executor",
                _executor_route,
                {"tools": "executor_tools", "summarize": "summarizer", "loop": "executor"},
                name="executor_route",
            ),
        ],
        edges=[
            Edge("executor_tools", "executor"),
        ],
    )
    return CompiledGraph(graph=graph, context_builder=context_builder)
