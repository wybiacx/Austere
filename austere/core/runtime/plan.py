from __future__ import annotations

from enum import StrEnum
from typing import Any


class PlanStateKey(StrEnum):
    PLAN = "plan"


PLAN_ENTER_USED_KEY = "plan_enter_used_this_turn"

# Keys only the removed plan-review subgraph wrote. Their presence marks a
# legacy snapshot whose plan state must be normalized instead of trusted.
_LEGACY_PLAN_KEYS = ("status", "version", "current", "request", "last_feedback", "approved_plan")


def activate_plan_mode(state: Any, task: str = "", *, entered_by: str = "user") -> dict[str, Any]:
    """Turn plan mode on.

    Plan mode is a persistent run-state flag: while active, the context layer
    switches gate/llm to the planner profile and the restricted read-only tool
    surface, and the executor denies non-planner tools at invocation time. It
    survives across user turns; only an approved ``exit_plan_mode`` call or an
    explicit user command turns it off.
    """

    plan = {"active": True, "task": task, "entered_by": entered_by}
    state.data[PlanStateKey.PLAN.value] = plan
    return plan


def deactivate_plan_mode(state: Any) -> None:
    state.data[PlanStateKey.PLAN.value] = {"active": False}


def is_plan_active(state: Any) -> bool:
    plan = state.data.get(PlanStateKey.PLAN.value)
    return isinstance(plan, dict) and bool(plan.get("active"))


def get_plan_task(state: Any) -> str:
    plan = state.data.get(PlanStateKey.PLAN.value)
    if not isinstance(plan, dict):
        return ""
    task = plan.get("task")
    return task if isinstance(task, str) else ""


def plan_entered_by(state: Any) -> str:
    plan = state.data.get(PlanStateKey.PLAN.value)
    if not isinstance(plan, dict):
        return ""
    entered_by = plan.get("entered_by")
    return entered_by if isinstance(entered_by, str) else ""


def normalize_plan_state(state: Any) -> None:
    """Neutralize plan state persisted by the removed plan-review subgraph.

    Legacy snapshots carry review-loop keys (status/version/current/...) and
    may be active mid-draft; the collapsed runtime cannot resume that loop, so
    the flag is cleared rather than flipping the context switch on
    half-torn-down state.
    """

    plan = state.data.get(PlanStateKey.PLAN.value)
    if isinstance(plan, dict) and any(key in plan for key in _LEGACY_PLAN_KEYS):
        state.data[PlanStateKey.PLAN.value] = {"active": False}


def mark_plan_entry_used(state: Any) -> None:
    """Record that the agent already auto-entered plan mode this user turn.

    The per-turn limit is mechanical abuse control: `enter_plan_mode` denies
    while the flag is set, and `begin_turn`/`begin_plan_turn` clear it at the
    next user input. The flag persists with the run snapshot on purpose — a
    mid-turn resume stays limited until a new user turn starts.
    """

    state.data[PLAN_ENTER_USED_KEY] = True


def plan_entry_used(state: Any) -> bool:
    return bool(state.data.get(PLAN_ENTER_USED_KEY))


def clear_plan_entry_used(state: Any) -> None:
    state.data.pop(PLAN_ENTER_USED_KEY, None)
