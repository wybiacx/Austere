from __future__ import annotations

from austere.core.context.history_store import HistoryStore
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers import (
    RiskLevel,
)
from austere.core.tools.providers.local import LocalToolProvider


def _provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        "bash",
        "Run a command.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        lambda command: f"ran {command}",
        risk=RiskLevel.RUNS_CODE,
    )
    provider.register(
        "echo",
        "Echo text.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        lambda command: command,
    )
    return provider


async def _run_single_tool_node(
    executor: ToolExecutor,
    *,
    run_id: str = "run-journal",
    step_id: str = "step-tools",
    tool_name: str = "echo",
    arguments: str = '{"command": "hello"}',
):
    run = Run(id=run_id, history=HistoryStore())
    run.state.pending_tool_calls = [ToolCall(id="call_1", name=tool_name, arguments=arguments)]
    node = ToolNode("tools", executor)
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id=step_id,
        node_id="tools",
        emit=lambda _kind, _payload: None,
    )
    return await node.run(ctx)
