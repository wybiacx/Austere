from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.policy import PolicyResult


class ToolAuditKind(StrEnum):
    POLICY_DECIDED = "policy_decided"
    SAFETY_REVIEWED = "safety_reviewed"
    APPROVAL_REQUIRED = "approval_required"
    TOOL_DENIED = "tool_denied"
    TOOL_CALL_COMPLETED = "tool_call_completed"
    TOOL_OUTPUT_DELTA = "tool_output_delta"
    TOOL_INVOCATION_STARTED = "tool_invocation_started"
    TOOL_INVOCATION_COMPLETED = "tool_invocation_completed"
    TOOL_INVOCATION_FAILED = "tool_invocation_failed"


@dataclass(frozen=True)
class ToolAuditEvent:
    kind: ToolAuditKind
    payload: dict[str, Any] = field(default_factory=dict)


ToolAuditSink = Callable[[ToolAuditEvent], None]


@dataclass(frozen=True)
class ToolExecutionOutcome:
    invocation: ToolInvocation
    policy: PolicyResult
    result: ToolResult
    approval: ToolApprovalResult | None = None
    events: list[ToolAuditEvent] = field(default_factory=list)
    continue_batch: bool = True
    continue_graph: bool = True
