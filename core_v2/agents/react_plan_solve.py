from __future__ import annotations

from core_v2.agents.prompts import REACT_AUX_PLAN_PROMPT, REACT_PLAN_DECISION_PROMPT
from core_v2.orchestration.context import (
    GraphContextBuilder,
    NodeContextPolicy,
    latest_node_text,
    latest_user_text,
    static_tools,
)
from core_v2.context.memory_store import ItemKind, MemoryStore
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


def _plan_decision_route(run: Run, _current: str) -> str:
    decision = _latest_step_text(run, "plan_decider").lower()
    if "<decision>plan</decision>" in decision or "<use_plan>true</use_plan>" in decision:
        return "plan"
    return "direct"


def _react_route(run: Run, _current: str) -> str | None:
    if run.state.pending_tool_calls:
        return "tools"
    return None


def _decider_messages(store: MemoryStore, _state: RunState, _run_id: str | None) -> list[dict]:
    return [
        {"role": "system", "content": REACT_PLAN_DECISION_PROMPT},
        {"role": "user", "content": latest_user_text(store)},
    ]


def _planner_messages(store: MemoryStore, _state: RunState, _run_id: str | None) -> list[dict]:
    return [
        {"role": "system", "content": REACT_AUX_PLAN_PROMPT},
        {"role": "user", "content": latest_user_text(store)},
    ]


def _react_messages(store: MemoryStore, state: RunState, run_id: str | None) -> list[dict]:
    messages = []
    for item in store.items():
        node_id = item.metadata.get("node_id")
        if item.kind == ItemKind.MESSAGE and node_id in (None, "react"):
            messages.append(item.content)
        elif item.kind == ItemKind.TOOL_RESULT and node_id == "react_tools":
            messages.append(item.content.to_message())

    plan = latest_node_text(store, "planner", run_id)
    if not plan:
        return messages

    insert_at = 1 if messages and messages[0].get("role") == "system" else 0
    return [
        *messages[:insert_at],
        {
            "role": "system",
            "content": (
                "Auxiliary plan for the current turn. Use it as guidance, but "
                "continue to reason and verify with tools when useful.\n\n"
                f"{plan}"
            ),
        },
        *messages[insert_at:],
    ]


def build_react_plan_solve_graph(llm: BaseLLM, tool_executor: ToolExecutor) -> CompiledGraph:
    nodes = {
        "plan_decider": LLMNode("plan_decider", llm),
        "planner": LLMNode("planner", llm),
        "react": LLMNode("react", llm),
        "react_tools": ToolNode("react_tools", tool_executor),
    }
    context_builder = GraphContextBuilder(
        {
            "plan_decider": NodeContextPolicy(build_messages=_decider_messages),
            "planner": NodeContextPolicy(build_messages=_planner_messages),
            "react": NodeContextPolicy(
                build_messages=_react_messages,
                build_tools=static_tools(tool_executor.schemas()),
            ),
        }
    )
    graph = Graph(
        nodes=nodes,
        entry="plan_decider",
        conditional_routes=[
            ConditionalRoute(
                "plan_decider",
                _plan_decision_route,
                {"plan": "planner", "direct": "react"},
                name="plan_decision_route",
            ),
            ConditionalRoute(
                "react",
                _react_route,
                {"tools": "react_tools"},
                name="react_route",
            ),
        ],
        edges=[
            Edge("planner", "react"),
            Edge("react_tools", "react"),
        ],
    )
    return CompiledGraph(graph=graph, context_builder=context_builder)
