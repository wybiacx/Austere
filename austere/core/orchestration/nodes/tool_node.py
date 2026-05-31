from __future__ import annotations

import json

from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.observation import ToolObservation
from austere.core.tools.outcome import ToolAuditEvent, ToolAuditKind
from austere.core.tools.result import ToolResult

_AUDIT_TO_EVENT: dict[ToolAuditKind, EventKind] = {
    ToolAuditKind.POLICY_DECIDED: EventKind.POLICY_DECIDED,
    ToolAuditKind.APPROVAL_REQUIRED: EventKind.APPROVAL_REQUIRED,
    ToolAuditKind.TOOL_DENIED: EventKind.TOOL_DENIED,
    ToolAuditKind.TOOL_CALL_COMPLETED: EventKind.TOOL_CALL_COMPLETED,
    ToolAuditKind.TOOL_INVOCATION_STARTED: EventKind.TOOL_INVOCATION_STARTED,
    ToolAuditKind.TOOL_INVOCATION_COMPLETED: EventKind.TOOL_INVOCATION_COMPLETED,
    ToolAuditKind.TOOL_INVOCATION_FAILED: EventKind.TOOL_INVOCATION_FAILED,
}


class ToolNode:
    def __init__(self, id: str, executor: ToolExecutor):
        self.id = id
        self.executor = executor

    async def run(self, ctx: NodeContext) -> NodeResult:
        observations: list[ToolObservation] = []
        stop_after_batch = False
        tool_calls = list(ctx.state.pending_tool_calls)
        for index, tool_call in enumerate(tool_calls):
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
                ctx.emit(
                    EventKind.TOOL_INVOCATION_FAILED,
                    {
                        "name": name,
                        "status": result.status,
                        "text": result.text,
                        "error": result.error,
                    },
                )
                ctx.emit(
                    EventKind.TOOL_CALL_COMPLETED,
                    {"name": name, "status": result.status, "text": result.text},
                )
            else:
                invocation = ToolInvocation(
                    tool_name=name,
                    arguments=arguments,
                    run_id=ctx.run_id,
                    node_id=ctx.node_id,
                    tool_call_id=tool_call.id,
                )
                ctx.emit(EventKind.TOOL_CALL_STARTED, {"name": name, "arguments": arguments})
                outcome = await self.executor.execute(invocation, audit=lambda event: self._emit_event(ctx, event))
                result = outcome.result
                continue_batch = outcome.continue_batch
                continue_graph = outcome.continue_graph
            observations.append(
                ToolObservation(
                    tool_call_id=tool_call.id,
                    tool_name=name,
                    arguments=arguments,
                    result=result,
                )
            )
            if result.status == "denied":
                stop_after_batch = stop_after_batch or not continue_graph
                if not continue_batch:
                    observations.extend(self._cancel_remaining(tool_calls[index + 1 :]))
                    break
        return NodeResult(tool_observations=observations, stop=stop_after_batch)

    def _emit_event(self, ctx: NodeContext, event: ToolAuditEvent) -> None:
        ctx.emit(_AUDIT_TO_EVENT[event.kind], event.payload)

    def _cancel_remaining(self, tool_calls) -> list[ToolObservation]:
        observations: list[ToolObservation] = []
        for tool_call in tool_calls:
            raw_args = tool_call.arguments or "{}"
            try:
                arguments = json.loads(raw_args)
            except json.JSONDecodeError:
                arguments = {"_raw": raw_args}
            observations.append(
                ToolObservation(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    arguments=arguments,
                    result=ToolResult(
                        status="denied",
                        text="Tool execution skipped because the current tool batch was stopped after denial.",
                        metadata={"skipped_after_denial": True},
                    ),
                )
            )
        return observations
