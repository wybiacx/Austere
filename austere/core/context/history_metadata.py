from __future__ import annotations

from dataclasses import dataclass, fields, replace
from enum import StrEnum
from typing import Any


class HistoryMetadataKey(StrEnum):
    RUN_ID = "run_id"
    NODE_ID = "node_id"
    STEP_ID = "step_id"
    MODEL_SOURCE = "model_source"
    PLAN_INTERNAL = "plan_internal"
    REACT_CONTEXT = "react_context"
    SYNTHETIC = "synthetic"
    RUNTIME_REMINDER = "runtime_reminder"
    RUNTIME_REMINDER_NO_CARRY = "runtime_reminder_no_carry"
    STEER = "steer"
    HOST_CONTEXT = "host_context"
    TOOL_CALL_ID = "tool_call_id"
    TOOL_NAME = "tool_name"
    ARGUMENTS = "arguments"
    INVOCATION_ID = "invocation_id"
    RECOVERED_FROM_JOURNAL = "recovered_from_journal"
    RECOVERY_INVOCATION_ID = "recovery_invocation_id"
    PLAN = "plan"
    PLAN_HANDOFF = "plan_handoff"
    PLAN_HANDOFF_STATUS = "plan_handoff_status"
    PLAN_ID = "plan_id"
    PLAN_VERSION = "plan_version"
    PLAN_APPROVED = "plan_approved"
    APPROVED_PLAN = "approved_plan"
    INTERRUPTED = "interrupted"
    PARTIAL = "partial"
    REASON = "reason"
    CANCELED_BY = "canceled_by"
    SOURCE = "source"
    ARTIFACT_ID = "artifact_id"
    NAME = "name"
    KIND = "kind"


@dataclass(frozen=True)
class HostContext:
    """Host-supplied context attached to a user message (label, text, opaque host reference)."""

    label: str
    content: str
    ref: str = ""


class PlanHandoffStatus(StrEnum):
    APPROVED = "approved"
    DEFERRED = "deferred"
    CANCELED = "canceled"


@dataclass(frozen=True)
class HistoryMetadata:
    run_id: str = ""
    node_id: str = ""
    step_id: str = ""
    plan_internal: bool = False
    react_context: bool = False
    synthetic: bool = False
    runtime_reminder: bool = False
    # Marks a reminder message whose content is a regenerable state
    # projection (task snapshot, compaction notice): compaction must not
    # carry it past a summary — the engine regenerates a fresh one instead.
    runtime_reminder_no_carry: bool = False
    # A real user message added to the still-running turn (a steer): it does
    # not start a new turn, so turn-boundary scans (reminder carry, image
    # exemption) must not treat it as one. Absent on older history.
    steer: bool = False
    # Structured host context rendered into this user message, kept here so
    # readers can split it from the user's own text without parsing.
    host_context: tuple[HostContext, ...] = ()
    tool_call_id: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] | None = None
    invocation_id: str = ""
    recovered_from_journal: bool = False
    recovery_invocation_id: str = ""
    plan: bool = False
    plan_handoff: bool = False
    plan_handoff_status: PlanHandoffStatus | None = None
    plan_id: str = ""
    plan_version: int | None = None
    plan_approved: bool = False
    approved_plan: str = ""
    interrupted: bool = False
    partial: bool = False
    reason: str = ""
    canceled_by: str = ""
    source: str = ""
    artifact_id: str = ""
    name: str = ""
    kind: str = ""
    model_source: str = ""

    @classmethod
    def from_dict(cls, metadata: dict[str, Any] | None) -> HistoryMetadata:
        # History metadata is a sparse annotation layer; unknown keys are ignored so older snapshots stay readable.
        source = dict(metadata or {})
        return cls(
            run_id=_string(source.get(HistoryMetadataKey.RUN_ID.value)),
            node_id=_string(source.get(HistoryMetadataKey.NODE_ID.value)),
            step_id=_string(source.get(HistoryMetadataKey.STEP_ID.value)),
            model_source=_string(source.get(HistoryMetadataKey.MODEL_SOURCE.value)),
            plan_internal=_bool(source.get(HistoryMetadataKey.PLAN_INTERNAL.value)),
            react_context=_bool(source.get(HistoryMetadataKey.REACT_CONTEXT.value)),
            synthetic=_bool(source.get(HistoryMetadataKey.SYNTHETIC.value)),
            runtime_reminder=_bool(source.get(HistoryMetadataKey.RUNTIME_REMINDER.value)),
            runtime_reminder_no_carry=_bool(source.get(HistoryMetadataKey.RUNTIME_REMINDER_NO_CARRY.value)),
            steer=_bool(source.get(HistoryMetadataKey.STEER.value)),
            host_context=_host_context(source.get(HistoryMetadataKey.HOST_CONTEXT.value)),
            tool_call_id=_string(source.get(HistoryMetadataKey.TOOL_CALL_ID.value)),
            tool_name=_string(source.get(HistoryMetadataKey.TOOL_NAME.value)),
            arguments=_dict_or_none(source.get(HistoryMetadataKey.ARGUMENTS.value)),
            invocation_id=_string(source.get(HistoryMetadataKey.INVOCATION_ID.value)),
            recovered_from_journal=_bool(source.get(HistoryMetadataKey.RECOVERED_FROM_JOURNAL.value)),
            recovery_invocation_id=_string(source.get(HistoryMetadataKey.RECOVERY_INVOCATION_ID.value)),
            plan=_bool(source.get(HistoryMetadataKey.PLAN.value)),
            plan_handoff=_bool(source.get(HistoryMetadataKey.PLAN_HANDOFF.value)),
            plan_handoff_status=_plan_handoff_status(source.get(HistoryMetadataKey.PLAN_HANDOFF_STATUS.value)),
            plan_id=_string(source.get(HistoryMetadataKey.PLAN_ID.value)),
            plan_version=_int_or_none(source.get(HistoryMetadataKey.PLAN_VERSION.value)),
            plan_approved=_bool(source.get(HistoryMetadataKey.PLAN_APPROVED.value)),
            approved_plan=_string(source.get(HistoryMetadataKey.APPROVED_PLAN.value)),
            interrupted=_bool(source.get(HistoryMetadataKey.INTERRUPTED.value)),
            partial=_bool(source.get(HistoryMetadataKey.PARTIAL.value)),
            reason=_string(source.get(HistoryMetadataKey.REASON.value)),
            canceled_by=_string(source.get(HistoryMetadataKey.CANCELED_BY.value)),
            source=_string(source.get(HistoryMetadataKey.SOURCE.value)),
            artifact_id=_string(source.get(HistoryMetadataKey.ARTIFACT_ID.value)),
            name=_string(source.get(HistoryMetadataKey.NAME.value)),
            kind=_string(source.get(HistoryMetadataKey.KIND.value)),
        )

    @property
    def is_plan_internal(self) -> bool:
        return self.plan_internal

    @property
    def is_react_context(self) -> bool:
        return self.react_context

    def merge(self, overlay: HistoryMetadata | None) -> HistoryMetadata:
        """Apply overlay's non-default fields; default values do not clear existing metadata."""
        if overlay is None:
            return self
        values: dict[str, Any] = {}
        default = HistoryMetadata()
        for field_info in fields(self):
            value = getattr(overlay, field_info.name)
            if value != getattr(default, field_info.name):
                values[field_info.name] = value
        return replace(self, **values)

    def to_dict(self) -> dict[str, Any]:
        metadata: dict[str, Any] = {}
        self._put_string(metadata, HistoryMetadataKey.RUN_ID, self.run_id)
        self._put_string(metadata, HistoryMetadataKey.NODE_ID, self.node_id)
        self._put_string(metadata, HistoryMetadataKey.STEP_ID, self.step_id)
        self._put_string(metadata, HistoryMetadataKey.MODEL_SOURCE, self.model_source)
        self._put_bool(metadata, HistoryMetadataKey.PLAN_INTERNAL, self.plan_internal)
        self._put_bool(metadata, HistoryMetadataKey.REACT_CONTEXT, self.react_context)
        self._put_bool(metadata, HistoryMetadataKey.SYNTHETIC, self.synthetic)
        self._put_bool(metadata, HistoryMetadataKey.RUNTIME_REMINDER, self.runtime_reminder)
        self._put_bool(metadata, HistoryMetadataKey.RUNTIME_REMINDER_NO_CARRY, self.runtime_reminder_no_carry)
        self._put_bool(metadata, HistoryMetadataKey.STEER, self.steer)
        if self.host_context:
            metadata[HistoryMetadataKey.HOST_CONTEXT.value] = [
                {"label": item.label, "content": item.content, "ref": item.ref} for item in self.host_context
            ]
        self._put_string(metadata, HistoryMetadataKey.TOOL_CALL_ID, self.tool_call_id)
        self._put_string(metadata, HistoryMetadataKey.TOOL_NAME, self.tool_name)
        if self.arguments is not None:
            metadata[HistoryMetadataKey.ARGUMENTS.value] = dict(self.arguments)
        self._put_string(metadata, HistoryMetadataKey.INVOCATION_ID, self.invocation_id)
        self._put_bool(metadata, HistoryMetadataKey.RECOVERED_FROM_JOURNAL, self.recovered_from_journal)
        self._put_string(metadata, HistoryMetadataKey.RECOVERY_INVOCATION_ID, self.recovery_invocation_id)
        self._put_bool(metadata, HistoryMetadataKey.PLAN, self.plan)
        self._put_bool(metadata, HistoryMetadataKey.PLAN_HANDOFF, self.plan_handoff)
        if self.plan_handoff_status is not None:
            metadata[HistoryMetadataKey.PLAN_HANDOFF_STATUS.value] = self.plan_handoff_status.value
        self._put_string(metadata, HistoryMetadataKey.PLAN_ID, self.plan_id)
        if self.plan_version is not None:
            metadata[HistoryMetadataKey.PLAN_VERSION.value] = self.plan_version
        self._put_bool(metadata, HistoryMetadataKey.PLAN_APPROVED, self.plan_approved)
        self._put_string(metadata, HistoryMetadataKey.APPROVED_PLAN, self.approved_plan)
        self._put_bool(metadata, HistoryMetadataKey.INTERRUPTED, self.interrupted)
        self._put_bool(metadata, HistoryMetadataKey.PARTIAL, self.partial)
        self._put_string(metadata, HistoryMetadataKey.REASON, self.reason)
        self._put_string(metadata, HistoryMetadataKey.CANCELED_BY, self.canceled_by)
        self._put_string(metadata, HistoryMetadataKey.SOURCE, self.source)
        self._put_string(metadata, HistoryMetadataKey.ARTIFACT_ID, self.artifact_id)
        self._put_string(metadata, HistoryMetadataKey.NAME, self.name)
        self._put_string(metadata, HistoryMetadataKey.KIND, self.kind)
        return metadata

    @staticmethod
    def _put_string(metadata: dict[str, Any], key: HistoryMetadataKey, value: str) -> None:
        if value:
            metadata[key.value] = value

    @staticmethod
    def _put_bool(metadata: dict[str, Any], key: HistoryMetadataKey, value: bool) -> None:
        if value:
            metadata[key.value] = True


def node_metadata(run_id: str, node_id: str, step_id: str = "") -> HistoryMetadata:
    return HistoryMetadata(run_id=run_id, node_id=node_id, step_id=step_id)


def plan_internal_metadata(run_id: str, node_id: str, step_id: str = "") -> HistoryMetadata:
    return HistoryMetadata(run_id=run_id, node_id=node_id, step_id=step_id, plan_internal=True)


def plan_handoff_metadata(
    *,
    status: PlanHandoffStatus,
    plan_id: str,
    plan_version: int,
    approved: bool = False,
    approved_plan: str = "",
) -> HistoryMetadata:
    return HistoryMetadata(
        react_context=True,
        plan_handoff=True,
        plan_handoff_status=status,
        plan_id=plan_id,
        plan_version=plan_version,
        plan_approved=approved,
        approved_plan=approved_plan,
    )


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _bool(value: Any) -> bool:
    return value if isinstance(value, bool) else False


def _dict_or_none(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    return dict(value) if isinstance(value, dict) else None


def _host_context(value: Any) -> tuple[HostContext, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        HostContext(
            label=_string(item.get("label")),
            content=_string(item.get("content")),
            ref=_string(item.get("ref")),
        )
        for item in value
        if isinstance(item, dict)
    )


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _plan_handoff_status(value: Any) -> PlanHandoffStatus | None:
    text = _string(value)
    if not text:
        return None
    try:
        return PlanHandoffStatus(text)
    except ValueError:
        return None
