"""Interaction bridge: SDK approval/question callbacks become protocol requests.

Each callback publishes ``interaction.requested`` and waits, without a
timeout, for ``interaction.respond``; command handling continues meanwhile.
Stopping the turn or closing the session cancels the wait and publishes
``interaction.resolved`` with outcome ``canceled``.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from austere.api import (
    ApprovalDecision,
    ApprovalRequest,
    HostToolCall,
    HostToolResult,
    QuestionAnswer,
    QuestionRequest,
    QuestionResponse,
)
from austere.host import mapping, protocol
from austere.host.dispatch import RpcError

PLAN_REVIEW_TOOL = "exit_plan_mode"
# Remember this many finished interactions so late or repeated answers get a precise error.
RESOLVED_MEMORY = 1024

_RESPONSE_SCHEMAS: dict[str, type] = {
    "approval": protocol.ApprovalResponse,
    "plan_review": protocol.PlanReviewResponse,
    "question": protocol.QuestionReply,
    "host_tool": protocol.HostToolResponse,
}


def question_answer_problems(request: QuestionRequest, reply: dict[str, Any]) -> list[str]:
    """The SDK's answer rules, checked before the answer reaches it.

    The SDK validates only after the callback returns and ends the whole turn
    with ``interaction_error`` on a bad answer; the protocol rejects the
    answer instead and keeps the interaction pending. Mirrored rules are kept
    honest by a drift test that runs the same cases through the SDK.
    """
    answers = reply.get("answers") or {}
    if reply.get("canceled") or not answers:
        return []  # the SDK treats both as "unanswered" and stops the turn
    expected = {question.id for question in request.questions}
    if set(answers) != expected:
        return [f"answers must cover exactly the question ids {sorted(expected)}"]
    problems: list[str] = []
    for question in request.questions:
        answer = answers[question.id]
        selected = answer.get("selected", [])
        custom = answer.get("custom", "")
        allowed = {choice.id for choice in question.choices}
        if len(set(selected)) != len(selected) or not set(selected) <= allowed:
            problems.append(f"answers.{question.id}: duplicate or unknown option ids (allowed: {sorted(allowed)})")
        elif not question.multiple and len(selected) + bool(custom.strip()) > 1:
            problems.append(f"answers.{question.id}: a single-choice question takes one selection or a custom answer")
        elif not selected and not custom.strip():
            problems.append(f"answers.{question.id}: select an option or give a custom answer")
    return problems


@dataclass
class _Pending:
    interaction_id: str
    kind: str
    turn_id: str
    request: ApprovalRequest | QuestionRequest | HostToolCall
    future: asyncio.Future[dict[str, Any]]


class InteractionBridge:
    def __init__(
        self,
        emit: Callable[[str, dict[str, Any]], None],
        session_id: Callable[[], str],
        turn_id: Callable[[], str | None],
    ) -> None:
        self._emit = emit
        self._session_id = session_id
        self._turn_id = turn_id
        self._pending: dict[str, _Pending] = {}
        self._resolved: OrderedDict[str, str] = OrderedDict()
        self.closing = False

    def current(self) -> tuple[str, str, str] | None:
        """(kind, interaction_id, tool_call_id) of the interaction the turn is waiting on, if any."""
        for pending in self._pending.values():
            return pending.kind, pending.interaction_id, pending.request.tool_call_id
        return None

    async def on_approval(self, request: ApprovalRequest) -> ApprovalDecision:
        if request.tool_name == PLAN_REVIEW_TOOL:
            reply = await self._ask("plan_review", request, mapping.plan_review_payload(request))
            feedback = reply.get("feedback", "")
            if reply["action"] == "approve":
                return ApprovalDecision("approve", feedback)
            if reply["action"] == "revise":
                # A denial with feedback is the SDK's "revise the plan" signal.
                return ApprovalDecision("deny", feedback)
            return ApprovalDecision("deny")
        reply = await self._ask("approval", request, mapping.approval_payload(request))
        return ApprovalDecision(reply["action"], reply.get("feedback", ""))

    async def on_question(self, request: QuestionRequest) -> QuestionResponse:
        reply = await self._ask("question", request, mapping.question_payload(request))
        answers = {
            question_id: QuestionAnswer(tuple(answer.get("selected", ())), answer.get("custom", ""))
            for question_id, answer in (reply.get("answers") or {}).items()
        }
        return QuestionResponse(answers, canceled=reply.get("canceled", False), feedback=reply.get("feedback", ""))

    async def call_tool(self, call: HostToolCall, timeout: float | None) -> HostToolResult:
        """Run a host tool through the frontend; a timeout leaves the outcome unknown."""
        try:
            reply = await self._ask("host_tool", call, mapping.host_tool_payload(call), timeout=timeout)
        except TimeoutError:
            return HostToolResult(
                status="timeout",
                text=(
                    f"Host tool '{call.tool_name}' did not respond within {timeout:g}s; its outcome is unknown. "
                    "Verify through the application before retrying."
                ),
                error="timeout",
            )
        return HostToolResult(
            status=reply["status"], text=reply["text"], data=reply.get("data"), error=reply.get("error")
        )

    async def _ask(
        self,
        kind: str,
        request: ApprovalRequest | QuestionRequest | HostToolCall,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        interaction_id = uuid.uuid4().hex
        turn_id = self._turn_id() or ""
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[interaction_id] = _Pending(interaction_id, kind, turn_id, request, future)
        self._emit(
            "interaction.requested",
            {
                "session_id": self._session_id(),
                "run_id": request.run_id,
                "turn_id": turn_id,
                "interaction_id": interaction_id,
                "kind": kind,
                "tool_call_id": request.tool_call_id,
                "step_id": request.step_id,
                "request": payload,
            },
        )
        try:
            if timeout is None:
                return await future
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            if interaction_id in self._pending:
                self._finish(interaction_id, "canceled", "timeout")
            raise
        except asyncio.CancelledError:
            if interaction_id in self._pending:
                self._finish(interaction_id, "canceled", "session_closing" if self.closing else "turn_ended")
            raise

    def respond(self, interaction_id: str, reply: dict[str, Any]) -> None:
        pending = self._pending.get(interaction_id)
        if pending is None:
            outcome = self._resolved.get(interaction_id)
            if outcome is not None:
                raise RpcError(
                    "interaction_resolved", f"interaction {interaction_id} was already {outcome}", outcome=outcome
                )
            raise RpcError("interaction_not_found", f"no pending interaction {interaction_id}")
        if pending.future.done():
            # Canceled by a stop whose cleanup has not run yet.
            raise RpcError("interaction_resolved", f"interaction {interaction_id} was canceled", outcome="canceled")
        problems = protocol.validate(reply, _RESPONSE_SCHEMAS[pending.kind], "params.response")
        if not problems and pending.kind == "plan_review" and reply["action"] == "revise":
            if not reply.get("feedback", "").strip():
                problems = ["params.response.feedback: revise needs non-empty feedback"]
        if not problems and pending.kind == "question":
            assert isinstance(pending.request, QuestionRequest)
            problems = question_answer_problems(pending.request, reply)
        if problems:
            raise RpcError("invalid_params", "; ".join(problems), errors=problems, kind=pending.kind)
        pending.future.set_result(reply)
        self._finish(interaction_id, "answered", "answered")

    def _finish(self, interaction_id: str, outcome: str, reason: str) -> None:
        pending = self._pending.pop(interaction_id)
        self._resolved[interaction_id] = outcome
        while len(self._resolved) > RESOLVED_MEMORY:
            self._resolved.popitem(last=False)
        self._emit(
            "interaction.resolved",
            {
                "session_id": self._session_id(),
                "turn_id": pending.turn_id,
                "interaction_id": interaction_id,
                "outcome": outcome,
                "reason": reason,
            },
        )
