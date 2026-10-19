from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from austere.api.background import BackgroundEventProjector
from austere.api.errors import AustereExecutionError, AustereStateError
from austere.api.events import (
    BackgroundTaskFinished,
    BackgroundTaskStarted,
    MessageCompleted,
    Retrying,
    TextDelta,
    TextReset,
    ToolCompleted,
    ToolOutputDelta,
    ToolStarted,
    TurnEvent,
    TurnFinished,
    TurnStarted,
    UserSteered,
)
from austere.api.results import _messages, _tool_call_from_payload
from austere.api.turn import await_cleanup
from austere.api.types import HostContext, TurnResult
from austere.app.attachments import AttachmentInput
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.flow.execution_context import bound_live_output

if TYPE_CHECKING:
    from austere.api.client import Client
    from austere.api.turn import TurnExecution

MAX_BUFFER_EVENTS = 1024
MAX_BUFFER_BYTES = 8 * 1024 * 1024


def _event_size(event: TurnEvent) -> int:
    return len(json.dumps(asdict(event), ensure_ascii=False).encode("utf-8"))


def _text_size(text: str) -> int:
    """Encoded size of ``text`` as a JSON string value, quotes excluded."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def _fitting_suffix(text: str, limit: int) -> int:
    """How many trailing characters of ``text`` fit in ``limit`` encoded bytes.

    A character costs one to six bytes (UTF-8, JSON escapes), so the count is
    searched for rather than derived from the byte excess.
    """
    low, high = 0, min(len(text), limit)
    while low < high:
        middle = (low + high + 1) // 2
        if _text_size(text[len(text) - middle :]) <= limit:
            low = middle
        else:
            high = middle - 1
    return low


class TurnStream:
    def __init__(
        self,
        client: Client,
        prompt: str | None,
        *,
        plan: bool = False,
        wake: bool = False,
        context: Sequence[HostContext] | None = None,
        attachments: Sequence[AttachmentInput] | None = None,
        timeout: float | None = None,
    ) -> None:
        self._client = client
        self._prompt = prompt
        self._plan = plan
        self._wake = wake
        self._context = context
        self._attachments = attachments
        self._timeout = timeout
        self._execution: TurnExecution | None = None
        self._queue: deque[tuple[TurnEvent, int]] = deque()
        self._bytes = 0
        self._sequence = 0
        self._changed = asyncio.Event()
        self._reader: asyncio.Task | None = None
        self._reading = False
        self._entered = False
        self._closed = False
        self._overflow = False
        self._terminal_sent = False
        self._failure_seen = False
        self._attempts: dict[str, int] = {}
        self._background: BackgroundEventProjector | None = None

    async def __aenter__(self) -> TurnStream:
        if self._entered:
            raise AustereStateError("A TurnStream can only be entered once")
        self._entered = True
        self._execution = self._client._begin(
            self._prompt,
            plan=self._plan,
            wake=self._wake,
            context=self._context,
            attachments=self._attachments,
            timeout=self._timeout,
            events=self,
        )
        self._background = BackgroundEventProjector()
        assert self._execution.task is not None
        self._execution.task.add_done_callback(lambda task: self._changed.set())
        self._emit(TurnStarted, trigger=self._execution.trigger)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        execution = self._require_execution()
        try:
            if execution.task is not None and not execution.task.done():
                execution.request_stop("SDK stream consumer exited", finish_reason="consumer_closed")
                await await_cleanup(execution.task)
            if exc_type is None and not self._failure_seen:
                execution.outcome()
        finally:
            self._closed = True
            self._queue.clear()
            self._bytes = 0

    def __aiter__(self) -> TurnStream:
        return self

    async def __anext__(self) -> TurnEvent:
        execution = self._require_execution()
        current = asyncio.current_task()
        if self._reading or (self._reader is not None and current is not self._reader):
            raise AustereStateError("A TurnStream permits only one event consumer")
        self._reader = current
        self._reading = True
        try:
            while not self._closed:
                if self._queue:
                    event, size = self._queue.popleft()
                    self._bytes -= size
                    return event
                assert execution.task is not None
                if execution.task.done():
                    execution.task.result()
                    if not self._terminal_sent:
                        self._terminal_sent = True
                        assert execution.result is not None
                        self._sequence += 1
                        return TurnFinished(**self._base(), result=execution.result)
                    if execution.failure is not None and not self._failure_seen:
                        self._failure_seen = True
                        raise execution.failure
                    raise StopAsyncIteration
                self._changed.clear()
                await self._changed.wait()
            raise StopAsyncIteration
        finally:
            self._reading = False

    async def result(self) -> TurnResult:
        try:
            return await self._require_execution().wait()
        except AustereExecutionError:
            self._failure_seen = True
            raise

    def request_stop(self, reason: str = "SDK stream user requested stop") -> bool:
        return self._require_execution().request_stop(reason)

    def _require_execution(self) -> TurnExecution:
        if self._execution is None:
            raise AustereStateError("Enter the stream with 'async with' before using it")
        self._client._check_loop()
        return self._execution

    def _base(self) -> dict:
        execution = self._require_execution()
        return {"run_id": execution.run_id, "turn_id": execution.id, "sequence": self._sequence, "ts": time.time()}

    def _emit(self, event_type, **payload) -> None:
        if self._overflow:
            return
        event = event_type(**{**self._base(), "sequence": self._sequence + 1}, **payload)
        size = _event_size(event)
        if len(self._queue) >= MAX_BUFFER_EVENTS or self._bytes + size > MAX_BUFFER_BYTES:
            if isinstance(event, ToolOutputDelta) and self._merge_output(event):
                self._changed.set()
                return
            self._overflow = True
            self._require_execution().request_stop("SDK event buffer overflow", finish_reason="event_buffer_overflow")
            return
        self._sequence += 1
        self._queue.append((event, size))
        self._bytes += size
        self._changed.set()

    def _merge_output(self, event: ToolOutputDelta) -> bool:
        """Fold a live output delta into the stream's latest queued delta.

        Tool output is a progress view, so a slow consumer loses its middle
        rather than the turn. The merged delta keeps the earlier sequence and
        position: this stream's newer text then precedes events queued in
        between. Returns False when nothing of the same stream is queued, or
        when the queue has no room even for an empty delta.
        """
        key = (event.tool_call_id, event.step_id, event.stream)
        for index in range(len(self._queue) - 1, -1, -1):
            queued, queued_size = self._queue[index]
            if isinstance(queued, ToolOutputDelta) and (queued.tool_call_id, queued.step_id, queued.stream) == key:
                break
        else:
            return False
        if event.omitted_chars:
            # The new delta's own gap would sit mid-text; omitted_chars can only
            # place a gap before the text, so the older text joins the gap.
            text, omitted = event.text, queued.omitted_chars + len(queued.text) + event.omitted_chars
        else:
            text, omitted = queued.text + event.text, queued.omitted_chars
        text, dropped, _ = bound_live_output(text)
        merged = replace(queued, text=text, omitted_chars=omitted + dropped)
        merged_size = _event_size(merged)
        budget = MAX_BUFFER_BYTES - (self._bytes - queued_size)
        if merged_size > budget:
            # The frame as if all text were dropped bounds omitted_chars' digits.
            frame = _event_size(replace(merged, text="", omitted_chars=merged.omitted_chars + len(text)))
            if frame > budget:
                return False
            text, trimmed, _ = bound_live_output(text, _fitting_suffix(text, budget - frame))
            merged = replace(merged, text=text, omitted_chars=merged.omitted_chars + trimmed)
            merged_size = _event_size(merged)
        self._queue[index] = (merged, merged_size)
        self._bytes += merged_size - queued_size
        return True

    def reset_run_events(self) -> None:
        self._attempts.clear()

    def flush_run_events(self) -> None:
        self._changed.set()

    def on_event(self, event: Event) -> None:
        try:
            self._project(event)
        except Exception as exc:
            # A display projection must not interrupt tool audit/journal writes.
            execution = self._require_execution()
            execution.external_error = exc
            execution.request_stop("SDK event projection failed", finish_reason="execution_error")

    def _project(self, event: Event) -> None:
        p = event.payload
        message_id = event.step_id
        if event.kind == EventKind.TEXT_DELTA and event.node_id == "llm":
            self._emit(TextDelta, message_id=message_id, text=p["text"], attempt=self._attempts.get(message_id, 1))
        elif event.kind == EventKind.LLM_RETRYING:
            next_attempt = int(p.get("next_attempt", 1))
            if event.node_id == "llm":
                self._attempts[message_id] = next_attempt
                if p.get("phase") == "mid_stream_after_delta":
                    self._emit(TextReset, message_id=message_id, attempt=next_attempt)
            self._emit(
                Retrying,
                message_id=message_id,
                attempt=int(p.get("attempt", 0)),
                next_attempt=next_attempt,
                delay_seconds=float(p.get("delay_seconds", 0)),
                phase=str(p.get("phase", "")),
                error_type=str(p.get("error_type", "")),
            )
        elif event.kind == EventKind.NODE_COMPLETED and event.node_id == "llm":
            run = self._require_execution().session.runtime.run
            items = [item for item in run.history.items() if item.metadata.step_id == message_id]
            for message in _messages(run, items):
                if message.role == "assistant":
                    self._emit(MessageCompleted, message_id=message_id, message=message)
        elif event.kind == EventKind.TOOL_CALL_STARTED:
            self._emit(
                ToolStarted,
                tool_call_id=str(p.get("tool_call_id", "")),
                step_id=event.step_id,
                name=p["name"],
                arguments=deepcopy(p.get("arguments", {})),
            )
        elif event.kind == EventKind.TOOL_OUTPUT_DELTA:
            self._emit(
                ToolOutputDelta,
                tool_call_id=str(p.get("tool_call_id", "")),
                step_id=event.step_id,
                stream=p.get("stream", "combined"),
                text=p["text"],
                omitted_chars=int(p.get("omitted_chars", 0)),
            )
        elif event.kind == EventKind.USER_STEERED:
            self._emit(UserSteered, steer_id=str(p.get("steer_id", "")), text=str(p.get("text", "")))
        elif event.kind in {EventKind.TOOL_CALL_COMPLETED, EventKind.TOOL_DENIED}:
            self._emit(
                ToolCompleted,
                step_id=event.step_id,
                tool_call=_tool_call_from_payload(p, node_id=event.node_id, step_id=event.step_id),
            )
            if self._background is not None:
                for kind, fields in self._background.completed(p, step_id=event.step_id):
                    self._emit(BackgroundTaskStarted if kind == "started" else BackgroundTaskFinished, **fields)
        elif event.kind in {
            EventKind.BACKGROUND_TASK_NOTIFIED,
            EventKind.SUBAGENT_TASK_NOTIFIED,
            EventKind.BACKGROUND_TASK_KILLED,
        }:
            for fields in BackgroundEventProjector.notified(event):
                self._emit(BackgroundTaskFinished, **fields)
