from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from austere.core.llm import ModelRouter
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.errors import LLMStreamInterrupted
from austere.core.llm.messages import LLMMessage, serialize_llm_message_to_openai_chat
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.llm_node import (
    _assistant_message,
    _is_legal_llm_message,
    _llm_tool_call_from_runtime,
    _reasoning_delta_payload,
)
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import InterruptMessage, InterruptReason, InterruptStateKey
from austere.core.runtime.step import Usage
from austere.core.tools.call import ToolCall

JSON_OBJECT_RESPONSE_FORMAT = {"type": "json_object"}


class LLMStructNode:
    """LLM node for machine-readable JSON-object assistant output."""

    def __init__(
        self,
        id: str,
        model_router: ModelRouter,
        *,
        purpose: str = "structured_json",
        outcome_extractor: Callable[[str], str] | None = None,
    ):
        self.id = id
        self.model_router = model_router
        self.purpose = purpose
        self.outcome_extractor = outcome_extractor

    async def run(self, ctx: NodeContext) -> NodeResult:
        content = ""
        reasoning = ""
        reasoning_field = ""
        reasoning_details: list[dict[str, Any]] | None = None
        tool_calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] | None = None
        tools = ctx.window.llm_tools
        llm_messages = resolve_artifact_images_for_llm(ctx.window.llm_messages, ctx.artifacts)
        structured_metadata: dict[str, Any] = {}

        try:
            llm = await self.model_router.acquire(self.id, self.purpose)
            stream_kwargs, structured_metadata = _structured_output_kwargs(llm)
            async for chunk in llm.generate_stream(
                llm_messages,
                tools or None,
                **stream_kwargs,
            ):
                if chunk.delta_type == "text":
                    content += chunk.text
                elif chunk.delta_type == "reasoning":
                    reasoning += chunk.text
                    reasoning_field = reasoning_field or chunk.reasoning_field or "reasoning"
                    ctx.emit(EventKind.THINKING_DELTA, _reasoning_delta_payload(chunk.text, chunk.reasoning_field))
                elif chunk.delta_type == "tool_call":
                    tc = tool_calls.setdefault(
                        chunk.tool_index,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    tc["id"] += chunk.tool_id
                    tc["function"]["name"] += chunk.tool_name
                    tc["function"]["arguments"] += chunk.tool_args
                elif chunk.delta_type == "done":
                    usage = chunk.usage
                    reasoning_details = chunk.reasoning_details
        except asyncio.CancelledError:
            if ctx.state.data.get(InterruptStateKey.USER_STOP_REQUESTED.value):
                reason = str(
                    ctx.state.data.get(InterruptStateKey.CANCEL_REASON.value) or InterruptReason.USER_STOP.value
                )
                message = _interrupted_message(content, reasoning, reasoning_field, reasoning_details)
                return NodeResult(
                    llm_messages=[message],
                    messages=[serialize_llm_message_to_openai_chat(message)],
                    message_metadata={0: {**structured_metadata, **_interrupted_metadata(content, reason)}},
                    usage=Usage.from_dict(usage or {}),
                    output_text=content,
                    reasoning=reasoning,
                    reasoning_details=reasoning_details,
                    stop=True,
                )
            raise
        except LLMStreamInterrupted as exc:
            reason = str(exc) or InterruptReason.STREAM_INTERRUPTED.value
            message = _stream_interrupted_message(content, reasoning, reasoning_field, reasoning_details)
            return NodeResult(
                llm_messages=[message],
                messages=[serialize_llm_message_to_openai_chat(message)],
                message_metadata={0: {**structured_metadata, **_stream_interrupted_metadata(content, reason)}},
                usage=Usage.from_dict(usage or {}),
                output_text=content,
                reasoning=reasoning,
                reasoning_details=reasoning_details,
                stop=True,
            )

        raw_tool_calls = list(tool_calls.values())
        pending_tool_calls = [
            ToolCall(
                id=tc["id"],
                name=tc["function"]["name"],
                arguments=tc["function"]["arguments"],
                raw=tc,
            )
            for tc in raw_tool_calls
        ]
        llm_tool_calls = [_llm_tool_call_from_runtime(call) for call in pending_tool_calls]
        message = _assistant_message(
            content=content,
            reasoning=reasoning,
            reasoning_field=reasoning_field,
            reasoning_details=reasoning_details,
            tool_calls=llm_tool_calls,
        )

        outcome = self.outcome_extractor(content) if self.outcome_extractor else ""
        return NodeResult(
            llm_messages=[message] if _is_legal_llm_message(message) else [],
            messages=[serialize_llm_message_to_openai_chat(message)] if _is_legal_llm_message(message) else [],
            message_metadata={0: structured_metadata} if structured_metadata and _is_legal_llm_message(message) else {},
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
    reasoning_field: str,
    reasoning_details: list[dict[str, Any]] | None,
) -> LLMMessage:
    stopped_content = _append_stop_marker(content)
    return _assistant_message(
        content=stopped_content,
        reasoning=reasoning,
        reasoning_field=reasoning_field,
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
    reasoning_field: str,
    reasoning_details: list[dict[str, Any]] | None,
) -> LLMMessage:
    return _assistant_message(
        content=_append_stream_interrupted_marker(content),
        reasoning=reasoning,
        reasoning_field=reasoning_field,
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


def _structured_output_kwargs(llm) -> tuple[dict[str, Any], dict[str, Any]]:
    json_mode = getattr(getattr(llm, "capabilities", None), "json_mode", None)
    if json_mode is False:
        return {}, {
            "structured_output": {
                "mode": "prompt_only",
                "reason": "provider_json_mode_unsupported",
            }
        }
    return {"response_format": JSON_OBJECT_RESPONSE_FORMAT}, {}
