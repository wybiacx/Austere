from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult, ToolTermination, ToolTerminationKind
from austere.core.tools.flow.policy import PolicyDecision, PolicyResult


class ToolInvocationStatus(StrEnum):
    PLANNED = "planned"
    POLICY_DECIDED = "policy_decided"
    APPROVAL_REQUIRED = "approval_required"
    APPROVED = "approved"
    DENIED = "denied"
    STARTED = "started"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    UNKNOWN_AFTER_CRASH = "unknown_after_crash"


@dataclass(frozen=True)
class ToolInvocationRecord:
    invocation_id: str
    run_id: str
    step_id: str
    node_id: str
    tool_call_id: str
    batch_index: int
    tool_name: str
    arguments: dict[str, Any]
    risk: RiskLevel | None = None
    provider: str = ""
    status: ToolInvocationStatus = ToolInvocationStatus.PLANNED
    policy: PolicyResult | None = None
    approval: ToolApprovalResult | None = None
    result: ToolResult | None = None
    continue_batch: bool | None = None
    continue_graph: bool | None = None
    attempt: int = 1
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None


class ToolInvocationJournal(Protocol):
    def record_planned(self, record: ToolInvocationRecord) -> None: ...

    def record_policy_decided(self, invocation_id: str, policy: PolicyResult) -> None: ...

    def record_approval_required(self, invocation_id: str) -> None: ...

    def record_approval_decided(self, invocation_id: str, approval: ToolApprovalResult) -> None: ...

    def record_started(self, invocation_id: str) -> None: ...

    def record_finished(
        self,
        invocation_id: str,
        result: ToolResult,
        *,
        continue_batch: bool | None = None,
        continue_graph: bool | None = None,
    ) -> None: ...

    def record_canceled(self, invocation_id: str, reason: str) -> None: ...

    def mark_unknown_after_crash(self, run_id: str) -> list[ToolInvocationRecord]: ...

    def open_invocations(self, run_id: str) -> list[ToolInvocationRecord]: ...

    def records_for_run(self, run_id: str) -> list[ToolInvocationRecord]: ...

    def prune_after(self, run_id: str, *, created_after: float) -> None: ...

    def get(self, invocation_id: str) -> ToolInvocationRecord | None: ...


def build_invocation_id(
    *,
    run_id: str,
    step_id: str,
    tool_call_id: str,
    batch_index: int,
    attempt: int = 1,
) -> str:
    call_key = tool_call_id or str(batch_index)
    return f"{run_id}:{step_id}:{call_key}:{attempt}"


def finished_status(result: ToolResult) -> ToolInvocationStatus:
    if result.status == "ok":
        return ToolInvocationStatus.COMPLETED
    if result.status == "denied":
        return ToolInvocationStatus.DENIED
    return ToolInvocationStatus.FAILED


class NullToolInvocationJournal:
    def record_planned(self, record: ToolInvocationRecord) -> None:
        return None

    def record_policy_decided(self, invocation_id: str, policy: PolicyResult) -> None:
        return None

    def record_approval_required(self, invocation_id: str) -> None:
        return None

    def record_approval_decided(self, invocation_id: str, approval: ToolApprovalResult) -> None:
        return None

    def record_started(self, invocation_id: str) -> None:
        return None

    def record_finished(
        self,
        invocation_id: str,
        result: ToolResult,
        *,
        continue_batch: bool | None = None,
        continue_graph: bool | None = None,
    ) -> None:
        return None

    def record_canceled(self, invocation_id: str, reason: str) -> None:
        return None

    def mark_unknown_after_crash(self, run_id: str) -> list[ToolInvocationRecord]:
        return []

    def open_invocations(self, run_id: str) -> list[ToolInvocationRecord]:
        return []

    def records_for_run(self, run_id: str) -> list[ToolInvocationRecord]:
        return []

    def prune_after(self, run_id: str, *, created_after: float) -> None:
        return None

    def get(self, invocation_id: str) -> ToolInvocationRecord | None:
        return None


class InMemoryToolInvocationJournal:
    def __init__(self) -> None:
        self.records: dict[str, ToolInvocationRecord] = {}
        self.events: dict[str, list[tuple[ToolInvocationStatus, dict[str, Any]]]] = {}

    def record_planned(self, record: ToolInvocationRecord) -> None:
        existing = self.records.get(record.invocation_id)
        if existing is not None and existing.status != ToolInvocationStatus.PLANNED:
            return
        self.records[record.invocation_id] = record
        self._append(record.invocation_id, ToolInvocationStatus.PLANNED, {"tool_name": record.tool_name})

    def record_policy_decided(self, invocation_id: str, policy: PolicyResult) -> None:
        self._update(invocation_id, ToolInvocationStatus.POLICY_DECIDED, policy=policy)

    def record_approval_required(self, invocation_id: str) -> None:
        self._update(invocation_id, ToolInvocationStatus.APPROVAL_REQUIRED)

    def record_approval_decided(self, invocation_id: str, approval: ToolApprovalResult) -> None:
        status = ToolInvocationStatus.APPROVED if approval.approved else ToolInvocationStatus.DENIED
        self._update(invocation_id, status, approval=approval)

    def record_started(self, invocation_id: str) -> None:
        now = time.time()
        self._update(invocation_id, ToolInvocationStatus.STARTED, started_at=now, updated_at=now)

    def record_finished(
        self,
        invocation_id: str,
        result: ToolResult,
        *,
        continue_batch: bool | None = None,
        continue_graph: bool | None = None,
    ) -> None:
        now = time.time()
        self._update(
            invocation_id,
            finished_status(result),
            result=result,
            continue_batch=continue_batch,
            continue_graph=continue_graph,
            finished_at=now,
            updated_at=now,
        )

    def record_canceled(self, invocation_id: str, reason: str) -> None:
        result = ToolResult(
            status="denied",
            text=f"Tool execution was canceled: {reason}",
            termination=ToolTermination(
                kind=ToolTerminationKind.CANCELED,
                reason=reason,
                canceled_by="runtime",
            ),
        )
        now = time.time()
        self._update(
            invocation_id,
            ToolInvocationStatus.CANCELED,
            result=result,
            finished_at=now,
            updated_at=now,
        )

    def mark_unknown_after_crash(self, run_id: str) -> list[ToolInvocationRecord]:
        marked: list[ToolInvocationRecord] = []
        for record in list(self.records.values()):
            if record.run_id != run_id or record.status != ToolInvocationStatus.STARTED:
                continue
            now = time.time()
            result = ToolResult(
                status="error",
                text="Tool may have executed, but Austere crashed before the result was persisted.",
                termination=ToolTermination(kind=ToolTerminationKind.UNKNOWN_AFTER_CRASH),
            )
            updated = replace(
                record,
                status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
                result=result,
                updated_at=now,
                finished_at=now,
            )
            self.records[record.invocation_id] = updated
            self._append(record.invocation_id, ToolInvocationStatus.UNKNOWN_AFTER_CRASH, {})
            marked.append(updated)
        return marked

    def open_invocations(self, run_id: str) -> list[ToolInvocationRecord]:
        open_statuses = {
            ToolInvocationStatus.PLANNED,
            ToolInvocationStatus.POLICY_DECIDED,
            ToolInvocationStatus.APPROVAL_REQUIRED,
            ToolInvocationStatus.APPROVED,
            ToolInvocationStatus.STARTED,
        }
        return [
            record for record in self.records.values() if record.run_id == run_id and record.status in open_statuses
        ]

    def records_for_run(self, run_id: str) -> list[ToolInvocationRecord]:
        return [record for record in self.records.values() if record.run_id == run_id]

    def prune_after(self, run_id: str, *, created_after: float) -> None:
        for invocation_id, record in list(self.records.items()):
            if record.run_id == run_id and record.created_at > created_after:
                self.records.pop(invocation_id, None)
                self.events.pop(invocation_id, None)

    def get(self, invocation_id: str) -> ToolInvocationRecord | None:
        return self.records.get(invocation_id)

    def _update(self, invocation_id: str, status: ToolInvocationStatus, **changes: Any) -> None:
        record = self.records.get(invocation_id)
        if record is None:
            return
        changes.setdefault("updated_at", time.time())
        self.records[invocation_id] = replace(record, status=status, **changes)
        self._append(invocation_id, status, {})

    def _append(self, invocation_id: str, status: ToolInvocationStatus, payload: dict[str, Any]) -> None:
        self.events.setdefault(invocation_id, []).append((status, payload))


def encode_policy_result(policy: PolicyResult | None) -> dict[str, Any]:
    if policy is None:
        return {}
    return {
        "decision": policy.decision.value,
        "reason": policy.reason,
        "rule_name": policy.rule_name,
        "continue_batch": policy.continue_batch,
        "continue_graph": policy.continue_graph,
    }


def decode_policy_result(data: dict[str, Any] | None) -> PolicyResult | None:
    if not data:
        return None
    return PolicyResult(
        decision=PolicyDecision(str(data.get("decision", PolicyDecision.ALLOW.value))),
        reason=str(data.get("reason", "")),
        rule_name=str(data.get("rule_name", "")),
        continue_batch=bool(data.get("continue_batch", False)),
        continue_graph=bool(data.get("continue_graph", True)),
    )


def encode_approval_result(approval: ToolApprovalResult | None) -> dict[str, Any]:
    if approval is None:
        return {}
    return {
        "approved": approval.approved,
        "feedback": approval.feedback,
        "reason": approval.reason,
        "continue_batch": approval.continue_batch,
        "continue_graph": approval.continue_graph,
    }


def decode_approval_result(data: dict[str, Any] | None) -> ToolApprovalResult | None:
    if not data:
        return None
    return ToolApprovalResult(
        approved=bool(data.get("approved", False)),
        feedback=str(data.get("feedback", "")),
        reason=str(data.get("reason", "")),
        continue_batch=bool(data.get("continue_batch", False)),
        continue_graph=bool(data.get("continue_graph", False)),
    )
