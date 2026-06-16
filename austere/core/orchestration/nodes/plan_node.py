from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from austere.core.context.memory_store import ItemKind
from austere.core.llm import ModelRouter
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock, serialize_llm_message_to_openai_chat
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.llm_struct_node import LLMStructNode
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.prompts.catalog import APPROVED_PLAN_MESSAGE, PLAN_DECISION_REPAIR_MESSAGE
from austere.core.runtime.plan import (
    PlanClarificationAction,
    PlanClarificationQuestion,
    PlanClarificationRequest,
    PlanClarificationResult,
    PlanReviewAction,
    PlanReviewRequest,
    PlanReviewResult,
    get_plan_state,
    mark_plan_approved,
    mark_plan_canceled,
    mark_plan_drafting,
    mark_plan_inspecting,
    store_plan_clarification_answer,
    store_plan_clarification_questions,
    store_plan_draft,
    store_plan_feedback,
)
from austere.core.tools.executor import ToolExecutor

PlanReviewCallback = Callable[[PlanReviewRequest], PlanReviewResult | Awaitable[PlanReviewResult]]
PlanClarificationCallback = Callable[
    [PlanClarificationRequest],
    PlanClarificationResult | Awaitable[PlanClarificationResult],
]


class PlanDraftNode:
    def __init__(self, id: str, model_router: ModelRouter):
        self.id = id
        self._llm_node = LLMStructNode(id, model_router, purpose="plan_json")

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

        try:
            decision = _parse_plan_decision(result.output_text)
        except ValueError as exc:
            if _consume_decision_parse_retry(ctx.state):
                message = _user_message(PLAN_DECISION_REPAIR_MESSAGE.format(error=exc))
                index = len(result.llm_messages or result.messages)
                result.llm_messages.append(message)
                result.messages.append(serialize_llm_message_to_openai_chat(message))
                result.message_metadata[index] = {"plan_internal": True}
                result.output_text = f"planner decision parse failed: {exc}"
                result.outcome = "retry"
                return result
            if not result.output_text.strip():
                mark_plan_canceled(ctx.state, "planner returned empty structured output")
                result.output_text = "planner returned empty structured output"
                result.stop = True
                result.outcome = "canceled"
                return result
            store_plan_draft(ctx.state, result.output_text)
            result.outcome = "review"
            return result

        _reset_decision_parse_retry(ctx.state)
        if decision["decision"] == "clarify":
            store_plan_clarification_questions(ctx.state, decision["questions"])
            result.outcome = "clarify"
            return result

        store_plan_draft(ctx.state, decision["plan"])
        result.output_text = decision["plan"]
        result.outcome = "review"
        return result


class PlanClarifyNode:
    def __init__(self, id: str, clarification_callback: PlanClarificationCallback | None = None):
        self.id = id
        self.clarification_callback = clarification_callback

    async def run(self, ctx: NodeContext) -> NodeResult:
        plan = get_plan_state(ctx.state)
        questions = _plan_questions(plan)
        request = str(plan.get("request") or "")
        round_number = int(plan.get("clarification_round") or 0)

        clarification = await self._request_clarification(
            PlanClarificationRequest(questions=questions, round=round_number, request=request)
        )
        action = _coerce_clarification_action(clarification.action)
        answer = clarification.answer.strip()
        feedback = clarification.feedback.strip()

        if action == PlanClarificationAction.ANSWER and answer:
            store_plan_clarification_answer(ctx.state, answer)
            return _message_result(
                _clarification_message(questions, answer),
                message_metadata={0: {"plan_internal": True}},
                output_text=answer,
                outcome="answered",
            )

        if action in {PlanClarificationAction.ANSWER, PlanClarificationAction.DEFER}:
            return NodeResult(pause=True, output_text="plan clarification deferred", outcome="deferred")

        mark_plan_canceled(ctx.state, feedback or "plan clarification canceled")
        return NodeResult(stop=True, output_text="plan clarification canceled", outcome="canceled")

    async def _request_clarification(self, request: PlanClarificationRequest) -> PlanClarificationResult:
        if self.clarification_callback is None:
            return PlanClarificationResult(
                action=PlanClarificationAction.DEFER,
                feedback="plan clarification unavailable",
            )
        result = self.clarification_callback(request)
        if inspect.isawaitable(result):
            result = await result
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
                APPROVED_PLAN_MESSAGE.format(plan_text=plan_text).strip(),
                attachment_blocks=_plan_request_attachment_blocks(ctx),
                message_metadata={0: {"react_context": True, "plan_approved": True, "approved_plan": plan_text}},
                output_text="plan approved",
                outcome="approved",
            )

        if action in {PlanReviewAction.REJECT, PlanReviewAction.CHAT}:
            store_plan_feedback(ctx.state, feedback)
            label = "reject" if action == PlanReviewAction.REJECT else "chat"
            return _message_result(
                _feedback_message(label, feedback),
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


def _coerce_clarification_action(action: PlanClarificationAction | str) -> PlanClarificationAction:
    try:
        return action if isinstance(action, PlanClarificationAction) else PlanClarificationAction(str(action))
    except ValueError:
        return PlanClarificationAction.CANCEL


def _feedback_message(kind: str, feedback: str) -> str:
    text = feedback or "(no feedback provided)"
    return f"Plan review {kind} feedback:\n{text}"


def _clarification_message(questions: list[PlanClarificationQuestion], answer: str) -> str:
    rendered_questions = "\n".join(
        f"{index}. [{question.id}] {question.question}" for index, question in enumerate(questions, start=1)
    )
    return f"Plan clarification answer:\n{rendered_questions}\n\nUser answer:\n{answer}"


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
    count = len(result.llm_messages or result.messages)
    for index in range(count):
        result.message_metadata[index] = {
            **result.message_metadata.get(index, {}),
            "plan_internal": True,
        }


def _user_message(content: str) -> LLMMessage:
    return LLMMessage(role="user", content=[TextBlock(content)] if content else [])


def _plan_request_attachment_blocks(ctx: NodeContext) -> list[TextBlock | ImageBlock]:
    plan = get_plan_state(ctx.state)
    request = str(plan.get("request") or "")
    for item in reversed(list(ctx.memory.items(kind=ItemKind.MESSAGE))):
        if item.metadata.get("node_id") != "plan_request" or item.metadata.get("run_id") != ctx.run_id:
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
    message_metadata: dict[int, dict[str, Any]],
    output_text: str,
    outcome: str,
) -> NodeResult:
    message = _user_message(content)
    if attachment_blocks:
        message = replace(message, content=[*message.content, *attachment_blocks])
    return NodeResult(
        llm_messages=[message],
        messages=[serialize_llm_message_to_openai_chat(message)],
        message_metadata=message_metadata,
        output_text=output_text,
        outcome=outcome,
    )


def _parse_plan_decision(text: str) -> dict[str, Any]:
    errors: list[str] = []
    for payload in _json_payload_candidates(text):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            errors.append(f"invalid JSON: {exc.msg}")
            continue
        try:
            return _coerce_plan_decision(data)
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        raise ValueError(errors[-1])
    raise ValueError("invalid JSON: empty planner output")


def _coerce_plan_decision(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("decision payload must be a JSON object")

    decision = str(data.get("decision") or "").strip().lower()
    if decision == "clarify":
        questions = _parse_clarification_questions(data.get("questions"))
        if not questions:
            raise ValueError("clarify decision requires at least one question")
        return {"decision": "clarify", "questions": questions[:3], "plan": ""}
    if decision == "draft":
        plan = str(data.get("plan") or "").strip()
        if not plan:
            raise ValueError("draft decision requires a non-empty plan")
        return {"decision": "draft", "questions": [], "plan": plan}
    raise ValueError("decision must be 'clarify' or 'draft'")


def _json_payload_candidates(text: str):
    stripped = text.strip()
    seen: set[str] = set()
    for payload in [*_fenced_json_blocks(stripped), *_json_object_candidates(stripped), stripped]:
        candidate = payload.strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            yield candidate


def _fenced_json_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        opener = lines[index].strip().lower()
        if opener not in {"```", "```json"}:
            index += 1
            continue
        start = index + 1
        index = start
        while index < len(lines):
            if lines[index].strip() == "```":
                blocks.append("\n".join(lines[start:index]))
                break
            index += 1
        index += 1
    return blocks


def _json_object_candidates(text: str) -> list[str]:
    candidates: list[str] = []
    start = text.find("{")
    while start >= 0:
        end = _json_object_end(text, start)
        if end is not None:
            candidates.append(text[start:end])
            start = text.find("{", end)
        else:
            start = text.find("{", start + 1)
    return candidates


def _json_object_end(text: str, start: int) -> int | None:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _parse_clarification_questions(value: Any) -> list[PlanClarificationQuestion]:
    if not isinstance(value, list):
        return []
    questions: list[PlanClarificationQuestion] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        if not question:
            continue
        question_id = str(item.get("id") or f"q{index}").strip() or f"q{index}"
        why = str(item.get("why") or "").strip()
        questions.append(PlanClarificationQuestion(id=question_id, question=question, why=why))
    return questions


def _plan_questions(plan: dict[str, Any]) -> list[PlanClarificationQuestion]:
    return _parse_clarification_questions(plan.get("clarification_questions"))


def _consume_decision_parse_retry(state: Any) -> bool:
    plan = get_plan_state(state)
    retries = int(plan.get("decision_parse_retries") or 0)
    if retries >= 1:
        plan["decision_parse_retries"] = 0
        return False
    plan["decision_parse_retries"] = retries + 1
    return True


def _reset_decision_parse_retry(state: Any) -> None:
    get_plan_state(state)["decision_parse_retries"] = 0
