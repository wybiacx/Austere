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


class PlanClarificationAction(StrEnum):
    ANSWER = "answer"
    DEFER = "defer"
    CANCEL = "cancel"


@dataclass(frozen=True)
class PlanClarificationQuestion:
    id: str
    question: str
    why: str = ""


@dataclass(frozen=True)
class PlanClarificationRequest:
    questions: list[PlanClarificationQuestion]
    round: int
    request: str


@dataclass(frozen=True)
class PlanClarificationResult:
    action: PlanClarificationAction | str
    answer: str = ""
    feedback: str = ""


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
        "clarification_round": 0,
        "clarification_questions": [],
        "clarification_answers": [],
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


def store_plan_clarification_questions(
    state: Any,
    questions: list[PlanClarificationQuestion],
) -> dict[str, Any]:
    plan = get_plan_state(state)
    round_number = int(plan.get("clarification_round") or 0) + 1
    plan["active"] = True
    plan["status"] = "clarify"
    plan["clarification_round"] = round_number
    plan["clarification_questions"] = [
        {"id": question.id, "question": question.question, "why": question.why} for question in questions
    ]
    return plan


def store_plan_clarification_answer(state: Any, answer: str) -> dict[str, Any]:
    plan = get_plan_state(state)
    questions = list(plan.get("clarification_questions") or [])
    round_number = int(plan.get("clarification_round") or 0)
    answers = list(plan.get("clarification_answers") or [])
    answers.append(
        {
            "round": round_number,
            "questions": questions,
            "answer": answer,
        }
    )
    plan["active"] = True
    plan["status"] = "clarified"
    plan["last_clarification_answer"] = answer
    plan["clarification_answers"] = answers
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
