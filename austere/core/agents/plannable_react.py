from __future__ import annotations

from typing import Any

from austere.core.agents.react import build_react_graph
from austere.core.context.builders import ContextBuilder
from austere.core.context.memory_store import ItemKind, MemoryStore
from austere.core.context.token_counter import TiktokenCounter
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm import BaseLLM
from austere.core.orchestration.context import DispatchContextBuilder, NullContextBuilder
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeResult
from austere.core.orchestration.nodes import PlanClarifyNode, PlanDraftNode, PlanReviewNode, PlanToolNode
from austere.core.orchestration.nodes.plan_node import PlanClarificationCallback, PlanReviewCallback
from austere.core.orchestration.spec import CompiledGraph
from austere.core.runtime.run import Run
from austere.core.tools.executor import ApprovalCallback, ToolExecutor
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.policy import PolicyDecision, PolicyResult, PolicySet
from austere.core.tools.providers.base import RiskLevel, ToolDefinition, ToolProvider
from austere.core.tools.result import ToolResult

PLAN_SYSTEM_PROMPT = """\
You are Austere's planner sub-agent.

Your job is to produce a concise, executable Markdown plan for the user's task.
You are in planning mode only: inspect read-only context when useful, but do not
perform the actual implementation or make state changes.

Rules:
- Keep the plan specific enough that the execution agent can follow it.
- Incorporate review feedback from the user.
- If you use tools, use them only to inspect or verify facts needed for the plan.
- Do not claim that implementation, tests, writes, or external actions have been done.
- Before drafting, use safe/read-only tools to resolve facts that are discoverable
  from the repository, system, or available context.
- Ask Socratic clarification questions only for necessary information that the
  user must decide, such as intent, constraints, priorities, risk tolerance, or
  acceptance criteria. Do not ask the user to confirm facts you can inspect.
- Ask at most 3 clarification questions per round. Make each question open but
  specific, and include why the answer changes the plan.
- If you can proceed with explicit assumptions, produce a draft plan and state
  those assumptions in the plan instead of blocking for clarification.
- When you do not call tools, output only one JSON object in this exact shape:

Clarify:
{"decision":"clarify","questions":[{"id":"q1","question":"...","why":"..."}],"plan":""}

Draft:
{"decision":"draft","questions":[],"plan":"Markdown plan..."}
"""

_PLAN_ALLOWED_RISKS = frozenset({RiskLevel.SAFE, RiskLevel.READS_FS})


class ReadOnlyPlanningProvider(ToolProvider):
    """Non-owning read-only view over the runtime's provider.

    Lifecycle stays with the wrapped provider owner (`AgentRuntimeV2`), so this
    wrapper intentionally does not expose `close()`.
    """

    def __init__(self, provider: ToolProvider):
        self.provider = provider

    def list(self) -> list[ToolDefinition]:
        return [definition for definition in self.provider.list() if definition.risk in _PLAN_ALLOWED_RISKS]

    def schemas(self) -> list[dict[str, Any]]:
        return [definition.to_openai_schema() for definition in self.list()]

    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        allowed = {definition.name for definition in self.list()}
        if name not in allowed:
            return ToolResult(
                status="denied",
                text=(
                    f"Planner may only use read-only tools. Tool '{name}' is not available "
                    "during planning mode."
                ),
                metadata={"planner_read_only": True},
            )
        return await self.provider.invoke(name, arguments)


class PlanningToolExecutor(ToolExecutor):
    def __init__(
        self,
        provider: ReadOnlyPlanningProvider,
        *,
        policy: PolicySet,
        approval_callback: ApprovalCallback | None,
    ):
        super().__init__(provider, policy=policy, approval_callback=approval_callback)
        self._base_provider = provider.provider

    def evaluate_policy(self, invocation: ToolInvocation) -> PolicyResult:
        definition = self._base_definition(invocation.tool_name)
        if definition is None or definition.risk not in _PLAN_ALLOWED_RISKS:
            return PolicyResult(
                decision=PolicyDecision.DENY,
                reason="Planner may only use safe or read-only tools.",
                rule_name="planner_read_only_tools",
                metadata={"planner_read_only": True},
            )
        return super().evaluate_policy(invocation)

    def _base_definition(self, name: str) -> ToolDefinition | None:
        for definition in self._base_provider.list():
            if definition.name == name:
                return definition
        return None


class ReactPlanFilterContextBuilder(ContextBuilder):
    def __init__(self, wrapped: ContextBuilder):
        self.wrapped = wrapped

    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        return await self.wrapped.build(_react_filtered_store(store), node_id=node_id, run_id=run_id)


class PlanDraftContextBuilder(ContextBuilder):
    def __init__(
        self,
        prior_context: ContextBuilder,
        plan_executor: PlanningToolExecutor,
        *,
        token_counter: TiktokenCounter | None = None,
    ):
        self.prior_context = prior_context
        self.plan_executor = plan_executor
        self.token_counter = token_counter

    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        items = list(store.items())
        start = _latest_plan_request_index(items, run_id)
        messages: list[dict[str, Any]] = [{"role": "system", "content": PLAN_SYSTEM_PROMPT}]
        if start is None:
            tools = self.plan_executor.schemas()
            return _plan_context_window(messages, tools, self.token_counter)

        prior = _previous_context_store(items[:start], run_id)
        prior_window = await self.prior_context.build(prior, node_id="llm", run_id=run_id)
        messages.extend(_without_system_messages(prior_window.messages))
        messages.extend(_plan_loop_messages(items[start:], run_id))
        tools = self.plan_executor.schemas()
        return _plan_context_window(messages, tools, self.token_counter)


def _plan_draft_route(run: Run, _current: str, _result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if _result.outcome == "clarify":
        return "clarify"
    if _result.outcome == "retry":
        return "retry"
    return "review"


def _plan_review_route(_run: Run, _current: str, result: NodeResult) -> str | None:
    if result.outcome == "approved":
        return "react"
    if result.outcome == "revise":
        return "draft"
    return None


def _matches_run(item_run_id: str | None, run_id: str | None) -> bool:
    return run_id is None or item_run_id == run_id


def _matches_context_run(item_run_id: str | None, run_id: str | None) -> bool:
    return run_id is None or item_run_id is None or item_run_id == run_id


def _latest_plan_request_index(items: list, run_id: str | None) -> int | None:
    start: int | None = None
    for index, item in enumerate(items):
        if item.kind != ItemKind.MESSAGE:
            continue
        if item.metadata.get("node_id") != "plan_request":
            continue
        if not _matches_run(item.metadata.get("run_id"), run_id):
            continue
        start = index
    return start


def _plan_loop_messages(items: list, run_id: str | None) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in items:
        node_id = item.metadata.get("node_id")
        if not _matches_run(item.metadata.get("run_id"), run_id):
            continue
        if item.kind == ItemKind.MESSAGE and node_id in {"plan_request", "plan_draft", "plan_clarify", "plan_review"}:
            messages.append(item.content)
        elif item.kind == ItemKind.TOOL_RESULT and node_id == "plan_tools":
            messages.append(item.content.to_message())
    return messages


def _previous_context_store(items: list, run_id: str | None) -> MemoryStore:
    store = MemoryStore()
    for item in items:
        if not _matches_context_run(item.metadata.get("run_id"), run_id):
            continue
        if _is_plan_internal_item(item):
            continue
        store.append(item)
    return store


def _without_system_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [message for message in messages if message.get("role") != "system"]


def _plan_context_window(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    token_counter: TiktokenCounter | None,
) -> ContextWindow:
    tokens = token_counter.count(messages, tools) if token_counter else 0
    return ContextWindow(
        messages=messages,
        tools=tools,
        estimated_tokens=tokens,
        truncation_report=TruncationReport(
            original_tokens=tokens,
            final_tokens=tokens,
            overflow_tokens=0,
            strategy="plan",
        ),
    )


def _react_filtered_store(store: MemoryStore) -> MemoryStore:
    filtered = MemoryStore()
    for item in store.items():
        if _is_plan_internal_item(item):
            continue
        filtered.append(item)
    return filtered


def _is_plan_internal_item(item) -> bool:
    if item.metadata.get("react_context"):
        return False
    return bool(item.metadata.get("plan_internal"))


def build_plannable_react_graph(
    llm: BaseLLM,
    tool_executor: ToolExecutor,
    *,
    plan_clarification_callback: PlanClarificationCallback | None = None,
    plan_review_callback: PlanReviewCallback | None = None,
    llm_context=None,
    compact_context=None,
) -> CompiledGraph:
    react = build_react_graph(
        llm,
        tool_executor,
        llm_context=llm_context,
        compact_context=compact_context,
    )
    plan_provider = ReadOnlyPlanningProvider(tool_executor.provider)
    plan_executor = PlanningToolExecutor(
        plan_provider,
        policy=tool_executor.policy,
        approval_callback=tool_executor.approval_callback,
    )

    nodes = {
        **react.graph.nodes,
        "plan_draft": PlanDraftNode("plan_draft", llm),
        "plan_tools": PlanToolNode("plan_tools", plan_executor),
        "plan_clarify": PlanClarifyNode("plan_clarify", plan_clarification_callback),
        "plan_review": PlanReviewNode("plan_review", plan_review_callback),
    }
    graph = Graph(
        nodes=nodes,
        entry=react.graph.entry,
        conditional_routes=[
            *react.graph.conditional_routes,
            ConditionalRoute(
                "plan_draft",
                _plan_draft_route,
                {"tools": "plan_tools", "clarify": "plan_clarify", "retry": "plan_draft", "review": "plan_review"},
                name="plan_draft_route",
            ),
            ConditionalRoute(
                "plan_review",
                _plan_review_route,
                {"react": "gate", "draft": "plan_draft"},
                name="plan_review_route",
            ),
        ],
        edges=[
            *react.graph.edges,
            Edge("plan_tools", "plan_draft"),
            Edge("plan_clarify", "plan_draft"),
        ],
        metadata={**react.graph.metadata, "plan_mode": True},
    )

    react_context = react.context_builder
    if not isinstance(react_context, DispatchContextBuilder):
        raise TypeError("build_react_graph must return a DispatchContextBuilder")
    context_builder = DispatchContextBuilder(
        {
            **_react_context_builders(react_context),
            "plan_draft": PlanDraftContextBuilder(
                _react_llm_context(react_context),
                plan_executor,
                token_counter=TiktokenCounter(),
            ),
            "plan_tools": NullContextBuilder(),
            "plan_clarify": NullContextBuilder(),
            "plan_review": NullContextBuilder(),
        }
    )
    return CompiledGraph(
        graph=graph,
        context_builder=context_builder,
        initial_state=react.initial_state,
    )


def _react_context_builders(react_context: DispatchContextBuilder) -> dict[str, ContextBuilder]:
    builders = dict(react_context.builders)
    for node_id in ("gate", "llm", "compact"):
        builder = builders.get(node_id)
        if builder is not None:
            builders[node_id] = ReactPlanFilterContextBuilder(builder)
    return builders


def _react_llm_context(react_context: DispatchContextBuilder) -> ContextBuilder:
    builder = react_context.builders.get("llm")
    if builder is None:
        raise TypeError("build_react_graph must register an llm context builder")
    return builder
