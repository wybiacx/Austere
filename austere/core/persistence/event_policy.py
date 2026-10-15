from __future__ import annotations

from typing import Any

from austere.core.runtime.event import EventKind

_DURABLE_EVENT_KINDS = {
    EventKind.BACKGROUND_TASK_KILLED.value,
    EventKind.BACKGROUND_TASK_NOTIFIED.value,
    EventKind.LLM_RETRYING.value,
    EventKind.NODE_FAILED.value,
    EventKind.PHASE_TRANSITION.value,
    EventKind.RUN_PAUSED.value,
    EventKind.REMINDER_DUE.value,
    EventKind.REMINDER_INVALIDATED.value,
    EventKind.RUN_COMPLETED.value,
    # Kept so a resumed run can still show the verdict a reviewed call carried
    # (`· dangerous`) — it is in no tool result or journal record.
    EventKind.SAFETY_REVIEWED.value,
    EventKind.SUBAGENT_TASK_NOTIFIED.value,
    EventKind.TOOL_INVOCATION_UNKNOWN.value,
    EventKind.TURN_FINISHED.value,
}


def is_durable_event(event: dict[str, Any]) -> bool:
    return str(event.get("kind", "")) in _DURABLE_EVENT_KINDS
