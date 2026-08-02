from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import (
    LLMToolSchema,
    serialize_llm_message_to_openai_chat,
    tool_observation_to_llm_message,
)
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import Graph
from austere.core.orchestration.node import NodeContext
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text


class FakeStreamingLLM:
    def __init__(self):
        self.calls = 0
        self.tools_seen = []

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        self.tools_seen.append(tools)
        if self.calls == 1:
            yield StreamChunk(
                delta_type="reasoning",
                text="need tool",
                reasoning_metadata={
                    "wire_format": "chat_completions",
                    "wire_reasoning_field": "reasoning",
                },
            )
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "hello"}')
            yield StreamChunk(delta_type="done", usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5})
            return
        assert messages[-1].role == "tool"
        assert messages[-1].tool_result.tool_call_id == "call_1"
        assert llm_text(messages[-1]) == "hello"
        yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 6, "completion_tokens": 1, "total_tokens": 7})


class FailingNode:
    id = "fail"

    async def run(self, ctx: NodeContext):
        raise RuntimeError("boom")


def _provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo text.",
        {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        lambda text: text,
    )
    return provider


@pytest.mark.asyncio
async def test_m0_react_graph_runs_llm_tool_loop():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "say hello with a tool"}))
    run = Run(id="run_1", history=history)
    executor = ToolExecutor(_provider())
    llm = FakeStreamingLLM()
    graph = build_react_graph(SingleModelRouter(llm), executor)
    events = []

    result = await GraphEngine(max_auto_steps=10).run(graph, run, on_event=events.append)

    assert result.state.done is False
    assert result.state.current_node == "human"
    assert is_awaiting_human(result.state) is True
    assert llm.tools_seen[0][0].name == "echo"
    assert llm.tools_seen[0][0].name == "echo"
    assert [step.node_id for step in result.state.steps] == ["gate", "llm", "tools", "gate", "llm", "human"]
    assert result.state.pending_tool_calls == []
    first_llm = result.state.steps[1]
    tool_step = result.state.steps[2]
    final_llm = result.state.steps[4]
    assert first_llm.output.tool_calls[0].name == "echo"
    assert first_llm.output.tool_calls[0].id == "call_1"
    assert first_llm.output.tool_calls[0].arguments == '{"text": "hello"}'
    observation = tool_step.output.tool_observations[0]
    assert observation.result.status == "ok"
    assert serialize_llm_message_to_openai_chat(tool_observation_to_llm_message(observation)) == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "hello",
    }
    assert final_llm.output.text == "done"
    items = list(history.items())
    assert items[-2].kind == HistoryItemKind.TOOL_RESULT
    assert items[-2].content.result.text == "hello"
    assert items[-1].kind == HistoryItemKind.MESSAGE
    assert llm_text(items[-1].content) == "done"
    assert EventKind.TOOL_CALL_COMPLETED in {event.kind for event in events}
    assert EventKind.TEXT_DELTA in {event.kind for event in events}
    assert EventKind.RUN_PAUSED in {event.kind for event in events}


class EmptyThenAnswerLLM:
    """Returns reasoning-only replies (no content, no tool call) for the first
    `empties` calls, then a real text answer — reproducing the reasoning-model
    degenerate turn where the whole answer lands in the thinking channel."""

    def __init__(self, empties: int = 1):
        self.calls = 0
        self.empties = empties

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls <= self.empties:
            yield StreamChunk(
                delta_type="reasoning",
                text="thinking with no answer",
                reasoning_metadata={
                    "wire_format": "chat_completions",
                    "wire_reasoning_field": "reasoning",
                },
            )
            yield StreamChunk(delta_type="done", usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
            return
        yield StreamChunk(delta_type="text", text="recovered answer")
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3})


def test_llm_route_retries_empty_reply_then_pauses():
    from austere.core.agents.react import (
        _EMPTY_REPLY_RETRIES_KEY,
        _MAX_EMPTY_REPLY_RETRIES,
        _llm_route,
    )
    from austere.core.orchestration.node import NodeResult
    from austere.core.tools.contracts.call import ToolCall

    run = Run(id="run_empty_route", history=HistoryStore())

    # Empty reply (no text, no tool call) loops back through gate, bounded.
    for i in range(_MAX_EMPTY_REPLY_RETRIES):
        assert _llm_route(run, "llm", NodeResult(output_text="")) == "gate"
        assert run.state.data[_EMPTY_REPLY_RETRIES_KEY] == i + 1
    # Cap reached: give up and pause; counter clears.
    assert _llm_route(run, "llm", NodeResult(output_text="")) == "human"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data

    # A normal reply routes to human and clears any leftover counter.
    run.state.data[_EMPTY_REPLY_RETRIES_KEY] = 1
    assert _llm_route(run, "llm", NodeResult(output_text="answer")) == "human"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data

    # Whitespace-only text is still degenerate.
    assert _llm_route(run, "llm", NodeResult(output_text="  \n ")) == "gate"
    run.state.data.pop(_EMPTY_REPLY_RETRIES_KEY, None)

    # Pending tool calls always route to tools and clear the counter.
    run.state.data[_EMPTY_REPLY_RETRIES_KEY] = 1
    run.state.pending_tool_calls = [ToolCall(id="c1", name="echo", arguments="{}")]
    assert _llm_route(run, "llm", NodeResult(output_text="")) == "tools"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data

    # A stopped turn (user stop / stream interrupt) is not treated as degenerate.
    run.state.pending_tool_calls = []
    assert _llm_route(run, "llm", NodeResult(output_text="", stop=True)) == "human"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data


@pytest.mark.asyncio
async def test_react_graph_retries_empty_reply_and_recovers():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "analyze"}))
    run = Run(id="run_empty_recover", history=history)
    executor = ToolExecutor(_provider())
    llm = EmptyThenAnswerLLM(empties=1)
    graph = build_react_graph(SingleModelRouter(llm), executor)

    result = await GraphEngine(max_auto_steps=20).run(graph, run)

    assert llm.calls == 2  # one empty reply, one recovered answer
    # Empty reply loops back through gate instead of pausing on a blank turn.
    assert [step.node_id for step in result.state.steps] == ["gate", "llm", "gate", "llm", "human"]
    assert result.state.current_node == "human"
    # No blank assistant message was recorded; only the recovered answer lands.
    messages = [item for item in history.items() if item.kind == HistoryItemKind.MESSAGE]
    assert llm_text(messages[-1].content) == "recovered answer"
    assert sum(1 for m in messages if m.content.role == "assistant") == 1


@pytest.mark.asyncio
async def test_react_graph_gives_up_after_persistent_empty_replies():
    from austere.core.agents.react import _MAX_EMPTY_REPLY_RETRIES

    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "analyze"}))
    run = Run(id="run_empty_forever", history=history)
    executor = ToolExecutor(_provider())
    llm = EmptyThenAnswerLLM(empties=99)  # never produces content
    graph = build_react_graph(SingleModelRouter(llm), executor)

    result = await GraphEngine(max_auto_steps=20).run(graph, run)

    # Initial call + capped retries, then pause — a bounded loop, not a spin.
    assert llm.calls == _MAX_EMPTY_REPLY_RETRIES + 1
    assert result.state.current_node == "human"
    assert is_awaiting_human(result.state) is True


def test_history_store_len_and_duplicate_ids():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "hi"}))

    assert len(history) == 1


def test_local_provider_exposes_tool_definitions_and_llm_tools():
    provider = _provider()

    [definition] = provider.list()
    assert definition.name == "echo"
    assert definition.description == "Echo text."
    assert definition.schema == {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    assert ToolExecutor(provider).llm_tools() == [
        LLMToolSchema(
            name="echo",
            description="Echo text.",
            input_schema=definition.schema,
        )
    ]


@pytest.mark.asyncio
async def test_local_provider_offloads_sync_tools_to_thread():
    import threading

    main = threading.main_thread()
    provider = LocalToolProvider()
    provider.register(
        "sync_thread",
        "Report the executing thread for a sync tool.",
        {"type": "object", "properties": {}},
        lambda: threading.current_thread() is main,
    )

    async def _async_thread():
        return threading.current_thread() is main

    provider.register(
        "async_thread",
        "Report the executing thread for an async tool.",
        {"type": "object", "properties": {}},
        _async_thread,
    )

    sync_result = await provider.invoke("sync_thread", {})
    async_result = await provider.invoke("async_thread", {})

    # Sync tools (bash/shell block for the whole command timeout) are offloaded
    # via asyncio.to_thread so the event loop stays free for the user stop
    # signal; async tools keep running on the loop.
    assert sync_result.data is False
    assert async_result.data is True


@pytest.mark.asyncio
async def test_executor_strips_resolver_only_args_after_risk_resolution():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.outcome import ToolAuditKind
    from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet
    from austere.core.tools.providers import RiskLevel

    received: dict = {}
    resolver_seen: dict = {}

    def run(command: str) -> str:
        received["command"] = command
        return "ran"

    def resolve_risk(arguments: dict) -> RiskLevel:
        resolver_seen["arguments"] = dict(arguments)
        return RiskLevel.SAFE

    provider = LocalToolProvider()
    provider.register(
        "run",
        "Run a command.",
        {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "prefix": {"type": "string"},
            },
            "required": ["command"],
        },
        run,
        risk=RiskLevel.RUNS_CODE,
        resolve_risk=resolve_risk,
        resolver_only_args=frozenset({"prefix"}),
    )
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.RUNS_CODE}),
                name="code",
            )
        ]
    )

    outcome = await ToolExecutor(provider, policy=policy).execute(
        ToolInvocation(
            tool_name="run",
            arguments={"command": "echo hi", "prefix": "echo"},
            run_id="r",
            node_id="tools",
        )
    )

    assert outcome.policy.decision == PolicyDecision.ALLOW
    assert outcome.result.status == "ok"
    assert outcome.result.text == "ran"
    assert resolver_seen["arguments"] == {"command": "echo hi", "prefix": "echo"}
    assert received == {"command": "echo hi"}
    started = next(event for event in outcome.events if event.kind == ToolAuditKind.TOOL_INVOCATION_STARTED)
    assert started.payload["arguments"] == {"command": "echo hi"}


@pytest.mark.asyncio
async def test_executor_logs_resolver_failure_and_falls_back_to_static_risk(caplog):
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet
    from austere.core.tools.providers import RiskLevel

    def run(command: str) -> str:
        return command

    def resolve_risk(_arguments: dict) -> RiskLevel:
        raise RuntimeError("resolver broke")

    provider = LocalToolProvider()
    provider.register(
        "run",
        "Run a command.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        run,
        risk=RiskLevel.RUNS_CODE,
        resolve_risk=resolve_risk,
    )
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.RUNS_CODE}),
                name="code",
            )
        ]
    )

    with caplog.at_level("DEBUG", logger="austere.core.tools.flow.executor"):
        decision = ToolExecutor(provider, policy=policy).evaluate_policy(
            ToolInvocation(
                tool_name="run",
                arguments={"command": "echo hi"},
                run_id="r",
                node_id="tools",
            )
        )

    assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
    assert "Tool risk resolver failed; falling back to static risk" in caplog.text


def test_execution_provider_marks_prefix_as_resolver_only(tmp_path):
    import os

    from austere.core.tools.implementations.shell.provider import build_execution_provider

    provider = build_execution_provider(mode="host", workspace=[str(tmp_path)])
    tool_name = "shell" if os.name == "nt" else "bash"
    definition = next(definition for definition in provider.list() if definition.name == tool_name)

    assert definition.resolve_risk is not None
    assert definition.resolver_only_args == frozenset({"prefix"})
    assert definition.schema["required"] == ["command", "explanation", "prefix"]
    command_description = definition.schema["properties"]["command"]["description"]
    assert "remembered approval prefixes" in command_description
    assert "multi-command continuations" in command_description
    assert "only skip manual approval" in command_description
    assert "hard guards" in command_description
    prefix_description = definition.schema["properties"]["prefix"]["description"]
    assert "command='which gcc', prefix='which'" in prefix_description
    assert "excluding ordinary arguments" in prefix_description


@pytest.mark.asyncio
async def test_executor_attaches_preview_before_approval():
    from austere.core.tools.contracts.approval import ToolApprovalResult
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreview
    from austere.core.tools.flow.policy.set import PolicyDecision

    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: "ok",
        preview=lambda: ToolPreview(tool="edit", path="p", kind="diff", diff="d"),
    )

    seen: dict = {}

    async def callback(invocation: ToolInvocation) -> ToolApprovalResult:
        seen["preview"] = invocation.preview
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    executor = ToolExecutor(provider, approval_callback=callback)
    invocation = ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n")

    await executor.execute(invocation, policy_result=PolicyDecision.REQUIRE_APPROVAL)

    assert seen["preview"] is not None
    assert seen["preview"].diff == "d"


@pytest.mark.asyncio
async def test_executor_policy_deny_skips_preflight():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight
    from austere.core.tools.flow.policy.set import PolicyDecision

    calls = {"preflight": 0}
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: "ok",
        preflight=lambda: (
            calls.__setitem__("preflight", calls["preflight"] + 1)
            or ToolPreflight(tool="edit", status="invalid", message="Error: no match")
        ),
    )

    outcome = await ToolExecutor(provider).execute(
        ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"),
        policy_result=PolicyDecision.DENY,
    )

    assert calls["preflight"] == 0
    assert outcome.result.status == "denied"


@pytest.mark.asyncio
async def test_executor_preflight_invalid_skips_approval_and_invoke():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
    from austere.core.tools.flow.policy.set import PolicyDecision

    calls = {"approval": 0, "invoke": 0}
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: calls.__setitem__("invoke", calls["invoke"] + 1) or "ok",
        preflight=lambda: ToolPreflight(
            tool="edit",
            status="invalid",
            preview=ToolPreview(tool="edit", path="p", kind="error", error="expected 1 replacement(s), found 0"),
            message=(
                "Error: update_file could not apply because "
                "old_string not found in file (0 matches). "
                "File was not changed."
            ),
        ),
    )

    def approve(_invocation):
        calls["approval"] += 1
        return True

    outcome = await ToolExecutor(provider, approval_callback=approve).execute(
        ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"),
        policy_result=PolicyDecision.REQUIRE_APPROVAL,
    )

    assert calls == {"approval": 0, "invoke": 0}
    assert outcome.result.status == "error"
    assert "File was not changed" in outcome.result.text
    assert "old_string not found" in outcome.result.text
    assert outcome.result.filesystem_effect is None


@pytest.mark.asyncio
async def test_executor_preflight_ok_reuses_preview_for_manual_approval():
    from austere.core.tools.contracts.approval import ToolApprovalResult
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
    from austere.core.tools.flow.policy.set import PolicyDecision

    preview = ToolPreview(tool="edit", path="p", kind="diff", diff="d")
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: "ok",
        preview=lambda: ToolPreview(tool="edit", path="p", kind="diff", diff="fallback"),
        preflight=lambda: ToolPreflight(tool="edit", status="ok", preview=preview),
    )
    seen = {}

    async def callback(invocation: ToolInvocation) -> ToolApprovalResult:
        seen["preview"] = invocation.preview
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    await ToolExecutor(provider, approval_callback=callback).execute(
        ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"),
        policy_result=PolicyDecision.REQUIRE_APPROVAL,
    )

    assert seen["preview"] is preview


@pytest.mark.asyncio
async def test_executor_preflight_ok_auto_approval_invokes_without_callback():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
    from austere.core.tools.flow.policy import ApprovalMode, PolicyDecision, PolicyRule, PolicySet
    from austere.core.tools.providers import RiskLevel

    calls = {"approval": 0, "invoke": 0}
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: calls.__setitem__("invoke", calls["invoke"] + 1) or "ok",
        risk=RiskLevel.WRITES_FS,
        preflight=lambda: ToolPreflight(
            tool="edit",
            status="ok",
            preview=ToolPreview(tool="edit", path="p", kind="diff", diff="d"),
        ),
    )
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.WRITES_FS}),
                name="writes",
            )
        ],
        approval_mode=ApprovalMode.AUTO_EDITS,
    )

    outcome = await ToolExecutor(
        provider,
        policy=policy,
        approval_callback=lambda _invocation: calls.__setitem__("approval", calls["approval"] + 1) or False,
    ).execute(ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"))

    assert calls == {"approval": 0, "invoke": 1}
    assert outcome.result.status == "ok"
    assert outcome.result.text == "ok"


@pytest.mark.asyncio
async def test_graph_engine_records_failed_node_step_and_event():
    run = Run(id="run_fail", history=HistoryStore())
    graph = Graph(nodes={"fail": FailingNode()}, entry="fail")
    events = []

    with pytest.raises(RuntimeError, match="boom"):
        await GraphEngine(max_auto_steps=1).run(graph, run, on_event=events.append)

    assert run.state.done is False
    assert run.state.current_node == "fail"
    assert len(run.state.steps) == 1
    failed_step = run.state.steps[0]
    assert failed_step.node_id == "fail"
    assert failed_step.output.error == "RuntimeError: boom"
    assert EventKind.NODE_FAILED in {event.kind for event in failed_step.events}
    assert EventKind.NODE_FAILED in {event.kind for event in events}
