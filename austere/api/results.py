from __future__ import annotations

import json
from collections import deque
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from itertools import islice
from typing import Any

from austere.api.types import (
    FinishReason,
    HistorySnapshot,
    SDKArtifact,
    SDKError,
    SDKFilesystemEffect,
    SDKMessage,
    SDKTermination,
    SDKToolCall,
    SDKUsage,
    TurnResult,
    TurnStatus,
)
from austere.app.attachments import render_host_context
from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.history_store import HistoryItem, HistoryItemKind
from austere.core.llm.messages import ImageBlock, TextBlock, llm_message_text
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human, is_waiting_for_human
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step
from austere.core.tools.contracts.observation import ToolObservation


@dataclass(frozen=True)
class ResultCursor:
    step_index: int = 0
    history_index: int = 0
    artifacts: dict[str, Artifact] = field(default_factory=dict)

    @classmethod
    def capture(cls, run: Run) -> ResultCursor:
        return cls(len(run.state.steps), len(run.history), deepcopy({a.id: a for a in run.artifacts.list()}))


def result_from_run(
    run: Run,
    *,
    cursor: ResultCursor,
    turn_id: str = "",
    duration_ms: int = 0,
    can_resume: bool = False,
    status: TurnStatus | None = None,
    finish_reason: FinishReason | None = None,
    error: SDKError | None = None,
    returned_steers: tuple[str, ...] = (),
) -> TurnResult:
    steps = run.state.steps[cursor.step_index :]
    items = list(islice(run.history.items(), cursor.history_index, None))
    messages = _messages(run, items)
    answer = next(
        (
            llm_message_text(item.content)
            for item in reversed(items)
            if _visible_message(item)
            and item.content.role == "assistant"
            and not item.content.tool_calls
            and llm_message_text(item.content)
        ),
        "",
    )
    calls = _tool_calls(steps)
    derived_status, derived_reason = _outcome(run, steps, items, answer, calls)
    resolved_status, resolved_reason = status or derived_status, finish_reason or derived_reason
    if error is None and resolved_status == "error" and resolved_reason == "stream_interrupted":
        error = SDKError("stream_interrupted", _stream_interruption_reason(steps, items))
    return TurnResult(
        answer=answer,
        run_id=run.id,
        turn_id=turn_id,
        status=resolved_status,
        finish_reason=resolved_reason,
        messages=messages,
        tool_calls=calls,
        artifacts=[_artifact_to_sdk(a) for a in run.artifacts.list() if cursor.artifacts.get(a.id) != a],
        usage=_usage(steps),
        duration_ms=duration_ms,
        can_resume=can_resume,
        error=error,
        returned_steers=returned_steers,
    )


def _stream_interruption_reason(steps: list[Step], items: list[HistoryItem]) -> str:
    event = next(
        (
            event
            for step in reversed(steps)
            if step.node_id == "llm"
            for event in reversed(step.events)
            if event.kind == EventKind.LLM_STREAM_INTERRUPTED
        ),
        None,
    )
    if event is not None:
        reason = event.payload.get("reason")
        if isinstance(reason, str) and reason.strip():
            return reason
    for item in reversed(items):
        meta = item.metadata
        if (
            _visible_message(item)
            and meta.source == "provider_stream"
            and meta.interrupted
            and (event is None or meta.step_id == event.step_id)
            and isinstance(meta.reason, str)
            and meta.reason.strip()
        ):
            return meta.reason
    return "stream_interrupted"


def history_from_run(run: Run) -> HistorySnapshot:
    return HistorySnapshot(
        run_id=run.id,
        messages=_messages(run, list(run.history.items())),
        artifacts=[_artifact_to_sdk(a) for a in run.artifacts.list()],
        usage=_usage(run.state.steps),
    )


def _visible_message(item: HistoryItem) -> bool:
    metadata = item.metadata
    return (
        item.kind == HistoryItemKind.MESSAGE
        and item.content.role in {"user", "assistant"}
        and not (metadata.plan_internal or metadata.react_context or metadata.runtime_reminder or metadata.synthetic)
    )


def _messages(run: Run, items: list[HistoryItem]) -> list[SDKMessage]:
    messages = []
    for item in items:
        if not _visible_message(item):
            continue
        refs = []
        for block in item.content.content:
            if isinstance(block, ImageBlock) and block.artifact_id:
                ref = run.artifacts.ref(block.artifact_id)
                if ref is not None:
                    refs.append(_artifact_to_sdk(ref))
        message = item.content
        context = item.metadata.host_context
        if context:
            # The context block is the last text block equal to the rendering:
            # it follows the prompt, and the attachment summary never matches.
            # A prompt that happens to equal the rendering must survive.
            rendered = render_host_context(context)
            blocks = list(message.content)
            for index in range(len(blocks) - 1, -1, -1):
                block = blocks[index]
                if isinstance(block, TextBlock) and block.text == rendered:
                    del blocks[index]
                    break
            message = replace(message, content=blocks)
        messages.append(
            SDKMessage(
                role=item.content.role,
                content=llm_message_text(message),
                id=item.metadata.step_id or item.id,
                attachments=tuple(refs),
                partial=item.metadata.partial or item.metadata.interrupted,
                context=context,
            )
        )
    return messages


def _tool_calls(steps: list[Step]) -> list[SDKToolCall]:
    pending: dict[str, deque[int]] = {}
    calls: list[SDKToolCall] = []
    for step in steps:
        if step.output.tool_calls:
            # Call IDs can be reused by a later batch, but observations cannot.
            pending.clear()
        for call in step.output.tool_calls:
            pending.setdefault(call.id, deque()).append(len(calls))
            calls.append(SDKToolCall(id=call.id, name=call.name, arguments=_decode_arguments(call.arguments)))
        started_positions = {call_id: iter(tuple(positions)) for call_id, positions in pending.items()}
        for event in step.events:
            if event.kind == EventKind.TOOL_CALL_STARTED:
                call_id = str(event.payload.get("tool_call_id", ""))
                positions = started_positions.get(call_id)
                index = next(positions, None) if positions is not None else None
                if index is not None:
                    calls[index] = replace(calls[index], node_id=event.node_id)
                else:
                    # A resumed approval can fail before producing an observation;
                    # keep its start and let a later observation complete this slot.
                    pending.setdefault(call_id, deque()).append(len(calls))
                    calls.append(_tool_call_from_payload({**event.payload, "status": ""}, node_id=event.node_id))
        for observation in step.output.tool_observations:
            projected = _observed_call(observation, step.node_id)
            positions = pending.get(observation.tool_call_id)
            if positions:
                calls[positions.popleft()] = projected
            else:
                # A resumed turn may start with observations whose declarations
                # precede its cursor. Never give them to a future declaration.
                calls.append(projected)
    return calls


def _observed_call(observation: ToolObservation, node_id: str) -> SDKToolCall:
    result = observation.result
    return _tool_call_from_payload(
        {
            "tool_call_id": observation.tool_call_id,
            "name": observation.tool_name,
            "arguments": observation.arguments,
            "status": result.status,
            "text": result.text,
            "error": result.error,
            "invocation_id": observation.invocation_id,
            "termination": asdict(result.termination) if result.termination else None,
            "filesystem_effect": asdict(result.filesystem_effect) if result.filesystem_effect else None,
        },
        node_id=node_id,
    )


def _tool_call_from_payload(payload: dict[str, Any], *, node_id: str) -> SDKToolCall:
    termination = payload.get("termination")
    effect = payload.get("filesystem_effect")
    return SDKToolCall(
        id=str(payload.get("tool_call_id", "")),
        name=payload["name"],
        arguments=deepcopy(payload.get("arguments", {})),
        status=payload["status"],
        result_text=payload.get("text", ""),
        error=payload.get("error"),
        invocation_id=payload.get("invocation_id") or "",
        node_id=node_id,
        termination=SDKTermination(
            kind=str(termination["kind"]),
            reason=termination.get("reason", ""),
            canceled_by=termination.get("canceled_by", ""),
        )
        if termination
        else None,
        filesystem_effect=SDKFilesystemEffect(
            kind=str(effect["kind"]), path=effect.get("path", ""), reason=effect.get("reason", "")
        )
        if effect
        else None,
    )


def _decode_arguments(arguments: str) -> dict[str, Any]:
    try:
        decoded = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return {"_raw": arguments}
    return decoded if isinstance(decoded, dict) else {"value": decoded}


def _artifact_to_sdk(artifact: Artifact | ArtifactRef) -> SDKArtifact:
    ref = artifact.to_ref() if isinstance(artifact, Artifact) else artifact
    return SDKArtifact(
        id=ref.id,
        name=ref.name,
        kind=ref.kind,
        mime_type=ref.mime_type,
        uri=ref.uri,
        metadata=deepcopy({k: v for k, v in ref.metadata.items() if k in {"source", "size_bytes", "local_path"}}),
    )


def _usage(steps: list[Step]) -> SDKUsage:
    return SDKUsage(
        **{name: sum(getattr(step.usage, name) for step in steps) for name in SDKUsage.__dataclass_fields__}
    )


def _outcome(
    run: Run,
    steps: list[Step],
    items: list[HistoryItem],
    answer: str,
    calls: list[SDKToolCall],
) -> tuple[TurnStatus, FinishReason]:
    if any(step.output.error for step in steps):
        return "error", "execution_error"
    if any(e.kind == EventKind.LLM_STREAM_INTERRUPTED for s in steps for e in s.events):
        return "error", "stream_interrupted"
    if any(item.metadata.interrupted and item.metadata.canceled_by == "user" for item in items):
        return "stopped", "user_stop"
    if any(step.output.outcome == "approval_canceled" for step in steps):
        return "stopped", "approval_canceled"
    if is_awaiting_human(run.state) and answer:
        return "completed", "final_answer"
    if any(c.termination and c.termination.kind == "user_question_unanswered" for c in calls):
        return "stopped", "question_unanswered"
    if run.state.done and any(c.status == "denied" for c in calls):
        return "stopped", "approval_denied"
    if run.state.done:
        return "completed", "final_answer" if answer else "graph_completed"
    return "paused", "awaiting_input" if is_waiting_for_human(run.state) else "paused"
