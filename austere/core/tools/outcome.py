from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.policy import PolicyResult
from austere.core.tools.result import ToolResult


class ToolAuditKind(StrEnum):
    POLICY_DECIDED = "policy_decided"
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
