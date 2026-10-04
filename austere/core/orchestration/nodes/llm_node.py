from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from typing import Any

from austere.core.context.history_metadata import HistoryMetadata
from austere.core.llm import ModelRouter
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.errors import LLMStreamInterrupted
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    ReasoningContent,
    TextBlock,
    llm_message_text,
    tool_call_wire_arguments,
)
from austere.core.llm.retry import generate_stream_with_retries
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import (
    InterruptMessage,
    InterruptReason,
    InterruptStateKey,
)
from austere.core.runtime.step import Usage
from austere.core.tools.contracts.call import ToolCall


class LLMNode:
    def __init__(
        self,
        id: str,
        model_router: ModelRouter,
        *,
        purpose: str = "react",
        outcome_extractor: Callable[[str], str] | None = None,
        retry_delays: Sequence[float] | None = None,
    ):
        self.id = id
        self.model_router = model_router
        self.purpose = purpose
        self.outcome_extractor = outcome_extractor
        self.retry_delays = retry_delays

    async def run(self, ctx: NodeContext) -> NodeResult:
        content = ""
        reasoning = ""
        reasoning_metadata: dict[str, Any] = {}
        reasoning_details: list[dict[str, Any]] | None = None
        tool_calls: dict[int, dict[str, str]] = {}
        usage: dict[str, Any] | None = None
        final_message: LLMMessage | None = None
        tools = ctx.window.llm_tools

        try:
            # Acquire before resolution: materialization degrades tool images
            # against the CURRENT model's capabilities (cross-config resume
            # onto a non-vision model must not fail every request). Inside the
            # try — a user stop during acquire rides the same cancel handling
            # as one during streaming.
            llm = await self.model_router.acquire(self.id, self.purpose)
            llm_messages = resolve_artifact_images_for_llm(
                ctx.window.llm_messages,
                ctx.artifacts,
                capabilities=getattr(llm, "capabilities", None),
            )
            async for chunk in generate_stream_with_retries(
                lambda: llm.generate_stream(llm_messages, tools or None),
                on_retry=lambda payload: ctx.emit(EventKind.LLM_RETRYING, payload),
                delays=self.retry_delays,
            ):
                if chunk.delta_type == "text":
                    content += chunk.text
                    ctx.emit(EventKind.TEXT_DELTA, {"text": chunk.text})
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
                    final_message = chunk.message or final_message
                    if not reasoning_metadata and chunk.reasoning_metadata:
                        reasoning_metadata = dict(chunk.reasoning_metadata)
                elif chunk.delta_type == "retry_reset":
                    # The retry layer discarded this attempt mid-stream and
                    # re-requests from scratch: drop every accumulator so the
                    # restarted stream lands clean instead of concatenating.
                    content = ""
                    reasoning = ""
                    reasoning_metadata = {}
                    reasoning_details = None
                    tool_calls = {}
                    usage = None
                    final_message = None
        except asyncio.CancelledError:
            if ctx.state.data.get(InterruptStateKey.USER_STOP_REQUESTED.value):
                reason = str(
                    ctx.state.data.get(InterruptStateKey.CANCEL_REASON.value) or InterruptReason.USER_STOP.value
                )
                message = _interrupted_message(content, reasoning, reasoning_metadata, reasoning_details)
                return NodeResult(
                    llm_messages=[message],
                    message_metadata={
                        0: _interrupted_metadata(content, reason).merge(
                            HistoryMetadata(model_source=ctx.window.model_source)
                        )
                    },
                    usage=Usage.from_dict(usage or {}),
                    output_text=content,
                    reasoning=reasoning,
                    reasoning_details=reasoning_details,
                    stop=True,
                )
            raise
        except LLMStreamInterrupted as exc:
            reason = str(exc) or InterruptReason.STREAM_INTERRUPTED.value
            payload = _stream_interrupted_event_payload(content, reason)
            if exc.request_rejection is not None:
                payload["request_rejection"] = exc.request_rejection.to_dict()
            ctx.emit(EventKind.LLM_STREAM_INTERRUPTED, payload)
            message = _stream_interrupted_message(content, reasoning, reasoning_metadata, reasoning_details)
            return NodeResult(
                llm_messages=[message],
                message_metadata={
                    0: _stream_interrupted_metadata(content, reason).merge(
                        HistoryMetadata(model_source=ctx.window.model_source)
                    )
                },
                usage=Usage.from_dict(usage or {}),
                output_text=content,
                reasoning=reasoning,
                reasoning_details=reasoning_details,
                stop=True,
            )

        if final_message is not None:
            message = final_message
            pending_tool_calls = _pending_tool_calls_from_message(message)
        else:
            pending_tool_calls, llm_tool_calls = _tool_calls_from_stream_deltas(tool_calls)
            message = _assistant_message(
                content=content,
                reasoning=reasoning,
                reasoning_metadata=reasoning_metadata,
                reasoning_details=reasoning_details,
                tool_calls=llm_tool_calls,
            )
        output_text = _output_text_from_message(message, content)
        if not pending_tool_calls:
            if output_text:
                ctx.emit(EventKind.CONTENT, {"text": output_text})

        outcome = self.outcome_extractor(output_text) if self.outcome_extractor else ""

        return NodeResult(
            llm_messages=[message] if _is_legal_llm_message(message) else [],
            message_metadata={0: HistoryMetadata(model_source=ctx.window.model_source)}
            if ctx.window.model_source
            else {},
            usage=Usage.from_dict(usage or {}),
            output_text=output_text,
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


def _interrupted_metadata(content: str, reason: str) -> HistoryMetadata:
    return HistoryMetadata(interrupted=True, partial=bool(content), reason=reason, canceled_by="user")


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


def _stream_interrupted_metadata(content: str, reason: str) -> HistoryMetadata:
    return HistoryMetadata(interrupted=True, partial=bool(content), reason=reason, source="provider_stream")


def _stream_interrupted_event_payload(content: str, reason: str) -> dict[str, Any]:
    return {
        "partial": bool(content),
        "reason": reason,
        "message": InterruptMessage.STREAM_INTERRUPTED.value,
    }


def _assistant_message(
    *,
    content: str,
    reasoning: str,
    reasoning_metadata: dict[str, Any],
    reasoning_details: list[dict[str, Any]] | None,
    tool_calls: list[LLMToolCall] | None = None,
) -> LLMMessage:
    reasoning_content = None
    if reasoning or reasoning_details:
        reasoning_content = ReasoningContent(
            text=reasoning,
            details=reasoning_details,
            metadata=dict(reasoning_metadata),
        )
    return LLMMessage(
        role="assistant",
        content=[TextBlock(content)] if content else [],
        reasoning=reasoning_content,
        tool_calls=tool_calls or [],
    )


def _tool_calls_from_stream_deltas(
    tool_calls: dict[int, dict[str, str]],
) -> tuple[list[ToolCall], list[LLMToolCall]]:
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
        llm_tool_calls.append(LLMToolCall(id=tc["id"], name=tc["name"], arguments=args, wire_arguments=tc["arguments"]))
    return pending_tool_calls, llm_tool_calls


def _pending_tool_calls_from_message(
    message: LLMMessage,
) -> list[ToolCall]:
    pending_tool_calls: list[ToolCall] = []
    for call in message.tool_calls:
        if not call.id:
            continue
        pending_tool_calls.append(
            ToolCall(
                id=call.id,
                name=call.name,
                arguments=tool_call_wire_arguments(call),
            )
        )
    return pending_tool_calls


def _output_text_from_message(message: LLMMessage, stream_text: str) -> str:
    return llm_message_text(message, include_non_text_refs=True) or stream_text


def _is_legal_llm_message(message: LLMMessage) -> bool:
    if message.role != "assistant":
        return True
    return bool(message.content) or bool(message.tool_calls)


def _reasoning_delta_payload(text: str) -> dict[str, Any]:
    return {"text": text}
