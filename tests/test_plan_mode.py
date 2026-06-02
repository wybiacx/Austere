from __future__ import annotations

import pytest

from austere.app.frontend import NullFrontend
from austere.app.repl import _handle_command
from austere.app.runners import resume_react_v2, run_plan_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.agents import build_plannable_react_graph
from austere.core.context.builders.adaptive import SUMMARY_HEADER, AdaptiveHistoryBuilder
from austere.core.context.memory_store import MemoryStore
from austere.core.llm import StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.plan import PlanReviewAction, PlanReviewResult, init_plan_state
from austere.core.runtime.run import Run
from austere.core.tools.call import ToolCall
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.policy import PolicyDecision, PolicyRule, PolicySet
from austere.core.tools.providers import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider


class PlanningLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None):
        system = messages[0]["content"]
        self.calls.append((system, messages, tools))
        if "planner sub-agent" in system:
            text = "\n".join(str(message.get("content") or "") for message in messages)
            if not any(message.get("role") == "tool" for message in messages) and "Plan review" not in text:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="read_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="read_file")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"path": "config.toml"}')
            elif "retry" in text:
                yield StreamChunk(delta_type="text", text="Plan v2\n1. Read config\n2. Call API with retry")
            else:
                yield StreamChunk(delta_type="text", text="Plan v1\n1. Read config\n2. Call API")
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class FinalPlanLLM:
    async def generate_stream(self, messages, tools=None):
        system = messages[0]["content"]
        if "planner sub-agent" in system:
            yield StreamChunk(delta_type="text", text="Plan\n1. Inspect\n2. Execute")
        else:
            yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class RecordingPlanReviewFrontend(NullFrontend):
    def __init__(self, action: PlanReviewAction | str):
        self.action = action
        self.requests = []

    async def request_plan_review(self, request):
        self.requests.append(request)
        return PlanReviewResult(action=self.action, feedback="test review response")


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
        "web_search",
        "Search the web.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        lambda query: calls.append(f"network:{query}") or "searched",
        risk=RiskLevel.NETWORK,
    )
    return provider


def _runtime(tmp_path, llm=None, calls: list[str] | None = None) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    runtime.llm = llm or FinalPlanLLM()
    runtime.executor = ToolExecutor(_provider(calls))
    return runtime


@pytest.mark.asyncio
async def test_plan_graph_loops_through_tools_review_feedback_and_approved_react():
    calls: list[str] = []
    memory = MemoryStore()
    memory.append_message(
        {"role": "user", "content": "ship the feature"},
        metadata={"node_id": "plan_request", "run_id": "run_plan"},
    )
    run = Run(id="run_plan", memory=memory)
    run.state.current_node = "plan_draft"
    init_plan_state(run.state, "ship the feature")
    reviews = []

    def review(request):
        reviews.append(request)
        if len(reviews) == 1:
            return PlanReviewResult(action="reject", feedback="add retry logic")
        return PlanReviewResult(action="approve")

    graph = build_plannable_react_graph(PlanningLLM(), ToolExecutor(_provider(calls)), plan_review_callback=review)

    await GraphEngine(max_steps=20).run(graph, run)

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
async def test_planner_only_sees_and_executes_safe_or_readonly_tools(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, calls=calls)
    runtime.begin_plan_turn("inspect safely")
    graph = build_plannable_react_graph(runtime.llm, runtime.executor)
    window = await graph.context_builder.build(runtime.memory, node_id="plan_draft", run_id=runtime.run.id)

    tool_names = [schema["function"]["name"] for schema in window.tools or []]
    assert tool_names == ["read_file"]

    runtime.run.state.current_node = "plan_tools"
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="write_1", name="write_file", arguments='{"path": "x.py"}', raw={})
    ]

    await GraphEngine(max_steps=5).run(graph, runtime.run)

    observations = [
        item.content
        for item in runtime.memory.items()
        if item.metadata.get("node_id") == "plan_tools" and item.metadata.get("tool_name") == "write_file"
    ]
    assert observations[0].result.status == "denied"
    assert observations[0].result.metadata["policy_rule"] == "planner_read_only_tools"
    assert calls == []


@pytest.mark.asyncio
async def test_plan_messages_without_plan_request_fail_closed():
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "ordinary react task"})
    graph = build_plannable_react_graph(FinalPlanLLM(), ToolExecutor(_provider()))

    window = await graph.context_builder.build(memory, node_id="plan_draft", run_id="run_missing_plan")

    assert len(window.messages) == 1
    assert "planner sub-agent" in window.messages[0]["content"]
    assert "ordinary react task" not in str(window.messages)


@pytest.mark.asyncio
async def test_plan_context_includes_prior_visible_history_before_plan_request(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.memory.append_message({"role": "user", "content": "Earlier requirement: keep the CLI stable"})
    runtime.memory.append_message(
        {"role": "assistant", "content": "Acknowledged"},
        metadata={"node_id": "llm", "run_id": runtime.run.id},
    )
    runtime.memory.append_message(
        {"role": "assistant", "content": "old hidden planner draft"},
        metadata={"node_id": "plan_draft", "run_id": runtime.run.id, "plan_internal": True},
    )
    runtime.memory.append_message(
        {"role": "user", "content": "The user approved this previous plan."},
        metadata={
            "node_id": "plan_review",
            "run_id": runtime.run.id,
            "plan_internal": True,
            "react_context": True,
        },
    )
    runtime.begin_plan_turn("plan the next change")
    graph = build_plannable_react_graph(runtime.llm, runtime.executor)

    window = await graph.context_builder.build(runtime.memory, node_id="plan_draft", run_id=runtime.run.id)
    rendered = "\n".join(str(message.get("content") or "") for message in window.messages)

    assert "planner sub-agent" in window.messages[0]["content"]
    assert "Earlier requirement: keep the CLI stable" in rendered
    assert "Acknowledged" in rendered
    assert "The user approved this previous plan." in rendered
    assert "plan the next change" in rendered
    assert "old hidden planner draft" not in rendered


@pytest.mark.asyncio
async def test_plan_context_reuses_adaptive_prior_context_without_react_system(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.memory.append_message({"role": "user", "content": "old detail before summary"})
    runtime.memory.append_summary("<summary>preserve summarized context</summary>")
    runtime.memory.append_message({"role": "user", "content": "new detail after summary"})
    runtime.begin_plan_turn("plan with adaptive context")
    graph = build_plannable_react_graph(
        runtime.llm,
        runtime.executor,
        llm_context=AdaptiveHistoryBuilder(token_budget=200000, system_prompt="REACT SYSTEM"),
    )

    window = await graph.context_builder.build(runtime.memory, node_id="plan_draft", run_id=runtime.run.id)
    rendered = "\n".join(str(message.get("content") or "") for message in window.messages)

    assert window.messages[0]["content"].startswith("You are Austere's planner sub-agent.")
    assert "REACT SYSTEM" not in rendered
    assert SUMMARY_HEADER in rendered
    assert "preserve summarized context" in rendered
    assert "new detail after summary" in rendered
    assert "old detail before summary" not in rendered
    assert "plan with adaptive context" in rendered


@pytest.mark.asyncio
async def test_planner_respects_original_tool_policy_for_readonly_tools():
    calls: list[str] = []
    memory = MemoryStore()
    memory.append_message(
        {"role": "user", "content": "ship the feature"},
        metadata={"node_id": "plan_request", "run_id": "run_policy"},
    )
    run = Run(id="run_policy", memory=memory)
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
    graph = build_plannable_react_graph(PlanningLLM(), ToolExecutor(_provider(calls), policy=policy))

    await GraphEngine(max_steps=10).run(graph, run)

    observations = [
        item.content
        for item in run.memory.items()
        if item.metadata.get("node_id") == "plan_tools" and item.metadata.get("tool_name") == "read_file"
    ]
    assert observations[0].result.status == "denied"
    assert observations[0].result.metadata["policy_rule"] == "deny_read_file"
    assert calls == []


@pytest.mark.asyncio
async def test_react_context_after_approval_filters_plan_internal_history():
    calls: list[str] = []
    memory = MemoryStore()
    memory.append_message(
        {"role": "user", "content": "ship the feature"},
        metadata={"node_id": "plan_request", "run_id": "run_filter"},
    )
    run = Run(id="run_filter", memory=memory)
    run.state.current_node = "plan_draft"
    init_plan_state(run.state, "ship the feature")
    reviews = []

    def review(request):
        reviews.append(request)
        if len(reviews) == 1:
            return PlanReviewResult(action="reject", feedback="add retry logic")
        return PlanReviewResult(action="approve")

    graph = build_plannable_react_graph(PlanningLLM(), ToolExecutor(_provider(calls)), plan_review_callback=review)

    await GraphEngine(max_steps=20).run(graph, run)
    run.memory.append_message(
        {"role": "assistant", "content": "kept despite plan-prefixed node"},
        metadata={"node_id": "plan_external", "run_id": run.id},
    )
    window = await graph.context_builder.build(run.memory, node_id="llm", run_id=run.id)
    rendered = "\n".join(str(message.get("content") or "") for message in window.messages)

    assert "The user approved this plan" in rendered
    assert "Plan v2" in rendered
    assert "Plan v1" not in rendered
    assert "add retry logic" not in rendered
    assert "kept despite plan-prefixed node" in rendered
    assert [message for message in window.messages if message.get("role") == "tool"] == []


def test_plan_pending_tool_cancellation_records_plan_tool_node(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("inspect safely")
    runtime.run.state.current_node = "plan_tools"
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="read_1", name="read_file", arguments='{"path": "config.toml"}', raw={})
    ]

    runtime.begin_turn("redirect away")

    observations = [
        item
        for item in runtime.memory.items()
        if item.kind == "tool_result" and item.metadata.get("tool_name") == "read_file"
    ]
    assert observations[0].metadata["node_id"] == "plan_tools"
    assert observations[0].metadata["plan_internal"] is True


def test_begin_plan_turn_sets_plan_state_and_plan_entry(tmp_path):
    runtime = _runtime(tmp_path)

    run = runtime.begin_plan_turn("draft a migration plan")

    assert run.state.current_node == "plan_draft"
    assert run.state.data["plan"]["request"] == "draft a migration plan"
    metadata = list(runtime.memory.items())[-1].metadata
    assert metadata["node_id"] == "plan_request"
    assert metadata["plan_internal"] is True


@pytest.mark.asyncio
async def test_headless_plan_command_cancels_at_review(tmp_path):
    runtime = _runtime(tmp_path)

    await _handle_command("/plan draft a release plan", runtime, NullFrontend())

    assert runtime.run.state.done is True
    assert runtime.run.state.current_node is None
    assert runtime.run.state.data["plan"]["current"] == "Plan\n1. Inspect\n2. Execute"
    assert runtime.run.state.data["plan"]["status"] == "canceled"
    assert runtime.run.state.data["plan"]["cancel_reason"] == "plan review unavailable"


@pytest.mark.asyncio
async def test_plan_review_defer_pauses_at_review_with_current_plan(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("defer this plan")

    graph = build_plannable_react_graph(
        runtime.llm,
        runtime.executor,
        plan_review_callback=lambda _request: PlanReviewResult(
            action=PlanReviewAction.DEFER,
            feedback="user pressed escape",
        ),
    )
    await GraphEngine(max_steps=10).run(graph, runtime.run)

    assert runtime.run.state.done is False
    assert runtime.run.state.current_node == "plan_review"
    assert runtime.run.state.data["plan"]["status"] == "review"
    assert runtime.run.state.data["plan"]["current"] == "Plan\n1. Inspect\n2. Execute"
    assert runtime.can_resume() is True


@pytest.mark.asyncio
async def test_resume_deferred_plan_review_displays_same_plan_after_reload(tmp_path):
    runtime = _runtime(tmp_path)
    first_frontend = RecordingPlanReviewFrontend(PlanReviewAction.DEFER)

    await run_plan_v2(runtime, "draft a release plan", first_frontend)
    saved = runtime.save_run()

    restored = _runtime(tmp_path)
    restored.load_run(saved.run_id)
    resume_frontend = RecordingPlanReviewFrontend(PlanReviewAction.DEFER)

    await resume_react_v2(restored, resume_frontend)

    assert first_frontend.requests[0].plan_text == "Plan\n1. Inspect\n2. Execute"
    assert resume_frontend.requests[0].plan_text == first_frontend.requests[0].plan_text
    assert restored.run.state.done is False
    assert restored.run.state.current_node == "plan_review"


@pytest.mark.asyncio
async def test_plan_review_cancel_marks_plan_canceled_and_stops(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("cancel this plan")

    graph = build_plannable_react_graph(
        runtime.llm,
        runtime.executor,
        plan_review_callback=lambda _request: PlanReviewResult(
            action=PlanReviewAction.CANCEL,
            feedback="user pressed escape",
        ),
    )
    await GraphEngine(max_steps=10).run(graph, runtime.run)

    assert runtime.run.state.done is True
    assert runtime.run.state.current_node is None
    assert runtime.run.state.data["plan"]["status"] == "canceled"
    assert runtime.run.state.data["plan"]["cancel_reason"] == "user pressed escape"
    assert runtime.can_resume() is False
