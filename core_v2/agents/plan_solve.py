from __future__ import annotations

from core_v2.agents.prompts import EXECUTE_PROMPT, PLAN_PROMPT, SUMMARY_PROMPT
from core_v2.orchestration.context import (
    GraphContextBuilder,
    NodeContextPolicy,
    all_node_text,
    latest_node_text,
    latest_user_text,
    phase_history_messages,
    static_tools,
)
from core_v2.context.memory_store import MemoryStore
from core_v2.llm import BaseLLM
from core_v2.orchestration.graph import ConditionalRoute, Edge, Graph
from core_v2.orchestration.nodes import LLMNode, ToolNode
from core_v2.orchestration.spec import CompiledGraph
from core_v2.runtime.run import Run, RunState
from core_v2.tools.executor import ToolExecutor


def _latest_step_text(run: Run, node_id: str) -> str:
    for step in reversed(run.state.steps):
        if step.node_id == node_id:
            return step.output.text or ""
    return ""


def _planner_route(run: Run, _current: str) -> str | None:
    text = _latest_step_text(run, "planner")
    if "<plan" in text:
        return "plan"
    if "<clarification>" in text:
        return "clarification"
    return None


def _executor_route(run: Run, _current: str) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if "<done" in _latest_step_text(run, "executor"):
        return "summarize"
    return "loop"


def _planner_messages(store: MemoryStore, _state: RunState, _run_id: str | None) -> list[dict]:
    return [
        {"role": "system", "content": PLAN_PROMPT},
        {"role": "user", "content": latest_user_text(store)},
    ]


def _executor_messages(store: MemoryStore, _state: RunState, run_id: str | None) -> list[dict]:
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


def _summarizer_messages(store: MemoryStore, _state: RunState, run_id: str | None) -> list[dict]:
    task = latest_user_text(store)
    plan = latest_node_text(store, "planner", run_id)
    execution = all_node_text(store, "executor", run_id)
    return [
        {"role": "system", "content": SUMMARY_PROMPT},
        {
            "role": "user",
            "content": (
                f"Original task:\n{task}\n\n"
                f"Plan:\n{plan}\n\n"
                f"Execution report:\n{execution}"
            ),
        },
    ]


def build_plan_solve_graph(llm: BaseLLM, tool_executor: ToolExecutor) -> CompiledGraph:
    nodes = {
        "planner": LLMNode("planner", llm),
        "executor": LLMNode("executor", llm),
        "executor_tools": ToolNode("executor_tools", tool_executor),
        "summarizer": LLMNode("summarizer", llm),
    }
    context_builder = GraphContextBuilder(
        {
            "planner": NodeContextPolicy(build_messages=_planner_messages),
            "executor": NodeContextPolicy(
                build_messages=_executor_messages,
                build_tools=static_tools(tool_executor.schemas()),
            ),
            "summarizer": NodeContextPolicy(build_messages=_summarizer_messages),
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
