# Declared as a namespace: upper layers call its file primitives through the
# module attribute, so a patch on the module reaches every caller.
from austere.core.runtime import rollback
from austere.core.runtime.compaction_state import clear_compact_completed, request_force_compact
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.human import is_awaiting_human, is_waiting_for_human
from austere.core.runtime.interrupts import (
    InterruptReason,
    InterruptStateKey,
    clear_user_stop,
    is_user_stop_requested,
    record_cancel_reason,
    request_user_stop,
    take_cancel_reason,
)
from austere.core.runtime.plan import (
    PlanStateKey,
    activate_plan_mode,
    clear_plan_entry_used,
    deactivate_plan_mode,
    get_plan_file,
    get_plan_task,
    is_plan_active,
    mark_plan_entry_used,
    normalize_plan_state,
)
from austere.core.runtime.rollback import RollbackPreview, RollbackResult
from austere.core.runtime.run import Run, RunState
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.runtime.tool_recovery import clear_recovered_stop_after_batch, mark_recovered_stop_after_batch
from austere.core.runtime.turn_state import (
    drop_pending_tool_calls,
    enter_manual_compact,
    reopen_for_input,
    stop_after_recovery,
)

__all__ = [
    "activate_plan_mode",
    "clear_compact_completed",
    "clear_plan_entry_used",
    "clear_recovered_stop_after_batch",
    "clear_user_stop",
    "deactivate_plan_mode",
    "drop_pending_tool_calls",
    "enter_manual_compact",
    "Event",
    "EventKind",
    "get_plan_file",
    "get_plan_task",
    "InterruptReason",
    "InterruptStateKey",
    "is_awaiting_human",
    "is_plan_active",
    "is_user_stop_requested",
    "is_waiting_for_human",
    "mark_plan_entry_used",
    "mark_recovered_stop_after_batch",
    "normalize_plan_state",
    "PlanStateKey",
    "record_cancel_reason",
    "reopen_for_input",
    "request_force_compact",
    "request_user_stop",
    "rollback",
    "RollbackPreview",
    "RollbackResult",
    "Run",
    "RunState",
    "Step",
    "StepOutput",
    "stop_after_recovery",
    "take_cancel_reason",
    "Usage",
]
