from __future__ import annotations

from collections.abc import Callable
from typing import Any

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.outcome import ToolAuditEvent, ToolAuditKind
from austere.core.tools.flow.policy import PolicyResult

DisplayArguments = Callable[[str, dict[str, Any]], dict[str, Any]]


class ToolAuditEventFactory:
    def __init__(self, display_arguments: DisplayArguments):
        self.display_arguments = display_arguments

    def policy_decided(
        self,
        invocation: ToolInvocation,
        decision: PolicyResult,
        *,
        auto_approved: bool,
        approval_mode: str,
    ) -> ToolAuditEvent:
        return ToolAuditEvent(
            ToolAuditKind.POLICY_DECIDED,
            {
                "name": invocation.tool_name,
                "decision": decision.decision.value,
                "reason": decision.reason,
                "rule": decision.rule_name,
                "auto_approved": auto_approved,
                "approval_mode": approval_mode,
            },
        )

    def approval_required(self, invocation: ToolInvocation, decision: PolicyResult) -> ToolAuditEvent:
        return ToolAuditEvent(
            ToolAuditKind.APPROVAL_REQUIRED,
            {
                "name": invocation.tool_name,
                "arguments": invocation.arguments,
                "reason": decision.reason,
                "rule": decision.rule_name,
            },
        )

    def invocation_started(self, invocation: ToolInvocation, *, invocation_id: str | None = None) -> ToolAuditEvent:
        return ToolAuditEvent(
            ToolAuditKind.TOOL_INVOCATION_STARTED,
            {
                "name": invocation.tool_name,
                "arguments": invocation.arguments,
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
            },
        )

    def invocation_finished(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None = None,
    ) -> ToolAuditEvent:
        kind = (
            ToolAuditKind.TOOL_INVOCATION_COMPLETED
            if result.status == "ok"
            else ToolAuditKind.TOOL_INVOCATION_FAILED
        )
        return ToolAuditEvent(
            kind,
            {
                "name": invocation.tool_name,
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
                "status": result.status,
                "text": result.text,
                "error": result.error,
                "exit_code": result.exit_code,
                "duration_ms": result.duration_ms,
                "metadata": result.metadata,
            },
        )

    def denied(self, invocation: ToolInvocation, result: ToolResult) -> ToolAuditEvent:
        display_arguments = self.display_arguments(invocation.tool_name, invocation.arguments)
        return ToolAuditEvent(
            ToolAuditKind.TOOL_DENIED,
            {
                "name": invocation.tool_name,
                "arguments": invocation.arguments,
                "display_arguments": display_arguments,
                "status": result.status,
                "text": result.text,
                "metadata": result.metadata,
            },
        )

    def completed(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None = None,
    ) -> ToolAuditEvent:
        event_kind = ToolAuditKind.TOOL_DENIED if result.status == "denied" else ToolAuditKind.TOOL_CALL_COMPLETED
        display_arguments = self.display_arguments(invocation.tool_name, invocation.arguments)
        return ToolAuditEvent(
            event_kind,
            {
                "name": invocation.tool_name,
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
                "arguments": invocation.arguments,
                "display_arguments": display_arguments,
                "status": result.status,
                "text": result.text,
                "metadata": result.metadata,
            },
        )
