"""SDK-neutral summary of what a turn produced: final answer, tool calls, outcome.

The public SDK (``austere.api.results``) maps these values onto its own types;
app callers such as the subagent executor use them directly, so the app layer
never depends on the SDK.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from itertools import islice
from typing import Any, Literal

from austere.core.context import HistoryItem, HistoryItemKind
from austere.core.llm import llm_message_text
from austere.core.runtime import EventKind, Run, Step, is_awaiting_human, is_waiting_for_human
from austere.core.tools.contracts import ToolObservation
from austere.core.tools.implementations.user_question import planned_tool_arguments

TurnOutcomeStatus = Literal["completed", "paused", "stopped", "error"]


@dataclass(frozen=True)
class ToolCallTermination:
    kind: str
    reason: str = ""
    canceled_by: str = ""


@dataclass(frozen=True)
class ToolCallFilesystemEffect:
    kind: str
    path: str = ""
    reason: str = ""


@dataclass(frozen=True)
class TurnToolCall:
    """A call's node_id identifies its processing node, or is empty before processing."""

    id: str
    name: str
    arguments: dict[str, Any]
    status: str = ""
    result_text: str = ""
    error: str | None = None
    node_id: str = ""
    invocation_id: str = ""
    termination: ToolCallTermination | None = None
    filesystem_effect: ToolCallFilesystemEffect | None = None
    step_id: str = ""
    result_truncated: bool = False
    result_omitted_chars: int = 0


@dataclass(frozen=True)
class TurnSummary:
    answer: str
    tool_calls: list[TurnToolCall]
    status: TurnOutcomeStatus
    finish_reason: str


def summarize_turn(run: Run, *, step_index: int = 0, history_index: int = 0) -> TurnSummary:
    """Summarize the steps and history items appended since the given indices."""
    steps = run.state.steps[step_index:]
    items = list(islice(run.history.items(), history_index, None))
    answer = final_answer(items)
    calls = turn_tool_calls(steps)
    status, reason = turn_outcome(run, steps, items, answer, calls)
    return TurnSummary(answer=answer, tool_calls=calls, status=status, finish_reason=reason)


def visible_message(item: HistoryItem) -> bool:
    metadata = item.metadata
    return (
        item.kind == HistoryItemKind.MESSAGE
        and item.content.role in {"user", "assistant"}
        and not (metadata.plan_internal or metadata.react_context or metadata.runtime_reminder or metadata.synthetic)
    )


def final_answer(items: list[HistoryItem]) -> str:
    return next(
        (
            llm_message_text(item.content)
            for item in reversed(items)
            if visible_message(item)
            and item.content.role == "assistant"
            and not item.content.tool_calls
            and llm_message_text(item.content)
        ),
        "",
    )


def turn_tool_calls(steps: list[Step]) -> list[TurnToolCall]:
    pending: dict[str, deque[int]] = {}
    calls: list[TurnToolCall] = []
    for step in steps:
        if step.output.tool_calls:
            # Call IDs can be reused by a later batch, but observations cannot.
            pending.clear()
        for call in step.output.tool_calls:
            pending.setdefault(call.id, deque()).append(len(calls))
            calls.append(TurnToolCall(id=call.id, name=call.name, arguments=_decode_arguments(call.arguments)))
        started_positions = {call_id: iter(tuple(positions)) for call_id, positions in pending.items()}
        for event in step.events:
            if event.kind == EventKind.TOOL_CALL_STARTED:
                call_id = str(event.payload.get("tool_call_id", ""))
                positions = started_positions.get(call_id)
                index = next(positions, None) if positions is not None else None
                if index is not None:
                    calls[index] = replace(calls[index], node_id=event.node_id, step_id=event.step_id)
                else:
                    # A resumed approval can fail before producing an observation;
                    # keep its start and let a later observation complete this slot.
                    pending.setdefault(call_id, deque()).append(len(calls))
                    calls.append(
                        tool_call_from_payload(
                            {**event.payload, "status": ""}, node_id=event.node_id, step_id=event.step_id
                        )
                    )
        for observation in step.output.tool_observations:
            projected = observed_tool_call(observation, node_id=step.node_id, step_id=step.id)
            positions = pending.get(observation.tool_call_id)
            if positions:
                calls[positions.popleft()] = projected
            else:
                # A resumed turn may start with observations whose declarations
                # precede its cursor. Never give them to a future declaration.
                calls.append(projected)
    return calls


@dataclass
class _Batch:
    step_id: str
    calls: list[TurnToolCall]
    pending: dict[str, deque[int]]


def history_tool_calls(items: list[HistoryItem], steps: Sequence[Step] = ()) -> dict[str, list[TurnToolCall]]:
    """Tool calls declared by each visible assistant message, keyed by history item id.

    History records a batch as an assistant message declaring the calls,
    followed by their observations before the next model message, so an
    observation belongs to the latest declaring message. Journal recovery is
    the exception: it appends results of any earlier batch at load time, so a
    recovered result is placed by its tool step instead (see ``_owner``).
    Calls declared by a hidden message stay hidden together with their observations.
    """
    owners = _batch_owners(steps)
    calls: dict[str, list[TurnToolCall]] = {}
    batches: dict[str, _Batch] = {}
    current: _Batch | None = None
    for item in items:
        if item.kind == HistoryItemKind.MESSAGE and item.content.role == "assistant":
            # Any model message closes the previous batch.
            declared = [
                TurnToolCall(id=call.id, name=call.name, arguments=deepcopy(call.arguments))
                for call in item.content.tool_calls
            ]
            current = _Batch(item.metadata.step_id, declared, {})
            for index, call in enumerate(declared):
                current.pending.setdefault(call.id, deque()).append(index)
            if current.step_id:
                batches[current.step_id] = current
            if declared and visible_message(item):
                calls[item.id] = declared
        elif item.kind == HistoryItemKind.TOOL_RESULT and not item.metadata.plan_internal:
            observation = item.content
            batch = _owner(item, current, batches, owners)
            positions = batch.pending.get(observation.tool_call_id) if batch is not None else None
            if batch is not None and positions:
                batch.calls[positions.popleft()] = observed_tool_call(
                    observation, node_id=item.metadata.node_id, step_id=item.metadata.step_id
                )
    return calls


def _batch_owners(steps: Sequence[Step]) -> dict[str, str]:
    """Map each step to the model step that declared its batch."""
    owners: dict[str, str] = {}
    declaring = ""
    for step in steps:
        if step.output.tool_calls:
            declaring = step.id
        elif declaring:
            owners[step.id] = declaring
    return owners


def _owner(
    item: HistoryItem,
    current: _Batch | None,
    batches: dict[str, _Batch],
    owners: dict[str, str],
) -> _Batch | None:
    metadata = item.metadata
    if not (metadata.recovered_from_journal and metadata.step_id):
        return current
    # Same rule as JournalRecovery: a persisted tool step belongs to the batch
    # declared before it. An unpersisted one belongs to the batch that was the
    # run's trailing batch when recovery appended it, which is the batch
    # preceding it in history, and only for the call it was planned for.
    if metadata.step_id in owners:
        return batches.get(owners[metadata.step_id])
    if current is None:
        return None
    observation = item.content
    positions = current.pending.get(observation.tool_call_id)
    if not positions:
        return None
    call = current.calls[positions[0]]
    planned = planned_tool_arguments(call.name, call.arguments)
    return current if (call.name, planned) == (observation.tool_name, observation.arguments) else None


def observed_tool_call(observation: ToolObservation, *, node_id: str, step_id: str) -> TurnToolCall:
    result = observation.result
    output = result.output
    persisted = output.persisted
    return tool_call_from_payload(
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
            # Same shape as the completed event's output payload.
            "output": {
                "context_truncated": output.context_truncated,
                "visible_output_chars": output.visible_output_chars,
                "persisted": {"chars": persisted.chars} if persisted is not None else None,
            },
        },
        node_id=node_id,
        step_id=step_id,
    )


def _result_truncation(output: Any) -> tuple[bool, int]:
    """Whether result text was cut for context, and how many characters it dropped (0 when unknown)."""
    if not isinstance(output, dict) or not output.get("context_truncated"):
        return False, 0
    persisted = output.get("persisted")
    total = persisted.get("chars") if isinstance(persisted, dict) else None
    visible = output.get("visible_output_chars")
    if isinstance(total, int) and isinstance(visible, int):
        return True, max(total - visible, 0)
    return True, 0


def tool_call_from_payload(payload: dict[str, Any], *, node_id: str, step_id: str = "") -> TurnToolCall:
    termination = payload.get("termination")
    effect = payload.get("filesystem_effect")
    truncated, omitted = _result_truncation(payload.get("output"))
    return TurnToolCall(
        id=str(payload.get("tool_call_id", "")),
        name=payload["name"],
        arguments=deepcopy(payload.get("arguments", {})),
        status=payload["status"],
        result_text=payload.get("text", ""),
        error=payload.get("error"),
        invocation_id=payload.get("invocation_id") or "",
        node_id=node_id,
        termination=ToolCallTermination(
            kind=str(termination["kind"]),
            reason=termination.get("reason", ""),
            canceled_by=termination.get("canceled_by", ""),
        )
        if termination
        else None,
        filesystem_effect=ToolCallFilesystemEffect(
            kind=str(effect["kind"]), path=effect.get("path", ""), reason=effect.get("reason", "")
        )
        if effect
        else None,
        step_id=step_id,
        result_truncated=truncated,
        result_omitted_chars=omitted,
    )


def _decode_arguments(arguments: str) -> dict[str, Any]:
    try:
        decoded = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return {"_raw": arguments}
    return decoded if isinstance(decoded, dict) else {"value": decoded}


def turn_outcome(
    run: Run,
    steps: list[Step],
    items: list[HistoryItem],
    answer: str,
    calls: list[TurnToolCall],
) -> tuple[TurnOutcomeStatus, str]:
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
