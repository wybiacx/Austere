from __future__ import annotations

import json
from collections import deque
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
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
from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.history_store import HistoryItem, HistoryItemKind
from austere.core.llm.messages import ImageBlock, llm_message_text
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
        messages.append(
            SDKMessage(
                role=item.content.role,
                content=llm_message_text(item.content),
                id=item.metadata.step_id or item.id,
                attachments=tuple(refs),
                partial=item.metadata.partial or item.metadata.interrupted,
            )
        )
    return messages


def _tool_calls(steps: list[Step]) -> list[SDKToolCall]:
    observations: dict[str, deque[tuple[int, Step, ToolObservation]]] = {}
    for index, step, observation in _iter_observations(steps):
        observations.setdefault(observation.tool_call_id, deque()).append((index, step, observation))
    used: set[int] = set()
    calls = []
    for step in steps:
        for call in step.output.tool_calls:
            queue = observations.get(call.id)
            match = queue.popleft() if queue else None
            if match is not None:
                index, _, observation = match
                used.add(index)
                calls.append(_observed_call(observation, step.node_id))
            else:
                calls.append(
                    SDKToolCall(
                        id=call.id,
                        name=call.name,
                        arguments=_decode_arguments(call.arguments),
                        node_id=step.node_id,
                    )
                )
    for index, step, observation in _iter_observations(steps):
        if index not in used:
            calls.append(_observed_call(observation, step.node_id))
    return calls


def _observed_call(observation: ToolObservation, node_id: str) -> SDKToolCall:
    result = observation.result
    termination = result.termination
    effect = result.filesystem_effect
    return SDKToolCall(
        id=observation.tool_call_id,
        name=observation.tool_name,
        arguments=deepcopy(observation.arguments),
        status=result.status,
        result_text=result.text,
        error=result.error,
        node_id=node_id,
        invocation_id=observation.invocation_id,
        termination=SDKTermination(termination.kind.value, termination.reason, termination.canceled_by)
        if termination
        else None,
        filesystem_effect=SDKFilesystemEffect(effect.kind.value, effect.path, effect.reason) if effect else None,
    )


def _iter_observations(steps: list[Step]) -> Iterator[tuple[int, Step, ToolObservation]]:
    index = 0
    for step in steps:
        for observation in step.output.tool_observations:
            yield index, step, observation
            index += 1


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
