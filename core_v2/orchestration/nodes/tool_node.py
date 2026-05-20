from __future__ import annotations

import json
from core_v2.orchestration.node import NodeContext, NodeResult
from core_v2.runtime.event import EventKind
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.invocation import ToolInvocation
from core_v2.tools.observation import ToolObservation
from core_v2.tools.result import ToolResult


class ToolNode:
    def __init__(self, id: str, executor: ToolExecutor):
        self.id = id
        self.executor = executor

    async def run(self, ctx: NodeContext) -> NodeResult:
        observations: list[ToolObservation] = []
        for tool_call in ctx.state.pending_tool_calls:
            name = tool_call.name
            raw_args = tool_call.arguments or "{}"
            try:
                arguments = json.loads(raw_args)
            except json.JSONDecodeError as exc:
                arguments = {"_raw": raw_args}
                result = ToolResult(
                    status="error",
                    text=f"Invalid JSON arguments for {name}: {exc}",
                    error=str(exc),
                )
            else:
                ctx.emit(EventKind.TOOL_CALL_STARTED, {"name": name, "arguments": arguments})
                result = await self.executor.execute(
                    ToolInvocation(
                        tool_name=name,
                        arguments=arguments,
                        run_id=ctx.run_id,
                        node_id=ctx.node_id,
                        tool_call_id=tool_call.id,
                    )
                )
            event_kind = EventKind.TOOL_DENIED if result.status == "denied" else EventKind.TOOL_CALL_COMPLETED
            ctx.emit(event_kind, {"name": name, "status": result.status, "text": result.text})
            observations.append(
                ToolObservation(
                    tool_call_id=tool_call.id,
                    tool_name=name,
                    arguments=arguments,
                    result=result,
                )
            )
        return NodeResult(tool_observations=observations)
