from __future__ import annotations

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from austere.api.errors import AustereExecutionError
from austere.api.types import FinishReason
from austere.app.interactions import HEADLESS_AUTO_DENY_REASON
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL
from austere.core.tools.implementations.user_question import AskUserQuestionResult
from austere.core.tools.implementations.user_question.answers import build_question_answer
from austere.core.tools.implementations.user_question.provider import normalize_ask_user_questions


@dataclass(frozen=True)
class ApprovalPreview:
    tool: str
    path: str
    kind: str
    diff: str = ""
    content: str = ""
    match_count: int = 0
    expected: int = 1
    truncated: bool = False
    error: str = ""


@dataclass(frozen=True)
class ApprovalRequest:
    run_id: str
    tool_call_id: str
    step_id: str
    tool_name: str
    arguments: dict[str, Any]
    risk: str | None
    execution_sandboxed: bool | None
    preview: ApprovalPreview | None = None


@dataclass(frozen=True)
class ApprovalDecision:
    action: Literal["approve", "deny", "cancel"]
    feedback: str = ""


@dataclass(frozen=True)
class QuestionChoice:
    id: str
    label: str


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    choices: tuple[QuestionChoice, ...]
    multiple: bool = False
    why: str = ""


@dataclass(frozen=True)
class QuestionRequest:
    run_id: str
    tool_call_id: str
    step_id: str
    questions: tuple[Question, ...]


@dataclass(frozen=True)
class QuestionAnswer:
    selected: tuple[str, ...] = ()
    custom: str = ""


@dataclass(frozen=True)
class QuestionResponse:
    answers: dict[str, QuestionAnswer] = field(default_factory=dict)
    canceled: bool = False
    feedback: str = ""


ApprovalCallback = Callable[[ApprovalRequest], Awaitable[ApprovalDecision]]
QuestionCallback = Callable[[QuestionRequest], Awaitable[QuestionResponse]]


class CallbackInteractions:
    def __init__(
        self,
        on_approval: ApprovalCallback | None,
        on_question: QuestionCallback | None,
        on_denied: Literal["stop", "continue"],
    ) -> None:
        self.on_approval = on_approval
        self.on_question = on_question
        self.on_denied = on_denied
        self.stop_reason: FinishReason | None = None
        # The host callback currently being awaited: (kind, tool_call_id).
        self.pending: tuple[Literal["approval", "question"], str] | None = None

    async def _await_host(
        self, kind: Literal["approval", "question"], invocation: ToolInvocation, call: Awaitable[Any]
    ) -> Any:
        self.pending = (kind, invocation.tool_call_id)
        try:
            return await call
        finally:
            self.pending = None

    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult:
        try:
            if self.on_approval is None:
                decision = ApprovalDecision("deny")
            else:
                decision = await self._await_host(
                    "approval",
                    invocation,
                    self.on_approval(
                        ApprovalRequest(
                            run_id=invocation.run_id,
                            tool_call_id=invocation.tool_call_id,
                            step_id=invocation.step_id,
                            tool_name=invocation.tool_name,
                            arguments=deepcopy(invocation.arguments),
                            risk=invocation.risk.value if invocation.risk else None,
                            execution_sandboxed=invocation.execution_sandboxed,
                            preview=ApprovalPreview(**asdict(invocation.preview)) if invocation.preview else None,
                        )
                    ),
                )
            if not isinstance(decision, ApprovalDecision) or decision.action not in {"approve", "deny", "cancel"}:
                raise ValueError("approval callback must return ApprovalDecision")
            if not isinstance(decision.feedback, str):
                raise ValueError("approval feedback must be a string")
        except Exception as exc:
            raise AustereExecutionError(f"Approval callback failed: {exc}", code="interaction_error") from exc
        approved = decision.action == "approve"
        if invocation.tool_name == EXIT_PLAN_MODE_TOOL and decision.action == "deny" and decision.feedback.strip():
            # Plan revision, as in the TUI: the denied exit carries the
            # feedback and the same turn keeps planning, regardless of
            # on_denied (which governs finding alternatives to a denial).
            return ToolApprovalResult(
                approved=False,
                feedback=decision.feedback,
                continue_batch=False,
                continue_graph=True,
            )
        proceed = approved or (decision.action == "deny" and self.on_denied == "continue")
        if not proceed:
            self.stop_reason = "approval_canceled" if decision.action == "cancel" else "approval_denied"
        return ToolApprovalResult(
            approved=approved,
            feedback=decision.feedback,
            reason=HEADLESS_AUTO_DENY_REASON if self.on_approval is None and proceed else "",
            continue_batch=proceed,
            continue_graph=proceed,
        )

    async def request_user_questions(self, invocation: ToolInvocation) -> AskUserQuestionResult:
        try:
            questions = normalize_ask_user_questions(invocation.arguments["questions"])
            if self.on_question is None:
                response = QuestionResponse(canceled=True)
            else:
                request = QuestionRequest(
                    run_id=invocation.run_id,
                    tool_call_id=invocation.tool_call_id,
                    step_id=invocation.step_id,
                    questions=tuple(
                        Question(
                            id=q["id"],
                            text=q["question"],
                            multiple=q["mode"] == "multiple",
                            why=q.get("why", ""),
                            choices=tuple(QuestionChoice(o["id"], o["label"]) for o in q["options"]),
                        )
                        for q in questions
                    ),
                )
                response = await self._await_host("question", invocation, self.on_question(request))
            if not isinstance(response, QuestionResponse) or type(response.canceled) is not bool:
                raise ValueError("question callback must return QuestionResponse")
            if not isinstance(response.feedback, str) or not isinstance(response.answers, dict):
                raise ValueError("invalid question response")
            if response.canceled or not response.answers:
                self.stop_reason = "question_unanswered"
                return AskUserQuestionResult(answered=False, feedback=response.feedback, continue_graph=False)
            if set(response.answers) != {q["id"] for q in questions}:
                raise ValueError("answers must cover exactly the requested question ids")
            answers = {}
            for question in questions:
                answer = response.answers[question["id"]]
                if not isinstance(answer, QuestionAnswer) or not isinstance(answer.custom, str):
                    raise ValueError("each answer must be a QuestionAnswer")
                if not isinstance(answer.selected, (tuple, list)) or not all(
                    isinstance(s, str) for s in answer.selected
                ):
                    raise ValueError("selected must contain option ids")
                selected = list(answer.selected)
                allowed = {o["id"] for o in question["options"]}
                if len(set(selected)) != len(selected) or not set(selected) <= allowed:
                    raise ValueError("answer contains duplicate or unknown option ids")
                if question["mode"] == "single" and len(selected) + bool(answer.custom.strip()) > 1:
                    raise ValueError("single-choice questions accept one selection or custom response")
                if not selected and not answer.custom.strip():
                    raise ValueError("each question needs a selection or custom response")
                answers[question["id"]] = build_question_answer(question, selected, answer.custom)
            return AskUserQuestionResult(answered=True, answers=answers, continue_graph=True)
        except Exception as exc:
            raise AustereExecutionError(f"Question callback failed: {exc}", code="interaction_error") from exc
