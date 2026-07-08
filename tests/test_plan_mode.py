from __future__ import annotations

import asyncio
import json
import os

import pytest

from austere.app.events import NULL_RUN_EVENT_SINK
from austere.app.interactions import DENY_USER_INTERACTION_PORT, DenyUserInteractionPort
from austere.app.repl import _handle_command
from austere.app.runners import resume_react_v2, run_plan_v2
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession, StopSignal
from austere.core.agents import build_plannable_react_graph
from austere.core.agents.plannable_react import ReadOnlyPlanningProvider, _plannable_tools_route
from austere.core.context.builders.adaptive import SUMMARY_HEADER, AdaptiveHistoryBuilder
from austere.core.context.history_metadata import HistoryMetadata, node_metadata, plan_internal_metadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle, resolve_instructions, static_instruction
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import ImageBlock
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeResult
from austere.core.orchestration.nodes.plan_node import _ask_user_question_entries
from austere.core.runtime.plan import (
    PLAN_ENTER_REQUEST_KEY,
    PLAN_ENTER_USED_KEY,
    PLAN_MODE_EXITED_MARKER,
    PlanReviewAction,
    PlanReviewResult,
    init_plan_state,
)
from austere.core.runtime.run import Run
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import ToolPlanning
from austere.core.tools.contracts.result import ToolResult, ToolTerminationKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet
from austere.core.tools.implementations.plan_mode import ENTER_PLAN_MODE_TOOL, build_plan_mode_provider
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_SCHEMA,
    ASK_USER_QUESTION_TOOL,
    AskUserQuestionResult,
    ask_user_question,
    preflight_ask_user_question,
)
from austere.core.tools.providers import RiskLevel
from austere.core.tools.providers.composite import CompositeToolProvider
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text


class PlanningLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        self.calls.append((system, messages, tools, kwargs))
        if "planner sub-agent" in system:
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if not any(message.role == "tool" for message in messages) and "Plan review" not in text:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="read_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="read_file")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"path": "config.toml"}')
            elif "retry" in text:
                yield StreamChunk(
                    delta_type="text",
                    text=_draft_decision("Plan v2\n1. Read config\n2. Call API with retry"),
                )
            else:
                yield StreamChunk(delta_type="text", text=_draft_decision("Plan v1\n1. Read config\n2. Call API"))
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class FinalPlanLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        if "planner sub-agent" in system:
            yield StreamChunk(delta_type="text", text=_draft_decision("Plan\n1. Inspect\n2. Execute"))
        else:
            yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class ClarifyingPlanLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        self.calls.append((system, messages, tools, kwargs))
        if "planner sub-agent" in system:
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if not any(message.role == "tool" for message in messages):
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="read_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="read_file")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"path": "config.toml"}')
            elif "prefer low risk" not in text and "requires user input" not in text:
                args = {
                    "questions": [
                        {
                            "id": "risk_level",
                            "question": "What risk level should the migration prefer?",
                            "mode": "single",
                            "options": [
                                {"id": "low", "label": "Low risk"},
                                {"id": "fast", "label": "Fast rollout"},
                            ],
                            "why": "Risk tolerance changes the rollout plan.",
                        }
                    ]
                }
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="question_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=ASK_USER_QUESTION_TOOL)
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=json.dumps(args))
            else:
                yield StreamChunk(delta_type="text", text=_draft_decision("Plan\n1. Inspect\n2. Roll out safely"))
        else:
            yield StreamChunk(delta_type="text", text="executing clarified plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class RecordingPlanReviewPort(DenyUserInteractionPort):
    def __init__(self, action: PlanReviewAction | str):
        self.action = action
        self.requests = []

    async def request_plan_review(self, request):
        self.requests.append(request)
        return PlanReviewResult(action=self.action, feedback="test review response")


class RecordingUserQuestionPort(DenyUserInteractionPort):
    def __init__(self, *, answered: bool = True):
        self.answered = answered
        self.requests = []

    async def request_user_questions(self, invocation):
        self.requests.append(invocation)
        if not self.answered:
            return AskUserQuestionResult(
                answered=False,
                feedback="test user question response unavailable",
                continue_graph=False,
            )
        return AskUserQuestionResult(
            answered=True,
            answers={
                "risk_level": {
                    "mode": "single",
                    "selected": ["low"],
                    "custom": "",
                    "text": "prefer low risk",
                }
            },
        )


class _SilentReplUI:
    async def wait_for_stop_signal(self) -> StopSignal:
        await asyncio.Future()

    def print_blank(self) -> None:
        return None

    def print_info(self, message: str) -> None:
        return None

    def print_error(self, message: str) -> None:
        return None


def _draft_decision(plan: str) -> str:
    return plan


def test_plan_handoff_entries_normalize_compact_user_question_arguments():
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments={
            "questions": [
                {
                    "text": "Risk level?",
                    "choices": ["Low risk", "Fast"],
                    "why": "This affects rollout.",
                }
            ]
        },
        result=ToolResult(
            status="ok",
            text="User answered the questions:\n- q1: Low risk",
            data={
                "answers": {
                    "q1": {
                        "mode": "single",
                        "selected": ["1"],
                        "custom": "",
                        "text": "Low risk",
                    }
                }
            },
        ),
    )

    assert _ask_user_question_entries(observation) == [
        "- Risk level?: Low risk",
        "  Reason this mattered: This affects rollout.",
    ]


def _provider(calls: list[str] | None = None) -> LocalToolProvider:
    calls = calls if calls is not None else []
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read a file.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda path: calls.append(f"read:{path}") or "config",
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "write_file",
        "Write a file.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda path: calls.append(f"write:{path}") or "wrote",
        risk=RiskLevel.WRITES_FS,
    )
    provider.register(
        ASK_USER_QUESTION_TOOL,
        "Ask the user a question.",
        ASK_USER_QUESTION_SCHEMA,
        ask_user_question,
        risk=RiskLevel.USER_INPUT,
        preflight=preflight_ask_user_question,
    )
    provider.register(
        "web_search",
        "Search the web.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        lambda query: calls.append(f"network:{query}") or "searched",
        risk=RiskLevel.NETWORK,
    )
    provider.register(
        "web_fetch",
        "Fetch a web page.",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        lambda url: calls.append(f"network:{url}") or "fetched",
        risk=RiskLevel.NETWORK,
    )
    provider.register(
        "bash_output",
        "Read new output from a background bash task started with run_in_background.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        lambda task_id: calls.append(f"bash_output:{task_id}") or "output",
        risk=RiskLevel.READS_FS,
        planning=ToolPlanning(available=False),
    )
    return provider


def _runtime(tmp_path, llm=None, calls: list[str] | None = None) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    runtime.model_router = SingleModelRouter(llm or FinalPlanLLM())
    runtime.executor = ToolExecutor(_provider(calls))
    return runtime


@pytest.mark.asyncio
async def test_plan_graph_loops_through_tools_review_feedback_and_approved_react():
    calls: list[str] = []
    history = HistoryStore()
    history.append_message(
        llm_from_dict({"role": "user", "content": "ship the feature"}),
        metadata=node_metadata("run_plan", "plan_request"),
    )
    run = Run(id="run_plan", history=history)
    run.state.current_node = "plan_draft"
    init_plan_state(run.state, "ship the feature")
    reviews = []

    def review(request):
        reviews.append(request)
        if len(reviews) == 1:
            return PlanReviewResult(action="reject", feedback="add retry logic")
        return PlanReviewResult(action="approve")

    graph = build_plannable_react_graph(
        SingleModelRouter(PlanningLLM()),
        ToolExecutor(_provider(calls)),
        plan_review_callback=review,
    )

    await GraphEngine(max_auto_steps=20).run(graph, run)

    assert calls == ["read:config.toml"]
    assert [review.plan_text for review in reviews] == [
        "Plan v1\n1. Read config\n2. Call API",
        "Plan v2\n1. Read config\n2. Call API with retry",
    ]
    assert run.state.data["plan"]["status"] == "approved"
    assert run.state.data["plan"]["approved_plan"] == reviews[-1].plan_text
    assert [step.node_id for step in run.state.steps] == [
        "plan_draft",
        "plan_tools",
        "plan_draft",
        "plan_review",
        "plan_draft",
        "plan_review",
        "gate",
        "llm",
        "human",
    ]


@pytest.mark.asyncio
async def test_plan_graph_clarifies_before_first_draft_and_then_executes():
    calls: list[str] = []
    history = HistoryStore()
    history.append_message(
        llm_from_dict({"role": "user", "content": "ship the migration"}),
        metadata=node_metadata("run_clarify", "plan_request"),
    )
    run = Run(id="run_clarify", history=history)
    run.state.current_node = "plan_draft"
    init_plan_state(run.state, "ship the migration")
    llm = ClarifyingPlanLLM()
    user_question_frontend = RecordingUserQuestionPort()
    reviews = []

    def review(request):
        reviews.append(request)
        return PlanReviewResult(action="approve")

    graph = build_plannable_react_graph(
        SingleModelRouter(llm),
        ToolExecutor(_provider(calls), user_question_callback=user_question_frontend.request_user_questions),
        plan_review_callback=review,
    )

    await GraphEngine(max_auto_steps=20).run(graph, run)

    assert calls == ["read:config.toml"]
    assert user_question_frontend.requests[0].arguments["questions"][0]["question"] == (
        "What risk level should the migration prefer?"
    )
    assert reviews[0].plan_text == "Plan\n1. Inspect\n2. Roll out safely"
    assert run.state.data["plan"]["status"] == "approved"
    assert [step.node_id for step in run.state.steps] == [
        "plan_draft",
        "plan_tools",
        "plan_draft",
        "plan_tools",
        "plan_draft",
        "plan_review",
        "gate",
        "llm",
        "human",
    ]

    planner_calls = [messages for system, messages, _tools, _kwargs in llm.calls if "planner sub-agent" in system]
    planner_kwargs = [kwargs for system, _messages, _tools, kwargs in llm.calls if "planner sub-agent" in system]
    final_planner_context = "\n".join(str(llm_text(message) or "") for message in planner_calls[-1])
    assert "prefer low risk" in final_planner_context
    assert all("response_format" not in kwargs for kwargs in planner_kwargs)

    react_window = await graph.context_builder.build(run.history, node_id="llm", run_id=run.id)
    react_context = "\n".join(str(llm_text(message) or "") for message in react_window.llm_messages)
    assert "Plan\n1. Inspect\n2. Roll out safely" in react_context
    assert "prefer low risk" in react_context
    assert "What risk level should the migration prefer?" in react_context
    assert "Risk tolerance changes the rollout plan." in react_context


def test_plan_draft_route_does_not_expose_legacy_retry_path(tmp_path):
    runtime = _runtime(tmp_path)
    graph = build_plannable_react_graph(runtime.model_router, runtime.executor)

    route = next(route for route in graph.graph.conditional_routes if route.name == "plan_draft_route")

    assert route.path_map == {"tools": "plan_tools", "review": "plan_review"}


@pytest.mark.asyncio
async def test_planner_only_sees_and_executes_safe_or_readonly_tools(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, calls=calls)
    runtime.begin_plan_turn("inspect safely")
    graph = build_plannable_react_graph(runtime.model_router, runtime.executor)
    window = await graph.context_builder.build(runtime.history, node_id="plan_draft", run_id=runtime.run.id)

    tool_names = [schema.name for schema in window.llm_tools or []]
    assert tool_names == ["read_file", ASK_USER_QUESTION_TOOL]
    assert "web_fetch" not in tool_names

    runtime.run.state.current_node = "plan_tools"
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="write_1", name="write_file", arguments='{"file_path": "/var/tmp/x.py"}')
    ]

    await GraphEngine(max_auto_steps=5).run(graph, runtime.run)

    observations = [
        item.content
        for item in runtime.history.items()
        if item.metadata.node_id == "plan_tools" and item.metadata.tool_name == "write_file"
    ]
    assert observations[0].result.status == "denied"
    assert observations[0].result.text == "Tool 'write_file' denied by policy."
    assert calls == []


@pytest.mark.asyncio
async def test_planner_does_not_see_first_party_background_output_tool(tmp_path):
    provider = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    graph = build_plannable_react_graph(SingleModelRouter(FinalPlanLLM()), ToolExecutor(provider))
    history = HistoryStore()
    history.append_message(
        llm_from_dict({"role": "user", "content": "inspect safely"}),
        metadata=node_metadata("run_first_party", "plan_request"),
    )

    window = await graph.context_builder.build(history, node_id="plan_draft", run_id="run_first_party")

    tool_names = {schema.name for schema in window.llm_tools or []}
    output_tool = "shell_output" if os.name == "nt" else "bash_output"
    assert output_tool not in tool_names
    assert ("shell" if os.name == "nt" else "bash") not in tool_names
    assert ("shell_kill" if os.name == "nt" else "bash_kill") not in tool_names
    assert "read_file" in tool_names


def test_planner_lists_read_file_but_blocks_out_of_scope_read(tmp_path):
    from austere.core.agents.plannable_react import PlanningToolExecutor
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.policy import PolicyDecision, PolicySet
    from austere.core.tools.implementations.filesystem import build_filesystem_provider

    ws = tmp_path / "ws"
    ws.mkdir()
    view = ReadOnlyPlanningProvider(build_filesystem_provider(mode="host", workspace=[str(ws)]))
    names = {definition.name for definition in view.list()}
    # A read tool with an out-of-scope resolver is still listable (in-scope reads);
    # write tools stay hidden.
    assert "read_file" in names
    assert "write_file" not in names

    executor = PlanningToolExecutor(view, policy=PolicySet(), approval_callback=None)

    def _read(path: str) -> ToolInvocation:
        return ToolInvocation(
            tool_name="read_file",
            arguments={"file_path": path},
            run_id="run-plan",
            node_id="plan_draft",
        )

    assert executor.evaluate_policy(_read(str(ws / "a.txt"))).decision != PolicyDecision.DENY
    # Out-of-scope read escalates to DANGEROUS → denied during planning.
    assert executor.evaluate_policy(_read(str(tmp_path / "outside.txt"))).decision == PolicyDecision.DENY


def test_planner_denies_when_read_resolver_raises():
    from austere.core.agents.plannable_react import PlanningToolExecutor
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
    from austere.core.tools.flow.policy import PolicyDecision, PolicySet
    from austere.core.tools.providers.local import LocalToolProvider

    def _boom(_args):
        raise RuntimeError("resolver boom")

    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "read_file",
        "Read.",
        {"type": "object", "properties": {"file_path": {"type": "string"}}},
        lambda file_path="": "ok",
        risk=RiskLevel.READS_FS,
        resolve_risk=_boom,
        category=ToolCategory.FILESYSTEM,
    )
    view = ReadOnlyPlanningProvider(provider)
    assert "read_file" in {definition.name for definition in view.list()}

    executor = PlanningToolExecutor(view, policy=PolicySet(), approval_callback=None)
    invocation = ToolInvocation(
        tool_name="read_file", arguments={"file_path": "x"}, run_id="r", node_id="plan_draft"
    )

    # Fail closed: a throwing resolver must not fall back to the permissive
    # static risk and slip past the planner's read-only guarantee.
    assert executor.evaluate_policy(invocation).decision == PolicyDecision.DENY


@pytest.mark.asyncio
async def test_planner_denies_metadata_disabled_readonly_tools(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, calls=calls)
    runtime.begin_plan_turn("inspect safely")
    graph = build_plannable_react_graph(runtime.model_router, runtime.executor)
    runtime.run.state.current_node = "plan_tools"
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="output_1", name="bash_output", arguments='{"task_id": "task-1"}')
    ]

    await GraphEngine(max_auto_steps=5).run(graph, runtime.run)

    observations = [
        item.content
        for item in runtime.history.items()
        if item.metadata.node_id == "plan_tools" and item.metadata.tool_name == "bash_output"
    ]
    assert observations[0].result.status == "denied"
    assert observations[0].result.text == "Tool 'bash_output' denied by policy."
    assert calls == []


@pytest.mark.asyncio
async def test_plan_messages_without_plan_request_fail_closed():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "ordinary react task"}))
    graph = build_plannable_react_graph(SingleModelRouter(FinalPlanLLM()), ToolExecutor(_provider()))

    window = await graph.context_builder.build(history, node_id="plan_draft", run_id="run_missing_plan")

    assert len(window.llm_messages) == 1
    assert "planner sub-agent" in llm_text(window.llm_messages[0])
    assert "ordinary react task" not in str(window.llm_messages)


@pytest.mark.asyncio
async def test_plan_context_includes_prior_visible_history_before_plan_request(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "Earlier requirement: keep the CLI stable"})
    )
    runtime.history.append_message(
        llm_from_dict({"role": "assistant", "content": "Acknowledged"}),
        metadata=node_metadata(runtime.run.id, "llm"),
    )
    runtime.history.append_message(
        llm_from_dict({"role": "assistant", "content": "old hidden planner draft"}),
        metadata=plan_internal_metadata(runtime.run.id, "plan_draft"),
    )
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "The user approved this previous plan."}),
        metadata=HistoryMetadata(
            node_id="plan_review",
            run_id=runtime.run.id,
            plan_internal=True,
            react_context=True,
        ),
    )
    runtime.begin_plan_turn("plan the next change")
    graph = build_plannable_react_graph(runtime.model_router, runtime.executor)

    window = await graph.context_builder.build(runtime.history, node_id="plan_draft", run_id=runtime.run.id)
    rendered = "\n".join(str(llm_text(message) or "") for message in window.llm_messages)

    assert "planner sub-agent" in llm_text(window.llm_messages[0])
    assert "Earlier requirement: keep the CLI stable" in rendered
    assert "Acknowledged" in rendered
    assert "The user approved this previous plan." in rendered
    assert "plan the next change" in rendered
    assert "old hidden planner draft" not in rendered


@pytest.mark.asyncio
async def test_plan_context_reuses_adaptive_prior_context_without_react_system(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "old detail before summary"}))
    runtime.history.append_summary("<summary>preserve summarized context</summary>")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "new detail after summary"}))
    runtime.begin_plan_turn("plan with adaptive context")
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        llm_context=AdaptiveHistoryBuilder(token_budget=200000, system_prompt="REACT SYSTEM"),
    )

    window = await graph.context_builder.build(runtime.history, node_id="plan_draft", run_id=runtime.run.id)
    rendered = "\n".join(str(llm_text(message) or "") for message in window.llm_messages)

    assert llm_text(window.llm_messages[0]).startswith("You are Austere's planner sub-agent.")
    assert "REACT SYSTEM" not in rendered
    assert SUMMARY_HEADER in rendered
    assert "preserve summarized context" in rendered
    assert "new detail after summary" in rendered
    assert "old detail before summary" not in rendered
    assert "plan with adaptive context" in rendered


@pytest.mark.asyncio
async def test_plan_context_injects_runtime_instructions(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.instructions = resolve_instructions(
        [
            static_instruction(
                "project",
                "Project rule: plan before editing shared runners.",
                priority=55,
                source="AGENTS.md",
                tags=frozenset({"project"}),
            )
        ]
    )
    runtime.begin_plan_turn("plan the runner change")
    llm_context, compact_context = runtime.build_context_builders()
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
        instruction_layers=runtime.instruction_layers,
    )

    window = await graph.context_builder.build(runtime.history, node_id="plan_draft", run_id=runtime.run.id)

    assert "planner sub-agent" in llm_text(window.llm_messages[0])
    assert "Project rule: plan before editing shared runners." in llm_text(window.llm_messages[0])


@pytest.mark.asyncio
async def test_planner_context_excludes_react_only_shell_web_guidance(tmp_path):
    # A runtime that resolves its own instructions (instructions=None) injects
    # shell/web guidance only into the react context, never the shared layers
    # the planner receives.
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=tmp_path,
    )
    runtime.model_router = SingleModelRouter(FinalPlanLLM())
    runtime.executor = ToolExecutor(_provider(None))
    runtime.begin_plan_turn("plan the runner change")
    llm_context, compact_context = runtime.build_context_builders()
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
        instruction_layers=runtime.instruction_layers,
    )

    window = await graph.context_builder.build(runtime.history, node_id="plan_draft", run_id=runtime.run.id)
    rendered = llm_text(window.llm_messages[0])

    # Shell and web tools are denied in plan mode, so their guidance must not
    # leak into the planner system prompt.
    assert "Bash/shell execution guidelines" not in rendered
    assert "Web tools" not in rendered
    # ask_user_question is allowed in plan mode and stays in the shared layers.
    assert "ask_user_question usage" in rendered


@pytest.mark.asyncio
async def test_planner_respects_original_tool_policy_for_readonly_tools():
    calls: list[str] = []
    history = HistoryStore()
    history.append_message(
        llm_from_dict({"role": "user", "content": "ship the feature"}),
        metadata=node_metadata("run_policy", "plan_request"),
    )
    run = Run(id="run_policy", history=history)
    run.state.current_node = "plan_draft"
    init_plan_state(run.state, "ship the feature")
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"read_file"}),
                reason="read disabled for test",
                name="deny_read_file",
            )
        ]
    )
    graph = build_plannable_react_graph(SingleModelRouter(PlanningLLM()), ToolExecutor(_provider(calls), policy=policy))

    await GraphEngine(max_auto_steps=10).run(graph, run)

    observations = [
        item.content
        for item in run.history.items()
        if item.metadata.node_id == "plan_tools" and item.metadata.tool_name == "read_file"
    ]
    assert observations[0].result.status == "denied"
    assert "denied by policy" in observations[0].result.text
    assert calls == []


@pytest.mark.asyncio
async def test_react_context_after_approval_filters_plan_internal_history():
    calls: list[str] = []
    history = HistoryStore()
    history.append_message(
        llm_from_dict({"role": "user", "content": "ship the feature"}),
        metadata=node_metadata("run_filter", "plan_request"),
    )
    run = Run(id="run_filter", history=history)
    run.state.current_node = "plan_draft"
    init_plan_state(run.state, "ship the feature")
    reviews = []

    def review(request):
        reviews.append(request)
        if len(reviews) == 1:
            return PlanReviewResult(action="reject", feedback="add retry logic")
        return PlanReviewResult(action="approve")

    graph = build_plannable_react_graph(
        SingleModelRouter(PlanningLLM()),
        ToolExecutor(_provider(calls)),
        plan_review_callback=review,
    )

    await GraphEngine(max_auto_steps=20).run(graph, run)
    run.history.append_message(
        llm_from_dict({"role": "assistant", "content": "kept despite plan-prefixed node"}),
        metadata=node_metadata(run.id, "plan_external"),
    )
    window = await graph.context_builder.build(run.history, node_id="llm", run_id=run.id)
    rendered = "\n".join(str(llm_text(message) or "") for message in window.llm_messages)

    assert "The user approved this plan" in rendered
    assert "Plan v2" in rendered
    assert "Plan v1" not in rendered
    assert "add retry logic" in rendered
    assert "kept despite plan-prefixed node" in rendered
    assert [message for message in window.llm_messages if message.role == "tool"] == []


@pytest.mark.asyncio
async def test_plan_review_handoff_discussion_starts_at_current_plan_request(tmp_path):
    runtime = _runtime(tmp_path, llm=FinalPlanLLM())
    run_id = runtime.run.id
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "old plan request"}),
        metadata=plan_internal_metadata(run_id, "plan_request"),
    )
    runtime.history.append_tool_observation(
        ToolObservation(
            tool_call_id="old_question",
            tool_name=ASK_USER_QUESTION_TOOL,
            arguments={
                "questions": [
                    {
                        "id": "old_risk",
                        "question": "Old risk preference?",
                        "mode": "single",
                        "options": [{"id": "low", "label": "Low"}, {"id": "fast", "label": "Fast"}],
                        "why": "Old plan only.",
                    }
                ]
            },
            result=ToolResult(
                status="ok",
                text="User answered the questions:\n- old_risk: stale low risk",
                data={
                    "answers": {
                        "old_risk": {
                            "mode": "single",
                            "selected": ["low"],
                            "text": "stale low risk",
                        }
                    }
                },
            ),
        ),
        metadata=plan_internal_metadata(run_id, "plan_tools"),
    )
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "Plan review reject feedback:\nstale retry feedback"}),
        metadata=plan_internal_metadata(run_id, "plan_review"),
    )
    runtime.begin_plan_turn("new plan request")
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda _request: PlanReviewResult(action="approve", feedback="fresh approval"),
    )

    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)
    window = await graph.context_builder.build(runtime.history, node_id="llm", run_id=run_id)
    rendered = "\n".join(str(llm_text(message) or "") for message in window.llm_messages)

    assert "new plan request" in rendered
    assert "fresh approval" in rendered
    assert "stale low risk" not in rendered
    assert "Old risk preference?" not in rendered
    assert "stale retry feedback" not in rendered


@pytest.mark.asyncio
async def test_plan_approval_carries_request_attachment_into_react_context(tmp_path):
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    runtime = _runtime(tmp_path, llm=FinalPlanLLM())
    runtime.begin_plan_turn("describe the image", attachments=[image_path])
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda _request: PlanReviewResult(action="approve"),
    )

    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)
    window = await graph.context_builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    approved_messages = [
        message
        for message in window.llm_messages
        if message.role == "user"
        and any("The user approved this plan" in getattr(block, "text", "") for block in message.content)
    ]

    assert approved_messages
    assert any(isinstance(block, ImageBlock) for block in approved_messages[-1].content)


def test_plan_pending_tool_cancellation_records_plan_tool_node(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("inspect safely")
    runtime.run.state.current_node = "plan_tools"
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="read_1", name="read_file", arguments='{"file_path": "/var/tmp/config.toml"}')
    ]

    runtime.begin_turn("redirect away")

    observations = [
        item
        for item in runtime.history.items()
        if item.kind == "tool_result" and item.metadata.tool_name == "read_file"
    ]
    assert observations[0].metadata.node_id == "plan_tools"
    assert observations[0].metadata.plan_internal is True


def test_begin_plan_turn_sets_plan_state_and_plan_entry(tmp_path):
    runtime = _runtime(tmp_path)

    run = runtime.begin_plan_turn("draft a migration plan")

    assert run.state.current_node == "plan_draft"
    assert run.state.data["plan"]["request"] == "draft a migration plan"
    metadata = list(runtime.history.items())[-1].metadata
    assert metadata.node_id == "plan_request"
    assert metadata.plan_internal is True


@pytest.mark.asyncio
async def test_headless_plan_command_cancels_at_review(tmp_path):
    runtime = _runtime(tmp_path)

    session = AgentSession(
        runtime,
        events=NULL_RUN_EVENT_SINK,
        interactions=DENY_USER_INTERACTION_PORT,
    )
    await _handle_command("@planner draft a release plan", session, _SilentReplUI())

    assert runtime.run.state.done is True
    assert runtime.run.state.current_node is None
    assert runtime.run.state.data["plan"]["current"] == "Plan\n1. Inspect\n2. Execute"
    assert runtime.run.state.data["plan"]["status"] == "canceled"
    assert runtime.run.state.data["plan"]["cancel_reason"] == "plan review unavailable"


@pytest.mark.asyncio
async def test_headless_plan_user_question_denial_does_not_hang(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, llm=ClarifyingPlanLLM(), calls=calls)

    await run_plan_v2(
        runtime,
        "ship the migration",
        events=NULL_RUN_EVENT_SINK,
        interactions=DENY_USER_INTERACTION_PORT,
    )

    assert calls == ["read:config.toml"]
    assert runtime.run.state.done is True
    assert runtime.run.state.current_node is None
    observations = [
        item.content
        for item in runtime.run.history.items()
        if item.kind == HistoryItemKind.TOOL_RESULT and item.metadata.tool_name == ASK_USER_QUESTION_TOOL
    ]
    assert observations
    assert observations[-1].result.status == "denied"
    assert "User did not answer" in observations[-1].result.text
    assert runtime.run.state.data["plan"]["status"] == "inspecting"
    assert runtime.can_resume() is False


@pytest.mark.asyncio
async def test_plan_draft_accepts_direct_markdown(tmp_path):
    class MarkdownPlanLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            system = llm_text(messages[0])
            if "planner sub-agent" in system:
                yield StreamChunk(delta_type="text", text="Plan\n1. Inspect\n2. Execute")
            else:
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    reviews = []
    runtime = _runtime(tmp_path, llm=MarkdownPlanLLM())
    runtime.begin_plan_turn("draft markdown directly")
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda request: reviews.append(request) or PlanReviewResult(action="approve"),
    )

    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)

    assert reviews[0].plan_text == "Plan\n1. Inspect\n2. Execute"
    assert runtime.run.state.steps[0].output.outcome == "review"
    assert runtime.run.state.data["plan"]["current"] == reviews[0].plan_text


@pytest.mark.asyncio
async def test_plan_draft_preserves_markdown_with_json_code_fence(tmp_path):
    class MarkdownWithJsonFenceLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            system = llm_text(messages[0])
            if "planner sub-agent" in system:
                yield StreamChunk(
                    delta_type="text",
                    text='Plan\n```json\n{"key": "value"}\n```\n1. Keep the example',
                )
            else:
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    reviews = []
    runtime = _runtime(tmp_path, llm=MarkdownWithJsonFenceLLM())
    runtime.begin_plan_turn("draft markdown with json example")
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda request: reviews.append(request) or PlanReviewResult(action="approve"),
    )

    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)

    assert reviews[0].plan_text == 'Plan\n```json\n{"key": "value"}\n```\n1. Keep the example'
    assert runtime.run.state.steps[0].output.outcome == "review"
    assert runtime.run.state.data["plan"]["current"] == reviews[0].plan_text


@pytest.mark.asyncio
async def test_plan_draft_empty_output_cancels(tmp_path):
    class EmptyPlanLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    reviews = []
    runtime = _runtime(tmp_path, llm=EmptyPlanLLM())
    runtime.begin_plan_turn("empty parser output")
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda request: reviews.append(request) or PlanReviewResult(action="approve"),
    )

    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)

    assert reviews == []
    assert runtime.run.state.done is True
    assert runtime.run.state.current_node is None
    assert runtime.run.state.data["plan"]["status"] == "canceled"
    assert runtime.run.state.data["plan"]["cancel_reason"] == "planner returned empty output"


@pytest.mark.asyncio
async def test_plan_review_defer_pauses_at_review_with_current_plan(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("defer this plan")

    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda _request: PlanReviewResult(
            action=PlanReviewAction.DEFER,
            feedback="user pressed escape",
        ),
    )
    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)

    assert runtime.run.state.done is False
    assert runtime.run.state.current_node == "plan_review"
    assert runtime.run.state.data["plan"]["status"] == "deferred"
    assert runtime.run.state.data["plan"]["current"] == "Plan\n1. Inspect\n2. Execute"
    assert runtime.can_resume() is True
    handoffs = [
        item
        for item in runtime.history.items()
        if item.metadata.plan_handoff_status == "deferred" and item.metadata.react_context
    ]
    assert handoffs
    rendered = "\n".join(
        str(llm_text(message) or "")
        for message in (
            await graph.context_builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
        ).llm_messages
    )
    assert "Review result: deferred" in rendered
    assert "This plan is not approved and must not be executed" in rendered
    assert "user pressed escape" in rendered


@pytest.mark.asyncio
async def test_resume_deferred_plan_review_displays_same_plan_after_reload(tmp_path):
    runtime = _runtime(tmp_path)
    first_frontend = RecordingPlanReviewPort(PlanReviewAction.DEFER)

    await run_plan_v2(
        runtime,
        "draft a release plan",
        events=NULL_RUN_EVENT_SINK,
        interactions=first_frontend,
    )
    saved = runtime.save_run()

    restored = _runtime(tmp_path)
    restored.load_run(saved.run_id)
    resume_frontend = RecordingPlanReviewPort(PlanReviewAction.DEFER)

    await resume_react_v2(
        restored,
        events=NULL_RUN_EVENT_SINK,
        interactions=resume_frontend,
    )

    assert first_frontend.requests[0].plan_text == "Plan\n1. Inspect\n2. Execute"
    assert resume_frontend.requests[0].plan_text == first_frontend.requests[0].plan_text
    assert restored.run.state.done is False
    assert restored.run.state.current_node == "plan_review"


@pytest.mark.asyncio
async def test_plan_review_cancel_marks_plan_canceled_and_stops(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("cancel this plan")

    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda _request: PlanReviewResult(
            action=PlanReviewAction.CANCEL,
            feedback="user pressed escape",
        ),
    )
    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)

    assert runtime.run.state.done is True
    assert runtime.run.state.current_node is None
    assert runtime.run.state.data["plan"]["status"] == "canceled"
    assert runtime.run.state.data["plan"]["cancel_reason"] == "user pressed escape"
    assert runtime.can_resume() is False
    handoffs = [
        item
        for item in runtime.history.items()
        if item.metadata.plan_handoff_status == "canceled" and item.metadata.react_context
    ]
    assert handoffs
    rendered = "\n".join(
        str(llm_text(message) or "")
        for message in (
            await graph.context_builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
        ).llm_messages
    )
    assert "Review result: canceled" in rendered
    assert PLAN_MODE_EXITED_MARKER in rendered
    assert "Do not execute this plan" in rendered
    assert "user pressed escape" in rendered


@pytest.mark.asyncio
async def test_plan_review_handoff_dedupes_defer_before_approval(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("review twice")
    review_actions = [
        PlanReviewResult(action=PlanReviewAction.DEFER, feedback="first defer"),
        PlanReviewResult(action=PlanReviewAction.APPROVE, feedback="then approve"),
    ]

    def review(_request):
        return review_actions.pop(0)

    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=review,
    )

    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)
    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)

    handoffs = [item for item in runtime.history.items() if item.metadata.plan_handoff]
    assert [item.metadata.plan_handoff_status for item in handoffs] == ["deferred", "approved"]
    assert len({item.metadata.plan_id for item in handoffs}) == 1
    window = await graph.context_builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    rendered = "\n".join(str(llm_text(message) or "") for message in window.llm_messages)

    assert "Review result: approved" in rendered
    assert "then approve" in rendered
    assert "Review result: deferred" not in rendered
    assert "first defer" not in rendered


class AutoPlanLLM:
    """React turn requests plan mode via enter_plan_mode, planner drafts, react executes."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        if "planner sub-agent" in system:
            yield StreamChunk(delta_type="text", text=_draft_decision("Plan\n1. Inspect\n2. Execute"))
        else:
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if "Review result: approved" in text:
                yield StreamChunk(delta_type="text", text="executing approved plan")
            else:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="plan_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=ENTER_PLAN_MODE_TOOL)
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_args='{"task": "ship the feature safely"}',
                )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _composite_with_plan_mode(run: Run, calls: list[str] | None = None) -> CompositeToolProvider:
    return CompositeToolProvider([_provider(calls), build_plan_mode_provider(lambda: run.state.data)])


@pytest.mark.asyncio
async def test_agent_enters_plan_mode_via_tool_and_executes_approved_plan():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "ship the feature"}))
    run = Run(id="run_auto_plan", history=history)
    reviews = []

    def review(request):
        reviews.append(request)
        return PlanReviewResult(action=PlanReviewAction.APPROVE)

    graph = build_plannable_react_graph(
        SingleModelRouter(AutoPlanLLM()),
        ToolExecutor(_composite_with_plan_mode(run)),
        plan_review_callback=review,
    )

    await GraphEngine(max_auto_steps=20).run(graph, run)

    assert [step.node_id for step in run.state.steps] == [
        "gate",
        "llm",
        "tools",
        "plan_enter",
        "plan_draft",
        "plan_review",
        "gate",
        "llm",
        "human",
    ]
    assert run.state.data["plan"]["status"] == "approved"
    assert run.state.data["plan"]["request"] == "ship the feature safely"
    assert PLAN_ENTER_REQUEST_KEY not in run.state.data
    assert [review.request for review in reviews] == ["ship the feature safely"]

    anchors = [
        item for item in run.history.items(kind=HistoryItemKind.MESSAGE) if item.metadata.node_id == "plan_request"
    ]
    assert len(anchors) == 1
    assert anchors[0].metadata.plan_internal
    assert llm_text(anchors[0].content) == "ship the feature safely"

    window = await graph.context_builder.build(run.history, node_id="llm", run_id=run.id)
    rendered = "\n".join(str(llm_text(message) or "") for message in window.llm_messages)
    assert "Review result: approved" in rendered
    assert PLAN_MODE_EXITED_MARKER in rendered


def test_enter_plan_mode_tool_denied_when_plan_already_active():
    data: dict = {}
    provider = build_plan_mode_provider(lambda: data)
    toolset_result = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "first entry"}))
    assert toolset_result.status == "ok"
    assert data[PLAN_ENTER_REQUEST_KEY] == "first entry"

    data[PLAN_ENTER_REQUEST_KEY] = ""
    data["plan"] = {"active": True, "status": "drafting"}
    denied = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "second entry"}))
    assert denied.status == "denied"
    assert "Already in plan mode" in denied.text
    # The tool description promises unconditional cancellation of same-batch
    # trailing calls; a denial must uphold it too.
    assert denied.stop_batch is True
    assert data[PLAN_ENTER_REQUEST_KEY] == ""


def test_enter_plan_mode_tool_rejects_empty_task():
    provider = build_plan_mode_provider(dict)
    result = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "   "}))
    assert result.status == "error"
    # The cancellation promise is unconditional: a malformed call must not
    # let side-effecting calls batched after it run either.
    assert result.stop_batch is True


def test_enter_plan_mode_limited_to_once_per_turn_and_reset_by_begin_turn(tmp_path):
    runtime = _runtime(tmp_path)
    data = runtime.run.state.data
    provider = build_plan_mode_provider(lambda: data)

    first = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "first entry"}))
    assert first.status == "ok"
    data.pop(PLAN_ENTER_REQUEST_KEY, None)  # simulate plan_enter consuming the request

    second = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "second entry"}))
    assert second.status == "denied"
    assert "already entered this turn" in second.text
    assert second.stop_batch is True
    assert PLAN_ENTER_REQUEST_KEY not in data

    runtime.begin_turn("next user input")
    third = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "third entry"}))
    assert third.status == "ok"
    assert data[PLAN_ENTER_REQUEST_KEY] == "third entry"


class BatchedAutoPlanLLM:
    """Emits enter_plan_mode and a side-effect tool call in the same batch."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        if "planner sub-agent" in system:
            yield StreamChunk(delta_type="text", text=_draft_decision("Plan\n1. Inspect\n2. Execute"))
        else:
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if "Review result: approved" in text:
                yield StreamChunk(delta_type="text", text="executing approved plan")
            else:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="plan_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=ENTER_PLAN_MODE_TOOL)
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"task": "refactor the module"}')
                yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="write_1")
                yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="write_file")
                yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"path": "out.txt"}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_enter_plan_mode_cancels_same_batch_side_effect_tools():
    calls: list[str] = []
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "refactor the module"}))
    run = Run(id="run_batch_plan", history=history)
    graph = build_plannable_react_graph(
        SingleModelRouter(BatchedAutoPlanLLM()),
        ToolExecutor(_composite_with_plan_mode(run, calls)),
        plan_review_callback=lambda request: PlanReviewResult(action=PlanReviewAction.APPROVE),
    )

    await GraphEngine(max_auto_steps=20).run(graph, run)

    # The batched side-effect tool must never execute before plan review.
    assert not [call for call in calls if call.startswith("write:")]
    canceled = [
        item.content
        for item in run.history.items(kind=HistoryItemKind.TOOL_RESULT)
        if item.content.tool_name == "write_file"
    ]
    assert len(canceled) == 1
    assert canceled[0].result.status == "denied"
    assert canceled[0].result.termination.kind == ToolTerminationKind.CANCELED
    assert "stopped the tool batch" in canceled[0].result.text
    assert "plan_enter" in [step.node_id for step in run.state.steps]
    assert run.state.data["plan"]["status"] == "approved"


class DeniedBatchPlanLLM:
    """Batches enter_plan_mode (denied: entry already used this turn) with a trailing read."""

    def __init__(self):
        self.batches = 0

    async def generate_stream(self, messages, tools=None, **kwargs):
        if self.batches == 0:
            self.batches += 1
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="plan_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=ENTER_PLAN_MODE_TOOL)
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"task": "plan again"}')
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="read_1")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="read_file")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"path": "config.txt"}')
        else:
            yield StreamChunk(delta_type="text", text="proceeding without plan mode")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_enter_plan_mode_denial_still_cancels_same_batch_trailing_tools():
    calls: list[str] = []
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "plan it again"}))
    run = Run(id="run_denied_batch_plan", history=history)
    run.state.data[PLAN_ENTER_USED_KEY] = True  # auto entry already spent this turn
    graph = build_plannable_react_graph(
        SingleModelRouter(DeniedBatchPlanLLM()),
        ToolExecutor(_composite_with_plan_mode(run, calls)),
        plan_review_callback=lambda request: PlanReviewResult(action=PlanReviewAction.APPROVE),
    )

    await GraphEngine(max_auto_steps=20).run(graph, run)

    # The tool description promises unconditionally that calls batched after
    # enter_plan_mode never run; a denial must not let them execute either.
    assert calls == []
    observations = {
        item.content.tool_name: item.content for item in run.history.items(kind=HistoryItemKind.TOOL_RESULT)
    }
    denied = observations[ENTER_PLAN_MODE_TOOL]
    assert denied.result.status == "denied"
    skipped = observations["read_file"]
    assert skipped.result.status == "denied"
    assert skipped.result.termination is not None
    assert skipped.result.termination.kind == ToolTerminationKind.SKIPPED_AFTER_DENIAL
    assert PLAN_ENTER_REQUEST_KEY not in run.state.data
    assert "plan_enter" not in [step.node_id for step in run.state.steps]


def test_begin_turn_drops_stale_plan_entry_request(tmp_path):
    runtime = _runtime(tmp_path)
    data = runtime.run.state.data
    provider = build_plan_mode_provider(lambda: data)
    assert asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "interrupted"})).status == "ok"
    assert data[PLAN_ENTER_REQUEST_KEY] == "interrupted"

    runtime.begin_turn("redirecting user input")

    assert PLAN_ENTER_REQUEST_KEY not in data
    assert PLAN_ENTER_USED_KEY not in data
    # Plan state was never initialized (the run stopped before plan_enter),
    # but the successful "Entering plan mode" tool result stays visible in
    # react context — dropping the request must still leave an exit marker.
    notices = [
        item for item in runtime.history.items(kind=HistoryItemKind.MESSAGE) if item.metadata.node_id == "plan_exit"
    ]
    assert len(notices) == 1
    assert llm_text(notices[0].content).startswith(PLAN_MODE_EXITED_MARKER)
    assert notices[0].metadata.synthetic


def test_plannable_tools_route_prefers_cancel_and_clears_stale_request():
    run = Run(id="run_route", history=HistoryStore())
    run.state.data[PLAN_ENTER_REQUEST_KEY] = "pending task"

    canceled = _plannable_tools_route(run, "tools", NodeResult(outcome="approval_canceled"))
    assert canceled == "human"
    assert PLAN_ENTER_REQUEST_KEY not in run.state.data

    run.state.data[PLAN_ENTER_REQUEST_KEY] = "pending task"
    assert _plannable_tools_route(run, "tools", NodeResult()) == "plan"
    assert _plannable_tools_route(Run(id="run_plain", history=HistoryStore()), "tools", NodeResult()) is None


def test_planner_read_only_view_excludes_enter_plan_mode():
    run = Run(id="run_view", history=HistoryStore())
    provider = _composite_with_plan_mode(run)
    assert ENTER_PLAN_MODE_TOOL in {definition.name for definition in provider.list()}

    planner_view = ReadOnlyPlanningProvider(provider)
    assert ENTER_PLAN_MODE_TOOL not in {definition.name for definition in planner_view.list()}


def test_first_party_assembly_registers_plan_mode_tool_only_with_state_provider(tmp_path):
    without = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    assert ENTER_PLAN_MODE_TOOL not in {definition.name for definition in without.list()}

    with_tool = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)], plan_state_provider=dict)
    )
    assert ENTER_PLAN_MODE_TOOL in {definition.name for definition in with_tool.list()}


@pytest.mark.asyncio
async def test_deferred_handoff_has_no_plan_mode_exited_marker(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("defer me")
    graph = build_plannable_react_graph(
        runtime.model_router,
        runtime.executor,
        plan_review_callback=lambda _request: PlanReviewResult(action=PlanReviewAction.DEFER, feedback="later"),
    )

    await GraphEngine(max_auto_steps=10).run(graph, runtime.run)

    handoffs = [item for item in runtime.history.items() if item.metadata.plan_handoff_status == "deferred"]
    assert handoffs
    # Deferred keeps the plan pending — it is not an exit from plan mode.
    assert PLAN_MODE_EXITED_MARKER not in llm_text(handoffs[0].content)


def test_begin_turn_redirect_appends_plan_mode_exited_notice(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("plan something")
    assert runtime.run.state.data["plan"]["active"] is True

    runtime.begin_turn("actually, just answer a quick question instead")

    assert runtime.run.state.data["plan"]["status"] == "canceled"
    notices = [
        item for item in runtime.history.items(kind=HistoryItemKind.MESSAGE) if item.metadata.node_id == "plan_exit"
    ]
    assert len(notices) == 1
    assert llm_text(notices[0].content).startswith(PLAN_MODE_EXITED_MARKER)
    assert notices[0].metadata.synthetic

    # A turn without an active plan appends no notice.
    runtime.begin_turn("and another ordinary turn")
    notices = [
        item for item in runtime.history.items(kind=HistoryItemKind.MESSAGE) if item.metadata.node_id == "plan_exit"
    ]
    assert len(notices) == 1
