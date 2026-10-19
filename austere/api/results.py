from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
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
from austere.app.turn_outcome import (
    TurnToolCall,
    final_answer,
    history_tool_calls,
    tool_call_from_payload,
    turn_outcome,
    turn_tool_calls,
    visible_message,
)
from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.history_store import HistoryItem
from austere.core.llm.messages import ImageBlock, TextBlock, llm_message_text
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step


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
    answer = final_answer(items)
    calls = turn_tool_calls(steps)
    derived_status, derived_reason = turn_outcome(run, steps, items, answer, calls)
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
        tool_calls=[_sdk_tool_call(call) for call in calls],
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
            visible_message(item)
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


def _messages(run: Run, items: list[HistoryItem]) -> list[SDKMessage]:
    messages = []
    tool_calls = history_tool_calls(items, run.state.steps)
    for item in items:
        if not visible_message(item):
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
                tool_calls=tuple(_sdk_tool_call(call) for call in tool_calls.get(item.id, ())),
            )
        )
    return messages


def _tool_call_from_payload(payload: dict[str, Any], *, node_id: str, step_id: str) -> SDKToolCall:
    return _sdk_tool_call(tool_call_from_payload(payload, node_id=node_id, step_id=step_id))


def _sdk_tool_call(call: TurnToolCall) -> SDKToolCall:
    termination = call.termination
    effect = call.filesystem_effect
    return SDKToolCall(
        id=call.id,
        name=call.name,
        arguments=call.arguments,
        status=call.status,
        result_text=call.result_text,
        error=call.error,
        node_id=call.node_id,
        invocation_id=call.invocation_id,
        termination=SDKTermination(
            kind=termination.kind, reason=termination.reason, canceled_by=termination.canceled_by
        )
        if termination
        else None,
        filesystem_effect=SDKFilesystemEffect(kind=effect.kind, path=effect.path, reason=effect.reason)
        if effect
        else None,
        step_id=call.step_id,
        result_truncated=call.result_truncated,
        result_omitted_chars=call.result_omitted_chars,
    )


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
