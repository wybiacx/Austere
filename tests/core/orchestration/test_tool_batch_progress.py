from __future__ import annotations

import pytest

from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import Graph
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.tool_recovery import RECOVERED_TOOL_STOP_AFTER_BATCH_KEY
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult, ToolTerminationKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import InMemoryToolInvocationJournal
from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet
from austere.core.tools.providers.local import LocalToolProvider


@pytest.mark.asyncio
@pytest.mark.parametrize("journal_enabled", [False, True])
async def test_started_without_result_is_not_retried(journal_enabled):
    effects = []
    provider = LocalToolProvider()
    provider.register("effect", "effect", {"type": "object"}, lambda: effects.append("x") or "x")
    provider.register("tail", "tail", {"type": "object"}, lambda: effects.append("y") or "y")

    class FailingAfterInvoke(ToolExecutor):
        async def _invoke_provider(self, invocation, **kwargs):
            result = await super()._invoke_provider(invocation, **kwargs)
            if invocation.tool_name == "effect":
                raise RuntimeError("lost result after invocation")
            return result

    journal = InMemoryToolInvocationJournal() if journal_enabled else None
    executor = FailingAfterInvoke(provider, journal=journal)
    run = Run(id="partial", history=HistoryStore())
    run.state.pending_tool_calls = [
        ToolCall(arguments="{}", id="a", name="effect"),
        ToolCall(arguments="{}", id="b", name="tail"),
    ]
    graph = Graph(nodes={"tools": ToolNode("tools", executor)}, entry="tools")
    engine = GraphEngine()
    with pytest.raises(RuntimeError, match="lost result after invocation"):
        await engine.run(graph, run)
    assert effects == ["x"]
    assert [c.id for c in run.state.pending_tool_calls] == ["b"]
    [observation] = run.state.steps[-1].output.tool_observations
    assert observation.invocation_id
    assert observation.result.termination.kind == ToolTerminationKind.INTERRUPTED_AFTER_START
    await engine.run(graph, run)
    assert effects == ["x", "y"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_after_batch", [False, True])
async def test_partial_artifacts_are_landed_once_and_original_error_survives(stop_after_batch):
    provider = LocalToolProvider()
    artifact = Artifact(name="note", content=b"payload")
    provider.register("artifact", "artifact", {"type": "object"}, lambda: ToolResult(status="ok", artifacts=[artifact]))
    provider.register("write", "write", {"type": "object"}, lambda: "done", risk=RiskLevel.WRITES_FS)
    failure = ValueError("approval unavailable")
    calls = 0

    async def approve(invocation):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise failure
        return True

    policy = PolicySet([PolicyRule(decision=PolicyDecision.REQUIRE_APPROVAL, tool_names=frozenset({"write"}))])
    executor = ToolExecutor(provider, policy=policy, approval_callback=approve)
    run = Run(id="artifacts", history=HistoryStore())
    if stop_after_batch:
        run.state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = ["tools"]
    run.state.pending_tool_calls = [
        ToolCall(arguments="{}", id="a", name="artifact"),
        ToolCall(arguments="{}", id="b", name="write"),
    ]
    graph = Graph(nodes={"tools": ToolNode("tools", executor)}, entry="tools")
    with pytest.raises(ValueError) as caught:
        await GraphEngine().run(graph, run)
    assert caught.value is failure
    if stop_after_batch:
        assert run.state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] == ["tools"]
    [observation] = run.state.steps[-1].output.tool_observations
    assert isinstance(observation.result.artifacts[0], ArtifactRef)
    assert run.artifacts.get(artifact.id).content == b"payload"
    await GraphEngine().run(graph, run)
    assert len(run.artifacts.list()) == 1
    assert len(list(run.history.items(kind=HistoryItemKind.TOOL_RESULT))) == 2


@pytest.mark.asyncio
async def test_terminal_journal_control_survives_audit_failure():
    provider = LocalToolProvider()
    effects = []
    provider.register("stop", "stop", {"type": "object"}, lambda: ToolResult(status="ok", stop_batch=True))
    provider.register("tail", "tail", {"type": "object"}, lambda: effects.append("unexpected") or "bad")
    executor = ToolExecutor(provider, journal=InMemoryToolInvocationJournal())
    run = Run(id="terminal", history=HistoryStore())
    run.state.pending_tool_calls = [
        ToolCall(arguments="{}", id="a", name="stop"),
        ToolCall(arguments="{}", id="b", name="tail"),
    ]
    graph = Graph(nodes={"tools": ToolNode("tools", executor)}, entry="tools")

    def fail_audit(event):
        if event.kind == EventKind.TOOL_CALL_COMPLETED:
            raise RuntimeError("audit failed")

    with pytest.raises(RuntimeError, match="audit failed"):
        await GraphEngine().run(graph, run, on_event=fail_audit)
    assert run.state.pending_tool_calls == []
    assert [o.result.status for o in run.state.steps[-1].output.tool_observations] == ["ok", "denied"]
    await GraphEngine().run(graph, run)
    assert effects == []
