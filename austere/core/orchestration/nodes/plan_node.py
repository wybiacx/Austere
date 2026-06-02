from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import replace

from austere.core.llm import BaseLLM
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.plan import (
    PlanReviewAction,
    PlanReviewRequest,
    PlanReviewResult,
    get_plan_state,
    mark_plan_approved,
    mark_plan_canceled,
    mark_plan_drafting,
    mark_plan_inspecting,
    store_plan_draft,
    store_plan_feedback,
)
from austere.core.tools.executor import ToolExecutor

PlanReviewCallback = Callable[[PlanReviewRequest], PlanReviewResult | Awaitable[PlanReviewResult]]

APPROVED_PLAN_MESSAGE = """\
The user approved this plan. Execute the task according to the approved plan:

{plan_text}
"""


class PlanDraftNode:
    def __init__(self, id: str, llm: BaseLLM):
        self.id = id
        self._llm_node = LLMNode(id, llm)

    async def run(self, ctx: NodeContext) -> NodeResult:
        mark_plan_drafting(ctx.state)
        result = await self._llm_node.run(ctx)
        _mark_messages_plan_internal(result)
        if result.tool_calls:
            mark_plan_inspecting(ctx.state)
            result.outcome = "tools"
            return result

        store_plan_draft(ctx.state, result.output_text)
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
            return NodeResult(
                messages=[{"role": "user", "content": APPROVED_PLAN_MESSAGE.format(plan_text=plan_text).strip()}],
                message_metadata={0: {"react_context": True, "plan_approved": True, "approved_plan": plan_text}},
                output_text="plan approved",
                outcome="approved",
            )

        if action in {PlanReviewAction.REJECT, PlanReviewAction.CHAT}:
            store_plan_feedback(ctx.state, feedback)
            label = "reject" if action == PlanReviewAction.REJECT else "chat"
            return NodeResult(
                messages=[{"role": "user", "content": _feedback_message(label, feedback)}],
                message_metadata={0: {"plan_internal": True}},
                output_text=feedback,
                outcome="revise",
            )

        if action == PlanReviewAction.DEFER:
            return NodeResult(pause=True, output_text="plan review deferred", outcome="deferred")

        mark_plan_canceled(ctx.state, feedback or "plan review canceled")
        return NodeResult(stop=True, output_text="plan review canceled", outcome="canceled")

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


class PlanToolNode:
    def __init__(self, id: str, executor: ToolExecutor):
        self.id = id
        self._tool_node = ToolNode(id, executor)

    async def run(self, ctx: NodeContext) -> NodeResult:
        result = await self._tool_node.run(ctx)
        result.tool_observations = [
            replace(observation, metadata={**observation.metadata, "plan_internal": True})
            for observation in result.tool_observations
        ]
        return result


def _mark_messages_plan_internal(result: NodeResult) -> None:
    for index, _message in enumerate(result.messages):
        result.message_metadata[index] = {
            **result.message_metadata.get(index, {}),
            "plan_internal": True,
        }
