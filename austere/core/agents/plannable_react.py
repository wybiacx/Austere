from __future__ import annotations

from dataclasses import replace
from typing import Any

from austere.core.agents.react import build_react_graph
from austere.core.context.builders import ContextBuilder
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.token_counter import TiktokenCounter
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm import ModelRouter
from austere.core.llm.messages import LLMMessage, LLMToolSchema, tool_observation_to_llm_message
from austere.core.orchestration.context import DispatchContextBuilder, NullContextBuilder
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeResult
from austere.core.orchestration.nodes import PlanDraftNode, PlanEnterNode, PlanReviewNode, PlanToolNode
from austere.core.orchestration.nodes.plan_node import PlanReviewCallback
from austere.core.orchestration.spec import CompiledGraph
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.model import PromptLayer
from austere.core.prompts.profiles import planner_profile
from austere.core.runtime.plan import clear_plan_entry_request, has_plan_entry_request
from austere.core.runtime.run import Run
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, ToolDefinition, ToolProvider
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ApprovalCallback, ToolExecutor
from austere.core.tools.flow.journal import ToolInvocationJournal
from austere.core.tools.flow.policy import PolicyDecision, PolicyResult, PolicySet

_PLAN_ALLOWED_RISKS = frozenset({RiskLevel.SAFE, RiskLevel.USER_INPUT, RiskLevel.READS_FS})


def _is_planner_listable(definition: ToolDefinition) -> bool:
    # Listing keys on the STATIC risk so read tools whose resolver only escalates
    # out-of-scope access (e.g. read_file → DANGEROUS outside the workspace) stay
    # visible for ordinary in-scope reads. The escalated risk is enforced at
    # invocation by _planner_resolved_risk, so a resolver alone no longer hides
    # an otherwise read-only tool.
    return definition.risk in _PLAN_ALLOWED_RISKS and definition.planning.available


def _planner_resolved_risk(definition: ToolDefinition, arguments: dict[str, Any]) -> RiskLevel:
    if definition.resolve_risk is not None:
        try:
            resolved = definition.resolve_risk(arguments)
        except Exception:
            # Fail closed (aligned with is_path_in_scope): a throwing resolver
            # must not fall back to the permissive static risk and slip an
            # unverified call past the planner's read-only guarantee.
            return RiskLevel.DANGEROUS
        if resolved is not None:
            return resolved
    return definition.risk


class ReadOnlyPlanningProvider(ToolProvider):
    """Non-owning read-only view over the runtime's provider.

    Lifecycle stays with the wrapped provider owner (`AgentRuntimeV2`), so this
    wrapper intentionally does not expose `close()`.
    """

    def __init__(self, provider: ToolProvider):
        self.provider = provider

    def list(self) -> list[ToolDefinition]:
        return [definition for definition in self.provider.list() if _is_planner_listable(definition)]

    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        allowed = {definition.name for definition in self.list()}
        if name not in allowed:
            return ToolResult(
                status="denied",
                text=(f"Planner may only use read-only tools. Tool '{name}' is not available during planning mode."),
            )
        return await self.provider.invoke(name, arguments)


class PlanningToolExecutor(ToolExecutor):
    def __init__(
        self,
        provider: ReadOnlyPlanningProvider,
        *,
        policy: PolicySet,
        approval_callback: ApprovalCallback | None,
        user_question_callback=None,
        journal: ToolInvocationJournal | None = None,
    ):
        super().__init__(
            provider,
            policy=policy,
            approval_callback=approval_callback,
            user_question_callback=user_question_callback,
            journal=journal,
        )
        self._base_provider = provider.provider

    def evaluate_policy(self, invocation: ToolInvocation) -> PolicyResult:
        definition = self._base_definition(invocation.tool_name)
        if definition is None or not _is_planner_listable(definition):
            return PolicyResult(
                decision=PolicyDecision.DENY,
                reason="Planner may only use safe or read-only tools.",
                rule_name="planner_read_only_tools",
            )
        # A read tool's resolver may escalate an out-of-scope target beyond the
        # read-only set — deny that during planning (e.g. reading outside the
        # workspace), while ordinary in-scope reads pass.
        if _planner_resolved_risk(definition, invocation.arguments) not in _PLAN_ALLOWED_RISKS:
            return PolicyResult(
                decision=PolicyDecision.DENY,
                reason="Planner may only read within the workspace; out-of-scope access is blocked during planning.",
                rule_name="planner_read_only_tools",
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
        history: HistoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        return await self.wrapped.build(_react_filtered_store(history), node_id=node_id, run_id=run_id)


class PlanDraftContextBuilder(ContextBuilder):
    def __init__(
        self,
        prior_context: ContextBuilder,
        plan_executor: PlanningToolExecutor,
        *,
        token_counter: TiktokenCounter | None = None,
        instruction_layers: tuple[PromptLayer, ...] = (),
    ):
        self.prior_context = prior_context
        self.plan_executor = plan_executor
        self.token_counter = token_counter
        self.instruction_layers = instruction_layers
        self.prompt_profile = planner_profile()

    async def build(
        self,
        history: HistoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        items = list(history.items())
        start = _latest_plan_request_index(items, run_id)
        messages = PromptAssembler(self.prompt_profile).render_profile_messages(extra_layers=self.instruction_layers)
        if start is None:
            tools = self.plan_executor.llm_tools()
            return _plan_context_window(messages, tools, self.token_counter)

        prior = _previous_context_store(items[:start], run_id)
        prior_window = await self.prior_context.build(prior, node_id="llm", run_id=run_id)
        messages.extend(_without_system_messages(prior_window.llm_messages))
        messages.extend(_plan_loop_messages(items[start:], run_id))
        tools = self.plan_executor.llm_tools()
        return _plan_context_window(messages, tools, self.token_counter)


def _plan_draft_route(run: Run, _current: str, _result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    return "review"


def _plan_review_route(_run: Run, _current: str, result: NodeResult) -> str | None:
    if result.outcome == "approved":
        return "react"
    if result.outcome == "revise":
        return "draft"
    return None


def _plannable_tools_route(run: Run, _current: str, result: NodeResult) -> str | None:
    if result.outcome == "approval_canceled":
        # The user canceled mid-batch; drop any pending agent-initiated plan
        # entry so a stale request cannot trigger plan mode on a later batch.
        clear_plan_entry_request(run.state)
        return "human"
    if has_plan_entry_request(run.state):
        return "plan"
    return None


def _matches_run(item_run_id: str | None, run_id: str | None) -> bool:
    return run_id is None or item_run_id == run_id


def _matches_context_run(item_run_id: str | None, run_id: str | None) -> bool:
    return run_id is None or item_run_id is None or item_run_id == run_id


def _latest_plan_request_index(items: list, run_id: str | None) -> int | None:
    start: int | None = None
    for index, item in enumerate(items):
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        metadata = item.metadata
        if metadata.node_id != "plan_request":
            continue
        if not _matches_run(metadata.run_id, run_id):
            continue
        start = index
    return start


def _plan_loop_messages(items: list, run_id: str | None) -> list[LLMMessage]:
    messages: list[LLMMessage] = []
    for item in items:
        metadata = item.metadata
        node_id = metadata.node_id
        if not _matches_run(metadata.run_id, run_id):
            continue
        if item.kind == HistoryItemKind.MESSAGE and node_id in {"plan_request", "plan_draft", "plan_review"}:
            messages.append(item.content)
        elif item.kind == HistoryItemKind.TOOL_RESULT and node_id == "plan_tools":
            messages.append(tool_observation_to_llm_message(item.content))
    return messages


def _previous_context_store(items: list, run_id: str | None) -> HistoryStore:
    store = HistoryStore()
    visible_items = [
        item
        for item in items
        if _matches_context_run(item.metadata.run_id or None, run_id) and not _is_plan_internal_item(item)
    ]
    for item in _dedupe_plan_handoffs(visible_items):
        store.append(item)
    return store


def _without_system_messages(messages: list[LLMMessage]) -> list[LLMMessage]:
    return [message for message in messages if message.role != "system"]


def _plan_context_window(
    messages: list[LLMMessage],
    tools: list[LLMToolSchema],
    token_counter: TiktokenCounter | None,
) -> ContextWindow:
    tokens = token_counter.count(messages, tools) if token_counter else 0
    return ContextWindow(
        llm_messages=messages,
        llm_tools=tools,
        estimated_tokens=tokens,
        truncation_report=TruncationReport(
            original_tokens=tokens,
            final_tokens=tokens,
            overflow_tokens=0,
            strategy="plan",
        ),
    )


def _react_filtered_store(store: HistoryStore) -> HistoryStore:
    filtered = HistoryStore()
    visible_items = [item for item in store.items() if not _is_plan_internal_item(item)]
    for item in _dedupe_plan_handoffs(visible_items):
        filtered.append(item)
    return filtered


def _dedupe_plan_handoffs(items: list) -> list:
    latest_by_plan_id: dict[str, str] = {}
    for item in items:
        plan_id = _handoff_plan_id(item)
        if plan_id:
            latest_by_plan_id[plan_id] = item.id
    return [
        item for item in items if not (plan_id := _handoff_plan_id(item)) or latest_by_plan_id.get(plan_id) == item.id
    ]


def _handoff_plan_id(item) -> str:
    metadata = item.metadata
    if not metadata.plan_handoff:
        return ""
    return metadata.plan_id


def _is_plan_internal_item(item) -> bool:
    metadata = item.metadata
    if metadata.is_react_context:
        return False
    return metadata.is_plan_internal


def build_plannable_react_graph(
    model_router: ModelRouter,
    tool_executor: ToolExecutor,
    *,
    plan_review_callback: PlanReviewCallback | None = None,
    llm_context=None,
    compact_context=None,
    instruction_layers: tuple[PromptLayer, ...] = (),
) -> CompiledGraph:
    react = build_react_graph(
        model_router,
        tool_executor,
        llm_context=llm_context,
        compact_context=compact_context,
    )
    plan_provider = ReadOnlyPlanningProvider(tool_executor.provider)
    plan_executor = PlanningToolExecutor(
        plan_provider,
        policy=tool_executor.policy,
        approval_callback=tool_executor.approval_callback,
        user_question_callback=tool_executor.user_question_callback,
        journal=tool_executor.journal,
    )

    nodes = {
        **react.graph.nodes,
        "plan_enter": PlanEnterNode("plan_enter"),
        "plan_draft": PlanDraftNode("plan_draft", model_router),
        "plan_tools": PlanToolNode("plan_tools", plan_executor),
        "plan_review": PlanReviewNode("plan_review", plan_review_callback),
    }
    # Replace the inherited react tools route: the plannable graph adds the
    # agent-initiated plan entry path, and only this graph has a "plan" target
    # (an unmapped route key would raise in the pure react graph).
    inherited_routes = [route for route in react.graph.conditional_routes if route.name != "tools_route"]
    graph = Graph(
        nodes=nodes,
        entry=react.graph.entry,
        conditional_routes=[
            *inherited_routes,
            ConditionalRoute(
                "tools",
                _plannable_tools_route,
                {"human": "human", "plan": "plan_enter"},
                name="plannable_tools_route",
            ),
            ConditionalRoute(
                "plan_draft",
                _plan_draft_route,
                {"tools": "plan_tools", "review": "plan_review"},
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
            Edge("plan_enter", "plan_draft"),
            Edge("plan_tools", "plan_draft"),
        ],
        metadata=replace(react.graph.metadata, plan_mode=True),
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
                instruction_layers=instruction_layers,
            ),
            "plan_enter": NullContextBuilder(),
            "plan_tools": NullContextBuilder(),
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
