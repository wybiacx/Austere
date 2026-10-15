"""Replay view models: the semantic transcript of a run, rebuilt from events,
tool records and history for frontends that redraw a conversation.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from austere.core.context import HistoryItemKind, HistoryMetadata, HistoryStore
from austere.core.llm import LLMMessage, llm_message_text
from austere.core.runtime import Event, EventKind, Run
from austere.core.tools.contracts import ToolObservation
from austere.core.tools.flow import ToolInvocationRecord, ToolInvocationStatus

if TYPE_CHECKING:
    pass

_REPLAY_EVENT_KINDS = {
    EventKind.THINKING_DELTA,
    EventKind.TEXT_DELTA,
    EventKind.TOOL_CALL_STARTED,
    EventKind.TOOL_CALL_COMPLETED,
    EventKind.TOOL_DENIED,
    EventKind.APPROVAL_REQUIRED,
    EventKind.TOOL_INVOCATION_STARTED,
    EventKind.TOOL_INVOCATION_COMPLETED,
    EventKind.TOOL_INVOCATION_FAILED,
    EventKind.TOOL_INVOCATION_UNKNOWN,
    EventKind.NODE_FAILED,
}


@dataclass(frozen=True)
class ReplayUserPrompt:
    text: str
    # Added to a running turn via /steer (rendered with a steer label).
    steer: bool = False


@dataclass(frozen=True)
class ReplayApprovedPlan:
    text: str


@dataclass(frozen=True)
class ReplayEvent:
    event: Event


@dataclass(frozen=True)
class ReplaySummary:
    text: str


ReplayEntry = ReplayUserPrompt | ReplayApprovedPlan | ReplayEvent | ReplaySummary


@dataclass(frozen=True)
class ReplayView:
    entries: tuple[ReplayEntry, ...]
    # Every view is event-backed since D51 (one rendering path, the live one);
    # the flag stays for callers that still check it.
    event_backed: bool = True


def build_replay_view(
    run_or_history: Run | HistoryStore,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    """The run as the live event stream would draw it.

    Recorded display events when the run still has them; otherwise events
    synthesized from history, tool records and the durable markers — never a
    separate projection with a look of its own (D51). A bare history has no
    run around it and is synthesized the same way.
    """
    if isinstance(run_or_history, Run):
        return _build_run_replay_view(run_or_history, tool_records=tool_records)
    return _build_semantic_event_replay_view(Run(id="", history=run_or_history), tool_records=tool_records)


def _drop_discarded_stream_deltas(events: list[Event]) -> list[Event]:
    """Drop stream deltas that a mid-stream retry discarded.

    The retry layer restarts the request from scratch after deltas were
    yielded; history keeps only the surviving attempt, but in-memory
    ``run.events`` still holds every attempt's deltas. Without this filter the
    live-process replay would concatenate discarded and final attempts, while
    a persisted-and-restored run (whose live-only deltas were stripped) shows
    only the final text. The mid-stream LLM_RETRYING event is the durable
    discard boundary (it survives persistence, unlike the deltas): per step,
    everything streamed before the LAST such event was discarded.
    """
    last_reset_index: dict[str, int] = {}
    for index, event in enumerate(events):
        if (
            event.kind == EventKind.LLM_RETRYING
            and event.step_id
            and event.payload.get("phase") == "mid_stream_after_delta"
        ):
            last_reset_index[event.step_id] = index
    if not last_reset_index:
        return events
    return [
        event
        for index, event in enumerate(events)
        if not (
            event.kind in (EventKind.TEXT_DELTA, EventKind.THINKING_DELTA)
            and event.step_id in last_reset_index
            and index < last_reset_index[event.step_id]
        )
    ]


def _build_run_replay_view(
    run: Run,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    events = _drop_discarded_stream_deltas(_events_for_replay(run))
    if not has_display_replay_events(events):
        return _build_semantic_event_replay_view(run, tool_records=tool_records)

    entries: list[tuple[float, int, ReplayEntry]] = []
    sequence = 0
    text_delta_step_ids = {event.step_id for event in events if event.kind == EventKind.TEXT_DELTA and event.step_id}
    for event in events:
        entries.append((event.ts, sequence, ReplayEvent(event)))
        sequence += 1
    for item in run.history.items():
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        if item.metadata.runtime_reminder:
            continue
        message = item.content
        if message.role == "user":
            entries.append((item.ts, sequence, _replay_user_entry(message, item.metadata)))
            sequence += 1
        elif message.role == "assistant":
            text = llm_message_text(message)
            step_id = item.metadata.step_id
            if text and (not step_id or step_id not in text_delta_step_ids):
                event = _synthetic_text_event(run, item.metadata, text, item.ts)
                entries.append((item.ts, sequence, ReplayEvent(event)))
                sequence += 1
    record_index = _ToolRecordIndex(tool_records or ())
    events_by_invocation: dict[str, list[Event]] = {}
    for event in events:
        if event.kind not in {
            EventKind.TOOL_CALL_STARTED,
            EventKind.TOOL_CALL_COMPLETED,
            EventKind.TOOL_DENIED,
            EventKind.TOOL_INVOCATION_UNKNOWN,
        }:
            continue
        record = record_index.for_event(event)
        if record is not None:
            events_by_invocation.setdefault(record.invocation_id, []).append(event)
    for record in tool_records or ():
        for event in _missing_tool_record_events(run, record, events_by_invocation.get(record.invocation_id, ())):
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1

    sorted_entries = tuple(entry for _ts, _sequence, entry in sorted(entries, key=lambda item: (item[0], item[1])))
    return ReplayView(entries=sorted_entries, event_backed=True)


def _build_semantic_event_replay_view(
    run: Run,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    record_index = _ToolRecordIndex(tool_records or ())
    seen_record_ids: set[str] = set()
    entries: list[tuple[float, int, ReplayEntry]] = []
    sequence = 0
    safety_reviews = _SafetyReviewIndex(_events_for_replay(run))

    for item in run.history.items():
        if item.kind == HistoryItemKind.MESSAGE:
            if item.metadata.runtime_reminder:
                continue
            message = item.content
            role = message.role
            if role == "user":
                entries.append((item.ts, sequence, _replay_user_entry(message, item.metadata)))
                sequence += 1
            elif role == "assistant":
                text = llm_message_text(message)
                if text:
                    event = _synthetic_text_event(run, item.metadata, text, item.ts)
                    entries.append((item.ts, sequence, ReplayEvent(event)))
                    sequence += 1
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            observation = item.content
            record = record_index.for_observation(item.metadata, observation, run_id=run.id)
            if record is not None:
                seen_record_ids.add(record.invocation_id)
            for event in safety_reviews.weave(
                _synthetic_tool_events(run, item.metadata, observation, item.ts, record=record)
            ):
                entries.append((event.ts, sequence, ReplayEvent(event)))
                sequence += 1
        elif item.kind == HistoryItemKind.SUMMARY:
            entries.append((item.ts, sequence, ReplaySummary(text=str(item.content))))
            sequence += 1

    for record in tool_records or ():
        if record.invocation_id in seen_record_ids:
            continue
        for event in safety_reviews.weave(_synthetic_tool_record_events(run, record)):
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1

    # SQLite 恢复的 run 只剩 durable 事件，走不到 event-backed 分支；持久化的
    # turn 完成标记与后台任务退出通知在这里合并进语义回放。后台通知不看
    # step_id——工具批次通道发射的是 step-scoped 事件（restore_run 已把 step
    # 事件并回 run.events），begin_turn/begin_wake_turn 通道是 run scope。
    # 没有任何条目时视图为空，不回退到另一套样子的投影（D51）。LLM 重试提示
    # 同样是 durable 的，按 ts 落在被重试的那段回复之前。安全审查结论已由
    # weave 挂到它审查的调用后面；找不到调用的结论不单独成行。
    for event in _events_for_replay(run):
        if event.kind is EventKind.TURN_FINISHED and not event.step_id:
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1
        elif event.kind in (
            EventKind.LLM_RETRYING,
            EventKind.BACKGROUND_TASK_NOTIFIED,
            EventKind.SUBAGENT_TASK_NOTIFIED,
            EventKind.BACKGROUND_TASK_KILLED,
            EventKind.REMINDER_DUE,
            EventKind.REMINDER_INVALIDATED,
        ):
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1

    sorted_entries = tuple(entry for _ts, _sequence, entry in sorted(entries, key=lambda item: (item[0], item[1])))
    return ReplayView(entries=sorted_entries, event_backed=True)


class _SafetyReviewIndex:
    """Durable SAFETY_REVIEWED events, keyed by the call they judged.

    A synthesized call's STARTED and outcome share one timestamp, and the
    verdict must land between them (live order: started → reviewed → outcome),
    so it is woven in by call identity instead of sorted by its own ts.
    """

    def __init__(self, events: Sequence[Event]) -> None:
        self._by_invocation: dict[str, Event] = {}
        self._by_call: dict[str, Event] = {}
        for event in events:
            if event.kind is not EventKind.SAFETY_REVIEWED:
                continue
            invocation_id = str(event.payload.get("invocation_id") or "")
            tool_call_id = str(event.payload.get("tool_call_id") or "")
            if invocation_id:
                self._by_invocation[invocation_id] = event
            elif tool_call_id:
                self._by_call[tool_call_id] = event

    def weave(self, events: Sequence[Event]) -> list[Event]:
        woven: list[Event] = []
        for event in events:
            woven.append(event)
            if event.kind is not EventKind.TOOL_CALL_STARTED:
                continue
            review = self._take(event)
            if review is not None:
                woven.append(
                    Event(
                        run_id=event.run_id,
                        step_id=event.step_id,
                        node_id=review.node_id,
                        kind=review.kind,
                        payload=dict(review.payload),
                        ts=event.ts,
                    )
                )
        return woven

    def _take(self, started: Event) -> Event | None:
        invocation_id = str(started.payload.get("invocation_id") or "")
        if invocation_id and invocation_id in self._by_invocation:
            return self._by_invocation.pop(invocation_id)
        tool_call_id = str(started.payload.get("tool_call_id") or "")
        if tool_call_id:
            return self._by_call.pop(tool_call_id, None)
        return None


def has_display_replay_events(events: Sequence[Event]) -> bool:
    return any(event.kind in _REPLAY_EVENT_KINDS for event in events)


class _ToolRecordIndex:
    """Resolve the same invocation identity for history and event replay.

    An explicit invocation id never falls back to a weaker key. Legacy
    records may omit ids, but only a unique, scope-compatible candidate
    can suppress journal supplementation. Ambiguous events stay visible.
    """

    def __init__(self, records: Sequence[ToolInvocationRecord]) -> None:
        self.by_invocation: dict[str, list[ToolInvocationRecord]] = {}
        self.by_step_call: dict[tuple[str, str], list[ToolInvocationRecord]] = {}
        self.by_call: dict[str, list[ToolInvocationRecord]] = {}
        self.by_name: dict[str, list[ToolInvocationRecord]] = {}
        for record in records:
            self.by_invocation.setdefault(record.invocation_id, []).append(record)
            self.by_step_call.setdefault((record.step_id, record.tool_call_id), []).append(record)
            self.by_call.setdefault(record.tool_call_id, []).append(record)
            self.by_name.setdefault(record.tool_name, []).append(record)

    def match(
        self,
        *,
        invocation_id: str = "",
        run_id: str = "",
        step_id: str = "",
        node_id: str = "",
        tool_call_id: str = "",
        tool_name: str = "",
        arguments: Any = None,
    ) -> ToolInvocationRecord | None:
        if invocation_id:
            candidates = self.by_invocation.get(invocation_id, ())
        elif tool_call_id:
            candidates = (
                self.by_step_call.get((step_id, tool_call_id), ()) if step_id else self.by_call.get(tool_call_id, ())
            )
        else:
            candidates = self.by_name.get(tool_name, ())
        matches = [
            record
            for record in candidates
            if (not run_id or record.run_id == run_id)
            and (not step_id or record.step_id == step_id)
            and (not node_id or record.node_id == node_id)
            and (not tool_call_id or record.tool_call_id == tool_call_id)
            # Old events without ids used name/arguments. Identified events
            # may carry only a display/recovery subset of the arguments.
            and (invocation_id or tool_call_id or not isinstance(arguments, dict) or arguments == record.arguments)
        ]
        return matches[0] if len(matches) == 1 else None

    def for_observation(
        self, metadata: HistoryMetadata, observation: ToolObservation, *, run_id: str
    ) -> ToolInvocationRecord | None:
        return self.match(
            invocation_id=observation.invocation_id or metadata.invocation_id,
            run_id=metadata.run_id or run_id,
            step_id=metadata.step_id,
            node_id=metadata.node_id,
            tool_call_id=observation.tool_call_id,
            tool_name=observation.tool_name,
            arguments=observation.arguments,
        )

    def for_event(self, event: Event) -> ToolInvocationRecord | None:
        return self.match(
            invocation_id=str(event.payload.get("invocation_id") or ""),
            run_id=event.run_id,
            step_id=event.step_id,
            node_id=event.node_id,
            tool_call_id=str(event.payload.get("tool_call_id") or ""),
            tool_name=str(event.payload.get("name") or ""),
            arguments=event.payload.get("arguments"),
        )


def _events_for_replay(run: Run) -> list[Event]:
    if run.events:
        events = list(run.events)
    else:
        events = [event for step in run.state.steps for event in step.events]
    # A steer renders from its history message (ReplayUserPrompt.steer); the
    # live-display event would echo it a second time.
    return [event for event in events if event.kind is not EventKind.USER_STEERED]


def _missing_tool_record_events(run: Run, record: ToolInvocationRecord, events: Sequence[Event]) -> list[Event]:
    # The caller has resolved all these events to this exact invocation.
    if record.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH:
        if any(event.kind == EventKind.TOOL_INVOCATION_UNKNOWN for event in events):
            return []
        return [_synthetic_unknown_tool_event(run, record)]
    if record.result is None:
        return []

    synthetic_events = _synthetic_tool_record_events(run, record)
    if not synthetic_events:
        return []

    terminal = synthetic_events[-1]
    if any(_event_covers_tool_record(event, record) for event in events):
        return []
    if any(event.kind == EventKind.TOOL_CALL_STARTED for event in events):
        return [terminal]
    return synthetic_events


def _event_covers_tool_record(event: Event, record: ToolInvocationRecord) -> bool:
    if event.kind == EventKind.TOOL_INVOCATION_UNKNOWN:
        return record.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    denied_statuses = {ToolInvocationStatus.DENIED, ToolInvocationStatus.CANCELED}
    if event.kind == EventKind.TOOL_DENIED and record.status in denied_statuses:
        return True
    if event.kind != EventKind.TOOL_CALL_COMPLETED:
        return False
    if record.status == ToolInvocationStatus.COMPLETED:
        return True
    if record.status == ToolInvocationStatus.FAILED:
        status = str(event.payload.get("status") or "")
        return status != "ok"
    return False


def _synthetic_text_event(run: Run, metadata: HistoryMetadata, text: str, ts: float) -> Event:
    return Event(
        run_id=metadata.run_id or run.id,
        step_id=metadata.step_id,
        node_id=metadata.node_id or "llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": text},
        ts=ts,
    )


def _synthetic_tool_events(
    run: Run,
    metadata: HistoryMetadata,
    observation: ToolObservation,
    ts: float,
    *,
    record: ToolInvocationRecord | None = None,
) -> list[Event]:
    if record is not None and record.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH:
        return [_synthetic_unknown_tool_event(run, record)]

    result = observation.result
    arguments = dict(observation.arguments)
    display_arguments = _display_arguments_from_result(arguments, result)
    identity = {
        "tool_call_id": observation.tool_call_id,
        "invocation_id": observation.invocation_id
        or metadata.invocation_id
        or (record.invocation_id if record is not None else ""),
    }
    started = Event(
        # The run owns the call's saved full output; a bare history (no run
        # around it) learns it from the journal record.
        run_id=metadata.run_id or run.id or (record.run_id if record is not None else ""),
        step_id=metadata.step_id or (record.step_id if record is not None else ""),
        node_id=metadata.node_id or (record.node_id if record is not None else "tools"),
        kind=EventKind.TOOL_CALL_STARTED,
        payload={
            **identity,
            "name": observation.tool_name,
            "arguments": arguments,
            "display_arguments": display_arguments,
        },
        ts=ts,
    )
    terminal_kind = EventKind.TOOL_DENIED if result.status == "denied" else EventKind.TOOL_CALL_COMPLETED
    terminal = Event(
        run_id=started.run_id,
        step_id=started.step_id,
        node_id=started.node_id,
        kind=terminal_kind,
        payload={
            **identity,
            "name": observation.tool_name,
            "arguments": arguments,
            "status": result.status,
            "text": result.text or result.error or "",
            "error": result.error,
            "exit_code": result.exit_code,
            "duration_ms": result.duration_ms,
            "display_arguments": display_arguments,
            **_tool_result_payload(result),
        },
        ts=ts,
    )
    return [started, terminal]


def _synthetic_tool_record_events(run: Run, record: ToolInvocationRecord) -> list[Event]:
    if record.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH:
        return [_synthetic_unknown_tool_event(run, record)]
    if record.result is None:
        return []

    ts = _record_replay_ts(record)
    display_arguments = _display_arguments_from_result(dict(record.arguments), record.result)
    started = Event(
        run_id=record.run_id or run.id,
        step_id=record.step_id,
        node_id=record.node_id or "tools",
        kind=EventKind.TOOL_CALL_STARTED,
        payload={
            "tool_call_id": record.tool_call_id,
            "invocation_id": record.invocation_id,
            "name": record.tool_name,
            "arguments": dict(record.arguments),
            "display_arguments": display_arguments,
        },
        ts=record.started_at or record.created_at or ts,
    )
    terminal_kind = EventKind.TOOL_DENIED if record.result.status == "denied" else EventKind.TOOL_CALL_COMPLETED
    terminal = Event(
        run_id=started.run_id,
        step_id=started.step_id,
        node_id=started.node_id,
        kind=terminal_kind,
        payload={
            "tool_call_id": record.tool_call_id,
            "invocation_id": record.invocation_id,
            "name": record.tool_name,
            "arguments": dict(record.arguments),
            "status": record.result.status,
            "text": record.result.text or record.result.error or "",
            "error": record.result.error,
            "exit_code": record.result.exit_code,
            "duration_ms": record.result.duration_ms,
            "display_arguments": display_arguments,
            **_tool_result_payload(record.result),
        },
        ts=ts,
    )
    return [started, terminal]


def _display_arguments_from_result(arguments: dict[str, Any], result) -> dict[str, Any]:
    display_arguments = dict(arguments)
    if result is None:
        return display_arguments
    persisted = getattr(getattr(result, "output", None), "persisted", None)
    if persisted is None:
        return display_arguments
    full_output_path = persisted.path
    full_output_uri = persisted.uri
    if not isinstance(full_output_path, str) or not isinstance(full_output_uri, str):
        return display_arguments
    for key in ("file_path", "path"):
        if display_arguments.get(key) == full_output_path:
            display_arguments[key] = full_output_uri
    return display_arguments


def _tool_result_payload(result) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    output = getattr(result, "output", None)
    if output is not None and (output.context_truncated or output.persisted is not None or output.background_status):
        output_payload: dict[str, Any] = {
            "background_status": output.background_status,
            "source_truncated": output.source_truncated,
            "context_truncated": output.context_truncated,
            "visible_output_chars": output.visible_output_chars,
            "persist_error": output.persist_error,
        }
        if output.persisted is not None:
            output_payload["persisted"] = {
                "path": output.persisted.path,
                "uri": output.persisted.uri,
                "chars": output.persisted.chars,
                "sha256": output.persisted.sha256,
            }
        if output.truncation is not None:
            output_payload["truncation"] = {
                "line": output.truncation.line,
                "column": output.truncation.column,
                "continue_read_offset": output.truncation.continue_read_offset,
            }
        payload["output"] = {key: value for key, value in output_payload.items() if value is not None and value != ""}
    filesystem_effect = getattr(result, "filesystem_effect", None)
    if filesystem_effect is not None:
        payload["filesystem_effect"] = {
            "kind": filesystem_effect.kind.value,
            "path": filesystem_effect.path,
            "reason": filesystem_effect.reason,
        }
    termination = getattr(result, "termination", None)
    if termination is not None:
        payload["termination"] = {
            "kind": termination.kind.value,
            "reason": termination.reason,
            "canceled_by": termination.canceled_by,
        }
    provider_metadata = getattr(result, "provider_metadata", None)
    if provider_metadata:
        payload["provider_metadata"] = provider_metadata
    display_metadata = getattr(result, "display_metadata", None)
    if display_metadata:
        payload["display_metadata"] = display_metadata
    display_diff = getattr(result, "display_diff", "")
    if display_diff:
        # Mirror the live completed event so synthetic replay events (events
        # missing) render the same diff as event-backed replay.
        payload["display_diff"] = display_diff
    return payload


def _synthetic_unknown_tool_event(run: Run, record: ToolInvocationRecord) -> Event:
    return Event(
        run_id=record.run_id or run.id,
        step_id=record.step_id,
        node_id=record.node_id or "tools",
        kind=EventKind.TOOL_INVOCATION_UNKNOWN,
        payload={
            "tool_call_id": record.tool_call_id,
            "invocation_id": record.invocation_id,
            "name": record.tool_name,
            "arguments": dict(record.arguments),
            "risk": record.risk.value if record.risk is not None else "",
            "reason": _tool_record_status_text(record),
        },
        ts=_record_replay_ts(record),
    )


def _tool_record_status_text(record: ToolInvocationRecord) -> str:
    if record.status.value == "unknown_after_crash":
        return "Tool may have executed, but Austere crashed before the result was persisted."
    return f"Tool invocation status: {record.status.value}."


def _record_replay_ts(record: ToolInvocationRecord) -> float:
    return record.finished_at or record.started_at or record.updated_at or record.created_at


def _replay_user_entry(message: LLMMessage, metadata: HistoryMetadata) -> ReplayUserPrompt | ReplayApprovedPlan:
    text = llm_message_text(message)
    if metadata.plan_approved:
        return ReplayApprovedPlan(text=_approved_plan_text(text, metadata))
    return ReplayUserPrompt(text, steer=metadata.steer)


def _approved_plan_text(text: str, metadata: HistoryMetadata) -> str:
    plan_text = metadata.approved_plan
    if plan_text:
        return plan_text
    marker = "The user approved this plan. Execute the task according to the approved plan:"
    if text.startswith(marker):
        return text[len(marker) :].strip()
    return text
