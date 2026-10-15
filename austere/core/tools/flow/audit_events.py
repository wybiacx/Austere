from __future__ import annotations

from collections.abc import Callable
from typing import Any

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.contracts.safety import SafetyReviewResult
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
        pending_safety_review: bool = False,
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
                "pending_safety_review": pending_safety_review,
            },
        )

    def safety_reviewed(
        self,
        invocation: ToolInvocation,
        review: SafetyReviewResult,
        *,
        approval_mode: str,
        invocation_id: str | None = None,
    ) -> ToolAuditEvent:
        return ToolAuditEvent(
            ToolAuditKind.SAFETY_REVIEWED,
            {
                # The call identity lets a replay put the verdict back on the
                # call it judged (the event is durable for that).
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
                "name": invocation.tool_name,
                "command": str(invocation.arguments.get("command", "")),
                "verdict": review.verdict.value if review.verdict is not None else "",
                "reason": review.reason,
                "categories": list(review.categories),
                "evidence": review.evidence,
                "model": review.model,
                "unavailable": review.unavailable,
                "unavailable_reason": review.unavailable_reason,
                "truncated": review.truncated,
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
            ToolAuditKind.TOOL_INVOCATION_COMPLETED if result.status == "ok" else ToolAuditKind.TOOL_INVOCATION_FAILED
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
                **_result_payload(result),
            },
        )

    def denied(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None = None,
    ) -> ToolAuditEvent:
        display_arguments = self.display_arguments(invocation.tool_name, invocation.arguments)
        return ToolAuditEvent(
            ToolAuditKind.TOOL_DENIED,
            {
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
                "name": invocation.tool_name,
                "arguments": invocation.arguments,
                "display_arguments": display_arguments,
                "status": result.status,
                "text": result.text,
                **_result_payload(result),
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
        payload: dict[str, Any] = {
            "name": invocation.tool_name,
            "tool_call_id": invocation.tool_call_id,
            "invocation_id": invocation_id,
            "arguments": invocation.arguments,
            "display_arguments": display_arguments,
            "status": result.status,
            "text": result.text,
            "error": result.error,
            "duration_ms": result.duration_ms,
            **_result_payload(result),
        }
        # The human-facing display channels ride the completed event so the UI
        # renders them where result.text stays lean. Unlike the transient
        # approval preview, both are persisted (mirroring result.display_diff /
        # result.display_metadata), so live and event-backed replay match.
        if result.display_diff:
            payload["display_diff"] = result.display_diff
        if result.display_metadata:
            payload["display_metadata"] = result.display_metadata
        return ToolAuditEvent(event_kind, payload)


def _result_payload(result: ToolResult) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if result.output.context_truncated or result.output.persisted is not None or result.output.background_status:
        output: dict[str, Any] = {
            "background_status": result.output.background_status,
            "source_truncated": result.output.source_truncated,
            "context_truncated": result.output.context_truncated,
            "visible_output_chars": result.output.visible_output_chars,
            "persist_error": result.output.persist_error,
        }
        if result.output.persisted is not None:
            output["persisted"] = {
                "path": result.output.persisted.path,
                "uri": result.output.persisted.uri,
                "chars": result.output.persisted.chars,
                "sha256": result.output.persisted.sha256,
            }
        if result.output.truncation is not None:
            output["truncation"] = {
                "line": result.output.truncation.line,
                "column": result.output.truncation.column,
                "continue_read_offset": result.output.truncation.continue_read_offset,
            }
        payload["output"] = {key: value for key, value in output.items() if value is not None and value != ""}
    if result.filesystem_effect is not None:
        payload["filesystem_effect"] = {
            "kind": result.filesystem_effect.kind.value,
            "path": result.filesystem_effect.path,
            "reason": result.filesystem_effect.reason,
        }
    if result.termination is not None:
        payload["termination"] = {
            "kind": result.termination.kind.value,
            "reason": result.termination.reason,
            "canceled_by": result.termination.canceled_by,
        }
    if result.provider_metadata:
        payload["provider_metadata"] = result.provider_metadata
    return payload
