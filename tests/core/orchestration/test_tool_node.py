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
from austere.core.tools.flow.journal import InMemoryToolInvocationJournal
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
async def test_tool_node_user_stop_emits_a_completion_for_the_running_call():
    """取消也要给前端一个结局。

    STARTED 已经告诉前端这次调用在跑;不补收口事件,长跑工具(bash / explore)
    被扣住的 call block 就会在轮次末尾裸落 scrollback——既没有结局也没有原因。
    批次里其余调用从未 STARTED,不欠前端任何事件。
    """
    provider = LocalToolProvider()
    slow_started = asyncio.Event()

    async def slow_tool(command: str) -> str:
        slow_started.set()
        await asyncio.sleep(30)
        return command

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

    events: list[tuple[EventKind, dict]] = []
    run = Run(id="run-stop-event", history=HistoryStore())
    run.state.pending_tool_calls = [
        ToolCall(id="call_slow", name="slow", arguments='{"command": "two"}'),
        ToolCall(id="call_later", name="later", arguments='{"command": "three"}'),
    ]
    # 真实 journal(生产装配)才会记下 STARTED,取消因此是「可能已经执行」的
    # error 而不是从未开跑的 denied——两种结局走同一个 completed 工厂。
    node = ToolNode("tools", ToolExecutor(provider, journal=InMemoryToolInvocationJournal()))
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-tools",
        node_id="tools",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    task = asyncio.create_task(node.run(ctx))
    await slow_started.wait()
    run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    run.state.data[InterruptStateKey.CANCEL_REASON.value] = InterruptReason.USER_STOP.value
    task.cancel()

    result = await task

    terminal = [payload for kind, payload in events if kind is EventKind.TOOL_CALL_COMPLETED]
    assert [payload["name"] for payload in terminal] == ["slow"]
    assert terminal[0]["status"] == "error"
    assert terminal[0]["termination"]["reason"] == InterruptReason.USER_STOP.value
    # 事件正文与模型看到的 observation 同源,不是另写一份说辞。
    assert terminal[0]["text"] == result.tool_observations[0].result.text
    assert terminal[0]["invocation_id"] == result.tool_observations[0].invocation_id
    assert result.tool_observations[0].invocation_id
    assert result.tool_observations[1].invocation_id == ""


@pytest.mark.asyncio
async def test_tool_node_user_stop_before_start_ends_the_call_as_denied():
    """另一半分支:被取消时这次调用还没开跑(journal 记录不是 STARTED)。

    结局是 denied 而不是 error,而 completed() 按 status 分流,所以前端收到的是
    TOOL_DENIED——走的是拒绝渲染,不是合并块。两条分支都必须给出一个结局事件,
    否则被扣住的 call block 依然无人收口。
    """
    provider = LocalToolProvider()
    slow_started = asyncio.Event()

    async def slow_tool() -> str:
        slow_started.set()
        await asyncio.sleep(30)
        return "done"

    provider.register("slow", "Slow tool.", {"type": "object", "properties": {}}, slow_tool)

    events: list[tuple[EventKind, dict]] = []
    run = Run(id="run-stop-denied", history=HistoryStore())
    run.state.pending_tool_calls = [ToolCall(id="call_slow", name="slow", arguments="{}")]
    # 默认的 null journal(非 SQLite 装配)从不记录 STARTED,取消因此永远落在
    # 这条分支上;真实 journal 里,在策略/审批阶段被打断也是同一条。
    node = ToolNode("tools", ToolExecutor(provider))
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-tools",
        node_id="tools",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    task = asyncio.create_task(node.run(ctx))
    await slow_started.wait()
    run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    run.state.data[InterruptStateKey.CANCEL_REASON.value] = InterruptReason.USER_STOP.value
    task.cancel()

    result = await task

    assert result.tool_observations[0].result.status == "denied"
    assert EventKind.TOOL_CALL_COMPLETED not in [kind for kind, _ in events]
    denied = [payload for kind, payload in events if kind is EventKind.TOOL_DENIED]
    assert [payload["name"] for payload in denied] == ["slow"]
    assert denied[0]["text"] == result.tool_observations[0].result.text
    assert denied[0]["invocation_id"] == result.tool_observations[0].invocation_id
    assert result.tool_observations[0].invocation_id
    assert InterruptReason.USER_STOP.value in denied[0]["text"]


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
