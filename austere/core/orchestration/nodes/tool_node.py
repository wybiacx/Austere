from __future__ import annotations

import asyncio
import json

from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import InterruptReason, InterruptStateKey
from austere.core.runtime.tool_recovery import RECOVERED_TOOL_STOP_AFTER_BATCH_KEY
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult, ToolTermination, ToolTerminationKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import (
    ToolInvocationRecord,
    ToolInvocationStatus,
    build_invocation_id,
)
from austere.core.tools.flow.outcome import ToolAuditEvent, ToolAuditKind
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_TOOL,
    normalize_ask_user_question_arguments,
)

_AUDIT_TO_EVENT: dict[ToolAuditKind, EventKind] = {
    ToolAuditKind.POLICY_DECIDED: EventKind.POLICY_DECIDED,
    ToolAuditKind.SAFETY_REVIEWED: EventKind.SAFETY_REVIEWED,
    ToolAuditKind.APPROVAL_REQUIRED: EventKind.APPROVAL_REQUIRED,
    ToolAuditKind.TOOL_DENIED: EventKind.TOOL_DENIED,
    ToolAuditKind.TOOL_CALL_COMPLETED: EventKind.TOOL_CALL_COMPLETED,
    ToolAuditKind.TOOL_OUTPUT_DELTA: EventKind.TOOL_OUTPUT_DELTA,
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
        stop_after_batch = self._consume_recovered_stop_after_batch(ctx)
        return_to_human = False
        tool_calls = list(ctx.state.pending_tool_calls)
        for index, tool_call in enumerate(tool_calls):
            # Default to continuing; only a real executor outcome (the else
            # branch below) can stop the batch/graph. The JSON-decode failure
            # path never sets these, so initialize them explicitly instead of
            # relying on "error" != "denied" to keep them unread.
            continue_batch = True
            continue_graph = True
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
                if name == ASK_USER_QUESTION_TOOL:
                    arguments = normalize_ask_user_question_arguments(arguments)
                invocation = ToolInvocation(
                    tool_name=name,
                    arguments=arguments,
                    run_id=ctx.run_id,
                    node_id=ctx.node_id,
                    step_id=ctx.step_id,
                    tool_call_id=tool_call.id,
                )
                invocation_id = build_invocation_id(
                    run_id=ctx.run_id,
                    step_id=ctx.step_id,
                    tool_call_id=tool_call.id,
                    batch_index=index,
                )
                enriched = self.executor._enrich_invocation(invocation)
                self.executor.journal.record_planned(
                    ToolInvocationRecord(
                        invocation_id=invocation_id,
                        run_id=ctx.run_id,
                        step_id=ctx.step_id,
                        node_id=ctx.node_id,
                        tool_call_id=tool_call.id,
                        batch_index=index,
                        tool_name=name,
                        arguments=arguments,
                        risk=enriched.risk,
                        provider=enriched.provider,
                    )
                )
                ctx.emit(
                    EventKind.TOOL_CALL_STARTED,
                    {
                        "name": name,
                        "arguments": arguments,
                        "display_arguments": self.executor.display_arguments(name, arguments),
                    },
                )
                try:
                    outcome = await self.executor.execute(
                        invocation,
                        audit=lambda event: self._emit_event(ctx, event),
                        invocation_id=invocation_id,
                    )
                except asyncio.CancelledError:
                    if not ctx.state.data.get(InterruptStateKey.USER_STOP_REQUESTED.value):
                        raise
                    reason = str(
                        ctx.state.data.get(InterruptStateKey.CANCEL_REASON.value) or InterruptReason.USER_STOP.value
                    )
                    canceled = self._cancel_current_tool_call(tool_call, arguments, invocation_id, reason)
                    # TOOL_CALL_STARTED already told the frontend this call is
                    # running; without a completion it never hears how it ended
                    # and leaves the call open forever (a long-running tool's
                    # held block commits bare, with neither outcome nor reason).
                    # Same factory as the executor's own path, so the payload —
                    # and replay off it — is identical to any other ending.
                    self._emit_event(
                        ctx,
                        self.executor.audit_events.completed(invocation, canceled.result, invocation_id=invocation_id),
                    )
                    observations.append(canceled)
                    # The rest of the batch never STARTED, so they owe the
                    # frontend nothing — they only reach the model as skipped
                    # observations.
                    observations.extend(self._cancel_remaining(tool_calls[index + 1 :], reason))
                    return NodeResult(tool_observations=observations, stop=True)
                result = outcome.result
                continue_batch = outcome.continue_batch
                continue_graph = outcome.continue_graph
                if (
                    result.status == "denied"
                    and outcome.approval is not None
                    and outcome.approval.reason == BASH_APPROVAL_CANCEL_REASON
                ):
                    return_to_human = True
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
            elif not continue_batch:
                # A successful call requested a batch stop (ToolResult.stop_batch,
                # e.g. enter_plan_mode). Cancel everything after it so no side
                # effect runs between the request and its handoff.
                observations.extend(self._cancel_remaining(tool_calls[index + 1 :], f"'{name}' stopped the tool batch"))
                break
        return NodeResult(
            tool_observations=observations,
            stop=stop_after_batch,
            outcome="approval_canceled" if return_to_human else "",
        )

    def _emit_event(self, ctx: NodeContext, event: ToolAuditEvent) -> None:
        ctx.emit(_AUDIT_TO_EVENT[event.kind], event.payload)

    def _consume_recovered_stop_after_batch(self, ctx: NodeContext) -> bool:
        node_ids = ctx.state.data.get(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY)
        if not isinstance(node_ids, list) or ctx.node_id not in node_ids:
            return False
        remaining = [node_id for node_id in node_ids if node_id != ctx.node_id]
        if remaining:
            ctx.state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = remaining
        else:
            ctx.state.data.pop(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY, None)
        return True

    def _cancel_remaining(self, tool_calls, reason: str | None = None) -> list[ToolObservation]:
        observations: list[ToolObservation] = []
        for tool_call in tool_calls:
            raw_args = tool_call.arguments or "{}"
            try:
                arguments = json.loads(raw_args)
            except json.JSONDecodeError:
                arguments = {"_raw": raw_args}
            observations.append(self._cancel_tool_call(tool_call, arguments, reason))
        return observations

    def _cancel_tool_call(self, tool_call, arguments: dict, reason: str | None = None) -> ToolObservation:
        if reason is None:
            text = "Tool execution skipped because the current tool batch was stopped after denial."
            termination = ToolTermination(kind=ToolTerminationKind.SKIPPED_AFTER_DENIAL)
        else:
            text = f"Tool execution was canceled: {reason}"
            termination = ToolTermination(
                kind=ToolTerminationKind.CANCELED,
                reason=reason,
                canceled_by="runtime",
            )
        return ToolObservation(
            tool_call_id=tool_call.id,
            tool_name=tool_call.name,
            arguments=arguments,
            result=ToolResult(
                status="denied",
                text=text,
                termination=termination,
            ),
        )

    def _cancel_current_tool_call(
        self,
        tool_call,
        arguments: dict,
        invocation_id: str,
        reason: str,
    ) -> ToolObservation:
        record = self.executor.journal.get(invocation_id)
        if record is None or record.status != ToolInvocationStatus.STARTED:
            self.executor.journal.record_canceled(invocation_id, reason)
            return self._cancel_tool_call(tool_call, arguments, reason)

        result = ToolResult(
            status="error",
            text=(
                f"Tool execution was interrupted after it may have started: {reason}. "
                "The tool may have executed, but no result was persisted."
            ),
            termination=ToolTermination(kind=ToolTerminationKind.INTERRUPTED_AFTER_START, reason=reason),
        )
        self.executor.journal.record_finished(invocation_id, result)
        return ToolObservation(
            tool_call_id=tool_call.id,
            tool_name=tool_call.name,
            arguments=arguments,
            result=result,
        )
