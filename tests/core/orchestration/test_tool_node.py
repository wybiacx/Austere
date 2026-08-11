from __future__ import annotations

import asyncio
import json

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import InterruptReason, InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


@pytest.mark.asyncio
async def test_tool_node_user_stop_preserves_completed_and_cancels_pending_tools():
    provider = LocalToolProvider()
    slow_started = asyncio.Event()

    async def slow_tool(command: str) -> str:
        slow_started.set()
        await asyncio.sleep(30)
        return command

    provider.register(
        "fast",
        "Fast tool.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: f"done {command}",
    )
    provider.register(
        "slow",
        "Slow tool.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        slow_tool,
    )
    provider.register(
        "later",
        "Later tool.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: command,
    )

    run = Run(id="run-stop-tools", history=HistoryStore())
    run.state.pending_tool_calls = [
        ToolCall(id="call_fast", name="fast", arguments='{"command": "one"}'),
        ToolCall(id="call_slow", name="slow", arguments='{"command": "two"}'),
        ToolCall(id="call_later", name="later", arguments='{"command": "three"}'),
    ]
    node = ToolNode("tools", ToolExecutor(provider))
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-tools",
        node_id="tools",
        emit=lambda _kind, _payload: None,
    )

    task = asyncio.create_task(node.run(ctx))
    await slow_started.wait()
    run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    run.state.data[InterruptStateKey.CANCEL_REASON.value] = InterruptReason.USER_STOP.value
    task.cancel()

    result = await task

    assert result.stop is True
    assert [observation.tool_call_id for observation in result.tool_observations] == [
        "call_fast",
        "call_slow",
        "call_later",
    ]
    assert result.tool_observations[0].result.status == "ok"
    assert result.tool_observations[1].result.status == "denied"
    assert result.tool_observations[2].result.status == "denied"
    assert result.tool_observations[1].result.termination is not None
    assert result.tool_observations[1].result.termination.reason == InterruptReason.USER_STOP.value


@pytest.mark.asyncio
async def test_tool_node_started_event_includes_display_arguments(tmp_path):
    output_path = str(tmp_path / "output.txt")
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read file.",
        {"type": "object", "properties": {"file_path": {"type": "string"}}},
        lambda file_path: "contents",
    )
    executor = ToolExecutor(
        provider,
        display_path_mapper=lambda path: "austere://tool-output/output.txt" if path == output_path else None,
    )
    events = []
    run = Run(id="run-display", history=HistoryStore())
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="read_file", arguments=json.dumps({"file_path": output_path}))
    ]
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-display",
        node_id="tools",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    await ToolNode("tools", executor).run(ctx)

    started_payload = next(payload for kind, payload in events if kind == EventKind.TOOL_CALL_STARTED)
    assert started_payload["arguments"] == {"file_path": output_path}
    assert started_payload["display_arguments"] == {"file_path": "austere://tool-output/output.txt"}
