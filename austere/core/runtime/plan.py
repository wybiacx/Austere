from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class PlanStateKey(StrEnum):
    PLAN = "plan"


PLAN_ENTER_REQUEST_KEY = "plan_enter_request"
PLAN_ENTER_USED_KEY = "plan_enter_used_this_turn"

# Leading marker for every message that hands control back from plan mode to
# the ordinary ReAct loop (review approve/cancel handoffs, and the redirect
# cancel in begin_turn). Without it the react agent may keep believing it is
# still in plan mode — especially after an agent-initiated enter_plan_mode,
# whose "Entering plan mode" tool result stays visible in react context.
PLAN_MODE_EXITED_MARKER = "[plan mode exited]"


class PlanReviewAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    CHAT = "chat"
    DEFER = "defer"
    CANCEL = "cancel"


@dataclass(frozen=True)
class PlanReviewRequest:
    plan_text: str
    version: int
    request: str


@dataclass(frozen=True)
class PlanReviewResult:
    action: PlanReviewAction | str
    feedback: str = ""


def init_plan_state(state: Any, request: str) -> dict[str, Any]:
    plan = {
        "active": True,
        "status": "drafting",
        "plan_id": str(uuid.uuid4()),
        "request": request,
        "current": "",
        "version": 0,
        "last_feedback": "",
        "approved_plan": "",
    }
    state.data[PlanStateKey.PLAN.value] = plan
    return plan


def get_plan_state(state: Any) -> dict[str, Any]:
    plan = state.data.get(PlanStateKey.PLAN.value)
    if not isinstance(plan, dict):
        plan = init_plan_state(state, "")
    else:
        plan.setdefault("plan_id", str(uuid.uuid4()))
    return plan


def is_plan_active(state: Any) -> bool:
    plan = state.data.get(PlanStateKey.PLAN.value)
    return isinstance(plan, dict) and bool(plan.get("active"))


def request_plan_entry(state: Any, task: str) -> bool:
    """Record an agent-initiated request to enter plan mode.

    Returns False without touching state when a plan is already active, so the
    caller (the ``enter_plan_mode`` tool) can deny re-entry.
    """

    if is_plan_active(state):
        return False
    state.data[PLAN_ENTER_REQUEST_KEY] = task
    return True


def has_plan_entry_request(state: Any) -> bool:
    task = state.data.get(PLAN_ENTER_REQUEST_KEY)
    return isinstance(task, str) and bool(task.strip())


def pop_plan_entry_request(state: Any) -> str:
    task = state.data.pop(PLAN_ENTER_REQUEST_KEY, None)
    return task.strip() if isinstance(task, str) else ""


def clear_plan_entry_request(state: Any) -> None:
    state.data.pop(PLAN_ENTER_REQUEST_KEY, None)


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


def mark_plan_drafting(state: Any) -> dict[str, Any]:
    plan = get_plan_state(state)
    plan["active"] = True
    plan["status"] = "drafting"
    return plan


def mark_plan_inspecting(state: Any) -> dict[str, Any]:
    plan = get_plan_state(state)
    plan["active"] = True
    plan["status"] = "inspecting"
    return plan


def store_plan_draft(state: Any, text: str) -> dict[str, Any]:
    plan = get_plan_state(state)
    plan["active"] = True
    plan["status"] = "review"
    plan["current"] = text
    plan["version"] = int(plan.get("version") or 0) + 1
    return plan


def store_plan_feedback(state: Any, feedback: str) -> dict[str, Any]:
    plan = get_plan_state(state)
    plan["active"] = True
    plan["status"] = "revising"
    plan["last_feedback"] = feedback
    return plan


def mark_plan_approved(state: Any, plan_text: str) -> dict[str, Any]:
    plan = get_plan_state(state)
    plan["active"] = False
    plan["status"] = "approved"
    plan["approved_plan"] = plan_text
    plan["current"] = plan_text
    return plan


def mark_plan_deferred(state: Any, reason: str = "") -> dict[str, Any]:
    plan = get_plan_state(state)
    plan["active"] = True
    plan["status"] = "deferred"
    if reason:
        plan["defer_reason"] = reason
    return plan


def mark_plan_canceled(state: Any, reason: str = "") -> dict[str, Any]:
    plan = get_plan_state(state)
    plan["active"] = False
    plan["status"] = "canceled"
    if reason:
        plan["cancel_reason"] = reason
    return plan
