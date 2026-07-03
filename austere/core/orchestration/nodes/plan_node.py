from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from austere.core.context.history_metadata import HistoryMetadata, PlanHandoffStatus, plan_handoff_metadata
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import ModelRouter
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.llm_struct_node import LLMStructNode
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.plan import (
    PLAN_MODE_EXITED_MARKER,
    PlanReviewAction,
    PlanReviewRequest,
    PlanReviewResult,
    get_plan_state,
    init_plan_state,
    mark_plan_approved,
    mark_plan_canceled,
    mark_plan_deferred,
    mark_plan_drafting,
    mark_plan_inspecting,
    pop_plan_entry_request,
    store_plan_draft,
    store_plan_feedback,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_TOOL,
    normalize_ask_user_question_arguments,
)

PlanReviewCallback = Callable[[PlanReviewRequest], PlanReviewResult | Awaitable[PlanReviewResult]]


class PlanDraftNode:
    def __init__(self, id: str, model_router: ModelRouter):
        self.id = id
        self._llm_node = LLMStructNode(id, model_router, purpose="plan_draft")

    async def run(self, ctx: NodeContext) -> NodeResult:
        mark_plan_drafting(ctx.state)
        result = await self._llm_node.run(ctx)
        _mark_messages_plan_internal(result)
        if result.stop or result.pause:
            return result
        if result.tool_calls:
            mark_plan_inspecting(ctx.state)
            result.outcome = "tools"
            return result

        plan_text = result.output_text.strip()
        if not plan_text:
            mark_plan_canceled(ctx.state, "planner returned empty output")
            result.output_text = "planner returned empty output"
            result.stop = True
            result.outcome = "canceled"
            return result

        store_plan_draft(ctx.state, plan_text)
        result.output_text = plan_text
        result.outcome = "review"
        return result


class PlanReviewNode:
    def __init__(self, id: str, review_callback: PlanReviewCallback | None = None):
        self.id = id
        self.review_callback = review_callback

    async def run(self, ctx: NodeContext) -> NodeResult:
        plan = get_plan_state(ctx.state)
        plan_text = str(plan.get("current") or "")
        request = str(plan.get("request") or "")
        version = int(plan.get("version") or 0)

        review = await self._request_review(PlanReviewRequest(plan_text=plan_text, version=version, request=request))
        action = _coerce_action(review.action)
        feedback = review.feedback.strip()

        if action == PlanReviewAction.APPROVE:
            mark_plan_approved(ctx.state, plan_text)
            return _message_result(
                build_plan_review_handoff(ctx, action, plan_text, feedback),
                attachment_blocks=_plan_request_attachment_blocks(ctx),
                message_metadata={
                    0: _handoff_metadata(ctx.state, PlanHandoffStatus.APPROVED, plan_text, approved=True)
                },
                output_text="plan approved",
                outcome="approved",
            )

        if action in {PlanReviewAction.REJECT, PlanReviewAction.CHAT}:
            store_plan_feedback(ctx.state, feedback)
            label = "reject" if action == PlanReviewAction.REJECT else "chat"
            return _message_result(
                _feedback_message(label, feedback),
                message_metadata={0: HistoryMetadata(plan_internal=True)},
                output_text=feedback,
                outcome="revise",
            )

        if action == PlanReviewAction.DEFER:
            mark_plan_deferred(ctx.state, feedback)
            result = _message_result(
                build_plan_review_handoff(ctx, action, plan_text, feedback),
                message_metadata={0: _handoff_metadata(ctx.state, PlanHandoffStatus.DEFERRED, plan_text)},
                output_text="plan review deferred",
                outcome="deferred",
            )
            result.pause = True
            return result

        mark_plan_canceled(ctx.state, feedback or "plan review canceled")
        result = _message_result(
            build_plan_review_handoff(ctx, action, plan_text, feedback),
            message_metadata={0: _handoff_metadata(ctx.state, PlanHandoffStatus.CANCELED, plan_text)},
            output_text="plan review canceled",
            outcome="canceled",
        )
        result.stop = True
        return result

    async def _request_review(self, request: PlanReviewRequest) -> PlanReviewResult:
        if self.review_callback is None:
            return PlanReviewResult(
                action=PlanReviewAction.CANCEL,
                feedback="plan review unavailable",
            )
        result = self.review_callback(request)
        if inspect.isawaitable(result):
            result = await result
        return result


def _coerce_action(action: PlanReviewAction | str) -> PlanReviewAction:
    try:
        return action if isinstance(action, PlanReviewAction) else PlanReviewAction(str(action))
    except ValueError:
        return PlanReviewAction.CANCEL


def _feedback_message(kind: str, feedback: str) -> str:
    text = feedback or "(no feedback provided)"
    return f"Plan review {kind} feedback:\n{text}"


def build_plan_review_handoff(
    ctx: NodeContext,
    action: PlanReviewAction,
    plan_text: str,
    review_feedback: str = "",
) -> str:
    plan = get_plan_state(ctx.state)
    request = str(plan.get("request") or "").strip()
    status = _handoff_status(action)
    discussion = _planning_discussion(ctx, review_feedback)
    lines = []
    if status in {PlanHandoffStatus.APPROVED, PlanHandoffStatus.CANCELED}:
        # Explicit exit marker so the react agent never mistakes itself for
        # still being in plan mode. Deferred keeps the plan pending, so it is
        # not an exit.
        lines.append(PLAN_MODE_EXITED_MARKER)
    lines.extend(
        [
            f"Review result: {status}",
            _handoff_instruction(status),
            "",
        ]
    )
    if request:
        lines.extend(["Original request:", request, ""])
    plan_heading = "Approved plan:" if status == "approved" else "Current plan:"
    lines.extend([plan_heading, plan_text.strip() or "(no plan text)", ""])
    if discussion:
        lines.extend(["User planning decisions and constraints:", *discussion, ""])
    lines.extend(
        [
            "Execution precedence:",
            "- The latest plan review handoff for the same plan supersedes earlier handoffs.",
            "- Later user planning feedback supersedes earlier feedback when they conflict.",
            "- Do not execute unapproved or canceled plans unless the user explicitly asks to use them later.",
        ]
    )
    return "\n".join(lines).strip()


def _handoff_status(action: PlanReviewAction) -> PlanHandoffStatus:
    if action == PlanReviewAction.APPROVE:
        return PlanHandoffStatus.APPROVED
    if action == PlanReviewAction.DEFER:
        return PlanHandoffStatus.DEFERRED
    return PlanHandoffStatus.CANCELED


def _handoff_instruction(status: PlanHandoffStatus) -> str:
    if status == PlanHandoffStatus.APPROVED:
        return "The user approved this plan. Execute it according to the approved planning context."
    if status == PlanHandoffStatus.DEFERRED:
        return (
            "The user deferred this plan review. This plan is not approved and must not be executed unless the "
            "user later resumes, approves, or explicitly asks to use it."
        )
    return (
        "The user canceled this plan. Do not execute this plan unless the user explicitly reopens or restates the task."
    )


def _planning_discussion(ctx: NodeContext, review_feedback: str) -> list[str]:
    entries: list[str] = []
    for item in _current_plan_items(ctx):
        metadata = item.metadata
        if metadata.run_id != ctx.run_id:
            continue
        if item.kind == HistoryItemKind.TOOL_RESULT and metadata.node_id == "plan_tools":
            entries.extend(_ask_user_question_entries(item.content))
        elif item.kind == HistoryItemKind.MESSAGE and metadata.node_id == "plan_review":
            text = _message_text(item.content).strip()
            if text.startswith("Plan review reject feedback:") or text.startswith("Plan review chat feedback:"):
                entries.append(f"- {text}")
    if review_feedback:
        entries.append(f"- Current review feedback: {review_feedback}")
    return entries


def _current_plan_items(ctx: NodeContext) -> list[Any]:
    items = list(ctx.history.items())
    start = 0
    for index, item in enumerate(items):
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        metadata = item.metadata
        if metadata.node_id != "plan_request":
            continue
        if metadata.run_id != ctx.run_id:
            continue
        start = index
    return items[start:]


def _ask_user_question_entries(observation: Any) -> list[str]:
    if getattr(observation, "tool_name", "") != ASK_USER_QUESTION_TOOL:
        return []
    result = getattr(observation, "result", None)
    if result is None or getattr(result, "status", "") != "ok":
        return []
    arguments = getattr(observation, "arguments", {})
    if isinstance(arguments, dict):
        arguments = normalize_ask_user_question_arguments(arguments)
    questions = arguments.get("questions") if isinstance(arguments, dict) else None
    data = getattr(result, "data", None)
    answers = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(questions, list) or not isinstance(answers, dict):
        return []

    entries: list[str] = []
    for question in questions:
        if not isinstance(question, dict):
            continue
        question_id = str(question.get("id") or "")
        answer = answers.get(question_id)
        if not isinstance(answer, dict):
            continue
        answer_text = str(answer.get("text") or "").strip()
        if not answer_text:
            continue
        question_text = str(question.get("question") or question_id).strip()
        entries.append(f"- {question_text}: {answer_text}")
        why = str(question.get("why") or "").strip()
        if why:
            entries.append(f"  Reason this mattered: {why}")
    return entries


def _message_text(message: Any) -> str:
    if not isinstance(message, LLMMessage):
        return ""
    return "\n".join(block.text for block in message.content if isinstance(block, TextBlock))


def _handoff_metadata(
    state: Any,
    status: PlanHandoffStatus,
    plan_text: str,
    *,
    approved: bool = False,
) -> HistoryMetadata:
    plan = get_plan_state(state)
    return plan_handoff_metadata(
        status=status,
        plan_id=str(plan.get("plan_id") or ""),
        plan_version=int(plan.get("version") or 0),
        approved=approved,
        approved_plan=plan_text if approved else "",
    )


class PlanToolNode:
    def __init__(self, id: str, executor: ToolExecutor):
        self.id = id
        self._tool_node = ToolNode(id, executor)

    async def run(self, ctx: NodeContext) -> NodeResult:
        return await self._tool_node.run(ctx)


class PlanEnterNode:
    """Bridge from an agent-initiated ``enter_plan_mode`` call into the planner.

    Performs mid-graph what ``begin_plan_turn`` does at the turn boundary:
    appends the ``plan_request`` anchor message (the index
    ``PlanDraftContextBuilder`` uses to assemble planner context) and
    initializes plan state. Routing then follows the plain edge to
    ``plan_draft``.
    """

    def __init__(self, id: str):
        self.id = id

    async def run(self, ctx: NodeContext) -> NodeResult:
        task = pop_plan_entry_request(ctx.state)
        init_plan_state(ctx.state, task)
        return NodeResult(
            llm_messages=[_user_message(task)],
            message_metadata={
                0: HistoryMetadata(node_id="plan_request", plan=True, plan_internal=True),
            },
            output_text="entering plan mode",
            outcome="plan_requested",
        )


def _mark_messages_plan_internal(result: NodeResult) -> None:
    count = len(result.llm_messages)
    for index in range(count):
        result.message_metadata[index] = (result.message_metadata.get(index) or HistoryMetadata()).merge(
            HistoryMetadata(plan_internal=True)
        )


def _user_message(content: str) -> LLMMessage:
    return LLMMessage(role="user", content=[TextBlock(content)] if content else [])


def _plan_request_attachment_blocks(ctx: NodeContext) -> list[TextBlock | ImageBlock]:
    plan = get_plan_state(ctx.state)
    request = str(plan.get("request") or "")
    for item in reversed(list(ctx.history.items(kind=HistoryItemKind.MESSAGE))):
        metadata = item.metadata
        if metadata.node_id != "plan_request" or metadata.run_id != ctx.run_id:
            continue
        message = item.content if isinstance(item.content, LLMMessage) else None
        if message is None or message.role != "user":
            continue
        blocks: list[TextBlock | ImageBlock] = []
        for block in message.content:
            if isinstance(block, ImageBlock):
                blocks.append(block)
            elif isinstance(block, TextBlock) and block.text.startswith("Attachments:\n"):
                blocks.append(block)
        request_matches = not request or any(
            isinstance(block, TextBlock) and request in block.text for block in message.content
        )
        if blocks and request_matches:
            return blocks
    return []


def _message_result(
    content: str,
    *,
    attachment_blocks: list[TextBlock | ImageBlock] | None = None,
    message_metadata: dict[int, HistoryMetadata],
    output_text: str,
    outcome: str,
) -> NodeResult:
    message = _user_message(content)
    if attachment_blocks:
        message = replace(message, content=[*message.content, *attachment_blocks])
    return NodeResult(
        llm_messages=[message],
        message_metadata=message_metadata,
        output_text=output_text,
        outcome=outcome,
    )
