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

    # "file" is the per-activation plan-file pointer: empty until a successful
    # write_plan this session binds it to its target (a new file, or an
    # existing one the model explicitly rewrites). exit_plan_mode submits only
    # the pointed file, so stale content can never be submitted before the
    # current session writes — the guarantee is this reset, not file naming.
    plan = {"active": True, "task": task, "entered_by": entered_by, "file": ""}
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


def set_plan_file(state: Any, name: str) -> None:
    """Point the active planning session at its plan file.

    Set only by a successful write_plan. The pointer persists with the run
    state at node-boundary autosaves like the flag itself; a crash window that
    loses it degrades safely — exit_plan_mode errors and the model redrafts.
    """

    plan = state.data.get(PlanStateKey.PLAN.value)
    if isinstance(plan, dict):
        plan["file"] = name


def get_plan_file(state: Any) -> str:
    plan = state.data.get(PlanStateKey.PLAN.value)
    if not isinstance(plan, dict):
        return ""
    name = plan.get("file")
    return name if isinstance(name, str) else ""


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
