from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import ToolProvider
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.audit_events import ToolAuditEventFactory
from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.flow.outcome import ToolAuditEvent, ToolAuditKind, ToolAuditSink

if TYPE_CHECKING:
    from austere.core.persistence.checkpoint import WorkspaceMutationRecorder

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderInvocation:
    result: ToolResult
    events: list[ToolAuditEvent]
    finished_event_recorded: bool = False


class ToolProviderInvoker:
    def __init__(
        self,
        provider: ToolProvider,
        *,
        audit_events: ToolAuditEventFactory,
        mutation_recorder: WorkspaceMutationRecorder | None = None,
        checkpoint_id_provider: Callable[[], str] | None = None,
    ):
        self.provider = provider
        self.audit_events = audit_events
        self.mutation_recorder = mutation_recorder
        self.checkpoint_id_provider = checkpoint_id_provider

    async def invoke(
        self,
        invocation: ToolInvocation,
        *,
        audit: ToolAuditSink | None = None,
        invocation_id: str | None = None,
    ) -> ProviderInvocation:
        events: list[ToolAuditEvent] = []
        self._record(events, audit, self.audit_events.invocation_started(invocation, invocation_id=invocation_id))
        started = time.monotonic()
        token = None
        loop = asyncio.get_running_loop()
        loop_thread_id = threading.get_ident()
        stream_active = threading.Event()
        stream_active.set()
        cancel_event = threading.Event()
        deferred_commits: list[Callable[[], None]] = []
        output_lock = threading.Lock()
        output_sequence = 0

        def record_stream_delta(event: ToolAuditEvent) -> None:
            if not stream_active.is_set():
                return
            try:
                self._record(events, audit, event)
            except Exception:
                logger.debug("tool output delta audit sink failed", exc_info=True)

        def stream_sink(payload: dict[str, Any]) -> None:
            nonlocal output_sequence
            if not stream_active.is_set() or loop.is_closed():
                return
            text = payload.get("text")
            if not isinstance(text, str) or not text:
                return
            stream = str(payload.get("stream") or "combined")
            if stream not in {"stdout", "stderr", "combined"}:
                stream = "combined"
            with output_lock:
                output_sequence += 1
                sequence = output_sequence
            delta: dict[str, Any] = {
                "name": invocation.tool_name,
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
                "stream": stream,
                "text": text,
                "sequence": sequence,
            }
            for field in ("omitted_chars", "omitted_lines"):
                value = payload.get(field)
                if isinstance(value, int) and value > 0:
                    delta[field] = value
            event = ToolAuditEvent(ToolAuditKind.TOOL_OUTPUT_DELTA, delta)
            if threading.get_ident() == loop_thread_id:
                record_stream_delta(event)
                return
            try:
                loop.call_soon_threadsafe(record_stream_delta, event)
            except RuntimeError:
                logger.debug("tool output delta loop scheduling failed", exc_info=True)

        if invocation_id is not None:
            checkpoint_id = ""
            mutation_recorder = None
            if self.checkpoint_id_provider is not None:
                checkpoint_id = self.checkpoint_id_provider()
                if checkpoint_id:
                    mutation_recorder = self.mutation_recorder
            token = set_tool_execution_context(
                ToolExecutionContext(
                    run_id=invocation.run_id,
                    step_id=invocation.step_id,
                    node_id=invocation.node_id,
                    invocation_id=invocation_id,
                    checkpoint_id=checkpoint_id,
                    tool_call_id=invocation.tool_call_id,
                    mutation_recorder=mutation_recorder,
                    stream_sink=stream_sink,
                    cancel_event=cancel_event,
                    commit_sink=deferred_commits.append,
                )
            )
        try:
            try:
                result = await self.provider.invoke(invocation.tool_name, invocation.arguments)
            except asyncio.CancelledError:
                stream_active.clear()
                # The worker thread keeps running with nowhere to return its
                # result; tell it so it can stop and undo work nobody will see.
                cancel_event.set()
                raise
            except Exception as exc:
                stream_active.clear()
                duration_ms = int((time.monotonic() - started) * 1000)
                result = ToolResult(
                    status="error",
                    text=f"Error executing {invocation.tool_name}: {exc}",
                    duration_ms=duration_ms,
                )
                self._record(
                    events,
                    audit,
                    self.audit_events.invocation_finished(invocation, result, invocation_id=invocation_id),
                )
                return ProviderInvocation(result=result, events=events, finished_event_recorded=True)
            await asyncio.sleep(0)
            stream_active.clear()
            # Last cancellation point of the whole chain: from here the
            # executor and the tool node are synchronous up to appending the
            # observation, so work the body deferred is finally safe to apply.
            # A cancel at the sleep above discards the result — and with it
            # these commits, which is exactly the point.
            for commit in deferred_commits:
                try:
                    commit()
                except Exception:
                    # The result is already valid and stays delivered, so this
                    # must not fail the call — but it is durable state the tool
                    # meant to record (a consumed read pointer, a "the model has
                    # seen this" flag), and losing it silently shows up later as
                    # repeated output or a repeated notification. Loud enough to
                    # be found, and the rest of the batch still applies.
                    logger.warning(
                        "deferred tool commit failed for %s; its state change was not applied",
                        invocation.tool_name,
                        exc_info=True,
                    )
        finally:
            if token is not None:
                reset_tool_execution_context(token)
        if result.duration_ms == 0:
            result.duration_ms = int((time.monotonic() - started) * 1000)
        return ProviderInvocation(result=result, events=events)

    def _record(
        self,
        events: list[ToolAuditEvent],
        audit: ToolAuditSink | None,
        event: ToolAuditEvent,
    ) -> None:
        events.append(event)
        if audit:
            audit(event)
