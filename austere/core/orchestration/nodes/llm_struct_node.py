from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from austere.core.llm import ModelRouter
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.errors import LLMStreamInterrupted
from austere.core.llm.messages import LLMMessage, LLMToolCall
from austere.core.llm.retry import generate_stream_with_retries
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.llm_node import (
    _assistant_message,
    _is_legal_llm_message,
    _reasoning_delta_payload,
    _stream_interrupted_event_payload,
)
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import InterruptMessage, InterruptReason, InterruptStateKey
from austere.core.runtime.step import Usage
from austere.core.tools.contracts.call import ToolCall


class LLMStructNode:
    """Plan-mode LLM node that buffers assistant text until the node completes."""

    def __init__(
        self,
        id: str,
        model_router: ModelRouter,
        *,
        purpose: str = "plan_draft",
        outcome_extractor: Callable[[str], str] | None = None,
    ):
        self.id = id
        self.model_router = model_router
        self.purpose = purpose
        self.outcome_extractor = outcome_extractor

    async def run(self, ctx: NodeContext) -> NodeResult:
        content = ""
        reasoning = ""
        reasoning_metadata: dict[str, Any] = {}
        reasoning_details: list[dict[str, Any]] | None = None
        tool_calls: dict[int, dict[str, str]] = {}
        usage: dict[str, Any] | None = None
        tools = ctx.window.llm_tools
        llm_messages = resolve_artifact_images_for_llm(ctx.window.llm_messages, ctx.artifacts)

        try:
            llm = await self.model_router.acquire(self.id, self.purpose)
            async for chunk in generate_stream_with_retries(
                lambda: llm.generate_stream(llm_messages, tools or None),
                on_retry=lambda payload: ctx.emit(EventKind.LLM_RETRYING, payload),
            ):
                if chunk.delta_type == "text":
                    content += chunk.text
                elif chunk.delta_type == "reasoning":
                    reasoning += chunk.text
                    if not reasoning_metadata and chunk.reasoning_metadata:
                        reasoning_metadata = dict(chunk.reasoning_metadata)
                    ctx.emit(EventKind.THINKING_DELTA, _reasoning_delta_payload(chunk.text))
                elif chunk.delta_type == "tool_call":
                    tc = tool_calls.setdefault(
                        chunk.tool_index,
                        {"id": "", "name": "", "arguments": ""},
                    )
                    tc["id"] += chunk.tool_id
                    tc["name"] += chunk.tool_name
                    tc["arguments"] += chunk.tool_args
                elif chunk.delta_type == "done":
                    usage = chunk.usage
                    reasoning_details = chunk.reasoning_details
                    if not reasoning_metadata and chunk.reasoning_metadata:
                        reasoning_metadata = dict(chunk.reasoning_metadata)
        except asyncio.CancelledError:
            if ctx.state.data.get(InterruptStateKey.USER_STOP_REQUESTED.value):
                reason = str(
                    ctx.state.data.get(InterruptStateKey.CANCEL_REASON.value) or InterruptReason.USER_STOP.value
                )
                message = _interrupted_message(content, reasoning, reasoning_metadata, reasoning_details)
                return NodeResult(
                    llm_messages=[message],
                    message_metadata={0: _interrupted_metadata(content, reason)},
                    usage=Usage.from_dict(usage or {}),
                    output_text=content,
                    reasoning=reasoning,
                    reasoning_details=reasoning_details,
                    stop=True,
                )
            raise
        except LLMStreamInterrupted as exc:
            reason = str(exc) or InterruptReason.STREAM_INTERRUPTED.value
            ctx.emit(EventKind.LLM_STREAM_INTERRUPTED, _stream_interrupted_event_payload(content, reason))
            message = _stream_interrupted_message(content, reasoning, reasoning_metadata, reasoning_details)
            return NodeResult(
                llm_messages=[message],
                message_metadata={0: _stream_interrupted_metadata(content, reason)},
                usage=Usage.from_dict(usage or {}),
                output_text=content,
                reasoning=reasoning,
                reasoning_details=reasoning_details,
                stop=True,
            )

        pending_tool_calls: list[ToolCall] = []
        llm_tool_calls: list[LLMToolCall] = []
        for tc in tool_calls.values():
            try:
                args = json.loads(tc["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {"_raw": tc["arguments"] or ""}
            if not isinstance(args, dict):
                args = {"value": args}
            pending_tool_calls.append(ToolCall(id=tc["id"], name=tc["name"], arguments=tc["arguments"]))
            llm_tool_calls.append(LLMToolCall(id=tc["id"], name=tc["name"], arguments=args))
        message = _assistant_message(
            content=content,
            reasoning=reasoning,
            reasoning_metadata=reasoning_metadata,
            reasoning_details=reasoning_details,
            tool_calls=llm_tool_calls,
        )

        outcome = self.outcome_extractor(content) if self.outcome_extractor else ""
        return NodeResult(
            llm_messages=[message] if _is_legal_llm_message(message) else [],
            usage=Usage.from_dict(usage or {}),
            output_text=content,
            reasoning=reasoning,
            reasoning_details=reasoning_details,
            tool_calls=pending_tool_calls,
            outcome=outcome,
        )


def _interrupted_message(
    content: str,
    reasoning: str,
    reasoning_metadata: dict[str, Any],
    reasoning_details: list[dict[str, Any]] | None,
) -> LLMMessage:
    stopped_content = _append_stop_marker(content)
    return _assistant_message(
        content=stopped_content,
        reasoning=reasoning,
        reasoning_metadata=reasoning_metadata,
        reasoning_details=reasoning_details,
    )


def _append_stop_marker(content: str) -> str:
    stripped = content.rstrip()
    if not stripped:
        return InterruptMessage.USER_STOP.value
    return f"{stripped}\n\n{InterruptMessage.USER_STOP.value}"


def _interrupted_metadata(content: str, reason: str) -> dict[str, Any]:
    return {
        "interrupted": True,
        "partial": bool(content),
        "reason": reason,
        "canceled_by": "user",
    }


def _stream_interrupted_message(
    content: str,
    reasoning: str,
    reasoning_metadata: dict[str, Any],
    reasoning_details: list[dict[str, Any]] | None,
) -> LLMMessage:
    return _assistant_message(
        content=_append_stream_interrupted_marker(content),
        reasoning=reasoning,
        reasoning_metadata=reasoning_metadata,
        reasoning_details=reasoning_details,
    )


def _append_stream_interrupted_marker(content: str) -> str:
    stripped = content.rstrip()
    if not stripped:
        return InterruptMessage.STREAM_INTERRUPTED.value
    return f"{stripped}\n\n{InterruptMessage.STREAM_INTERRUPTED.value}"


def _stream_interrupted_metadata(content: str, reason: str) -> dict[str, Any]:
    return {
        "interrupted": True,
        "partial": bool(content),
        "reason": reason,
        "source": "provider_stream",
    }
