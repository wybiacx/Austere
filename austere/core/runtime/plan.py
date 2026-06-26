from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class PlanStateKey(StrEnum):
    PLAN = "plan"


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
