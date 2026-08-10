from __future__ import annotations

from austere.core.context import HistoryStore
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult


def _tool_call(call_id: str, name: str = "calc") -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": "{}"},
    }


def _tool_observation(call_id: str, name: str = "calc", text: str = "4") -> ToolObservation:
    return ToolObservation(
        tool_call_id=call_id,
        tool_name=name,
        arguments={},
        result=ToolResult(status="ok", text=text),
    )


async def _adaptive_window(store: HistoryStore):
    builder = AdaptiveHistoryBuilder(token_budget=10000)
    return await builder.build(store, node_id="test", run_id="r1")
