from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Literal

from austere.core.artifacts import CONTENT_EXEMPT_ARTIFACT_SOURCES, Artifact, ArtifactRef
from austere.core.context.builders import ContextBuilder, FullHistoryBuilder
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.runtime_reminders import (
    COMPACTION_NOTICE,
    ReminderDisplayEvent,
    RuntimeReminder,
    carried_reminder_messages,
    runtime_reminder_message,
)
from austere.core.context.user_injection import PendingReminders, inject_reminders
from austere.core.context.window import ContextUsageSnapshot, ContextWindow
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.errors import request_rejection
from austere.core.llm.messages import LLMMessage
from austere.core.orchestration.graph import Graph
from austere.core.orchestration.node import NodeContext, NodeResult, ToolBatchProgress
from austere.core.orchestration.spec import CompiledGraph
from austere.core.runtime.compaction_state import mark_compact_completed
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.human import clear_human_state, is_awaiting_human
from austere.core.runtime.run import Run, RunState
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.observation import ToolObservation

logger = logging.getLogger(__name__)

InputBoundary = Literal["before_model", "before_pause", "closing"]


class StepLimitExceeded(RuntimeError):
    """The graph paused at its configured execution-step limit."""


_NODE_FAILED_EMITTED = "_austere_node_failed_emitted"


def node_failure_emitted(exc: BaseException) -> bool:
    """Whether ``exc`` itself was reported through a NODE_FAILED event.

    Identity matters: an exception raised while settling the failure (the
    checkpoint after it, say) replaces the node's exception in flight but was
    never shown, so "the last step has an error" is not the same question.
    """
    return getattr(exc, _NODE_FAILED_EMITTED, False) is True


def store_observation_artifacts(
    observation: ToolObservation,
    run: Run,
    *,
    node_id: str,
    step_id: str,
) -> ToolObservation:
    """Store bytes-bearing artifacts into run.artifacts and swap ArtifactRefs
    into the observation.

    The single artifact-landing path: the engine calls it at the node boundary,
    and journal crash recovery calls it before re-appending a recovered
    observation — an artifact referenced from a history observation must always
    be resolvable in run.artifacts, or send-time image materialization would
    dangle on every following request. Content-exempt sources land through the
    rehydration step below, so a journal-recovered copy never stays
    content-less in the store; on the live path artifacts carry their bytes
    and the step is a no-op.
    """
    if not observation.result.artifacts:
        return observation
    refs: list[ArtifactRef] = []
    for artifact in observation.result.artifacts:
        if isinstance(artifact, Artifact):
            stored = run.artifacts.put(_rehydrate_content_exempt_artifact(artifact))
            ref = stored.to_ref()
            run.history.append_artifact_ref(
                ref,
                metadata=HistoryMetadata(
                    run_id=run.id,
                    node_id=node_id,
                    step_id=step_id,
                    tool_call_id=observation.tool_call_id,
                    tool_name=observation.tool_name,
                ),
            )
        else:
            ref = artifact
        refs.append(ref)
    return replace(observation, result=replace(observation.result, artifacts=refs))


def _rehydrate_content_exempt_artifact(artifact: Artifact) -> Artifact:
    """Read journal-omitted artifact bytes back from ``local_path``, once.

    Journal encodes omit CONTENT_EXEMPT_ARTIFACT_SOURCES bytes (see the
    whitelist in core.artifacts.model); without this step a journal-recovered
    copy would stay content-less in the store forever and every LLM request
    would re-read the CURRENT file — silently shipping new pixels under an
    observation whose text still describes the original read. Rehydration is
    size-verified: a file that fails the size check (or cannot be read) drops
    the ``local_path`` fallback instead, so send-time materialization degrades
    that image to an honest ``[image unavailable]`` marker. Verification stops
    at the byte count — a same-size rewrite passes. Never raises: this runs
    inside load_run, and a broken artifact must degrade one image, not kill
    every resume (same discipline as send-time _resolve_blocks).
    """
    if (
        artifact.content is not None
        or artifact.metadata.get("source") not in CONTENT_EXEMPT_ARTIFACT_SOURCES
        or not isinstance(artifact.metadata.get("local_path"), str)
    ):
        return artifact
    expected = artifact.metadata.get("size_bytes")
    if isinstance(expected, int) and 0 < expected <= MAX_IMAGE_ATTACHMENT_BYTES:
        try:
            path = Path(artifact.metadata["local_path"]).expanduser()
            # Stat before read: a mismatch must not cost reading an
            # arbitrarily large replacement file into memory.
            if path.stat().st_size == expected:
                content = path.read_bytes()
                if len(content) == expected:
                    return replace(artifact, content=content)
        except Exception:
            pass
    metadata = {key: value for key, value in artifact.metadata.items() if key != "local_path"}
    return replace(artifact, metadata=metadata)


class GraphEngine:
    def __init__(
        self,
        context_builder: ContextBuilder | None = None,
        max_auto_steps: int | None = None,
        tool_reminder_provider: Callable[[Sequence[ToolObservation]], PendingReminders] | None = None,
        summary_reminder_provider: Callable[[], Sequence[RuntimeReminder]] | None = None,
        summary_context_provider: Callable[[], ContextWindow] | None = None,
        input_boundary: Callable[[Run, InputBoundary], bool] | None = None,
    ):
        self.context_builder = context_builder or FullHistoryBuilder()
        self.max_auto_steps = max_auto_steps
        # Batch-closing runtime reminders (must not raise; the caller
        # passes a fail-safe collector). Called once per closed batch with
        # all of its observations; the result goes through inject_reminders
        # after the WHOLE batch landed, so a user-role reminder never sits
        # between two tool results of the same assistant tool_calls message,
        # and the collector's marks run only once the notice is in history.
        self.tool_reminder_provider = tool_reminder_provider
        # Regenerable reminders (must not raise), re-run after every summary
        # the engine writes. CHANNEL CONTRACT: everything returned here is
        # definitionally regenerable — it lands behind the summary and is
        # re-created at every compaction, so a carried copy plus a
        # regenerated one would duplicate. The carry attribute is therefore
        # deliberately overridden to no-carry on append; do not register
        # providers whose reminders are meant to be carried.
        self.summary_reminder_provider = summary_reminder_provider
        # Synchronous: no new cancellation point between summary commit and
        # advancing the graph's durable resume position.
        self.summary_context_provider = summary_context_provider
        # In-process user input added to the running turn (must not raise
        # for ordinary bookkeeping; synchronous). Called with "before_model"
        # when advancing into the entry node with no open tool batch, with
        # "before_pause" before a human-input pause (True continues the turn
        # along the default edge instead of pausing), and with "closing"
        # before the run completes.
        self.input_boundary = input_boundary

    async def run(
        self,
        graph: Graph | CompiledGraph,
        run: Run,
        *,
        on_event: Callable[[Event], None] | None = None,
        checkpoint: Callable[[Run], None] | None = None,
    ) -> Run:
        if run.state.done:
            return run
        compiled = graph if isinstance(graph, CompiledGraph) else CompiledGraph(graph=graph)
        for key, value in compiled.initial_state.items():
            run.state.data.setdefault(key, value)
        graph_def = compiled.graph
        context_builder = compiled.context_builder or self.context_builder
        current = run.state.current_node or graph_def.entry
        if run.state.current_node is None:
            run.state.current_node = current
            self._checkpoint(run, checkpoint)
        steps = 0
        while self.max_auto_steps is None or steps < self.max_auto_steps:
            try:
                result = await self._run_node(
                    graph_def,
                    run,
                    current,
                    context_builder=context_builder,
                    on_event=on_event,
                )
            except Exception:
                self._checkpoint(run, checkpoint)
                raise
            steps += 1
            run.state.iteration += 1
            if result.pause:
                run.state.current_node = current
                run.state.done = False
                resume_to = graph_def.default_next(current) if is_awaiting_human(run.state) else None
                # Same synchronous step as the pause decision: in-process user
                # input either lands here and continues the turn, or the
                # boundary closes acceptance before RUN_PAUSED — no input can
                # slip in between and be stranded.
                if resume_to is not None and self._input_boundary(run, "before_pause"):
                    clear_human_state(run.state)
                    current = resume_to
                    run.state.current_node = current
                    self._checkpoint(run, checkpoint)
                    continue
                self._emit(run, "", current, EventKind.RUN_PAUSED, {}, on_event)
                self._checkpoint(run, checkpoint)
                return run
            next_node = self._next_node(graph_def, current, result, run)
            if result.stop or next_node is None:
                self._input_boundary(run, "closing")
                run.state.current_node = None
                run.state.done = True
                self._emit(run, "", "", EventKind.RUN_COMPLETED, {}, on_event)
                self._checkpoint(run, checkpoint)
                return run
            current = next_node
            run.state.current_node = current
            if current == graph_def.entry and not run.state.pending_tool_calls:
                # The entry node precedes every model call, and no tool batch
                # is open here: the safe point for mid-turn user input.
                self._input_boundary(run, "before_model")
            self._checkpoint(run, checkpoint)
        raise StepLimitExceeded(
            f"graph exceeded max_auto_steps={self.max_auto_steps} before it paused, stopped, or completed."
        )

    def _input_boundary(self, run: Run, boundary: InputBoundary) -> bool:
        if self.input_boundary is None:
            return False
        return self.input_boundary(run, boundary)

    async def _run_node(
        self,
        graph: Graph,
        run: Run,
        node_id: str,
        *,
        context_builder: ContextBuilder,
        on_event: Callable[[Event], None] | None,
    ) -> NodeResult:
        node = graph.get_node(node_id)
        step_id = str(uuid.uuid4())
        build_started = time.monotonic()
        window = await context_builder.build(run.history, node_id=node_id, run_id=run.id)
        context_build_ms = int((time.monotonic() - build_started) * 1000)
        events: list[Event] = []

        def emit(kind: EventKind, payload: dict) -> None:
            event = Event(run_id=run.id, step_id=step_id, node_id=node_id, kind=kind, payload=payload)
            events.append(event)
            run.events.append(event)
            if on_event:
                on_event(event)

        emit(EventKind.NODE_STARTED, {})
        started = time.monotonic()
        try:
            result = await node.run(
                NodeContext(
                    window=window,
                    history=run.history,
                    state=run.state,
                    run_id=run.id,
                    step_id=step_id,
                    node_id=node_id,
                    emit=emit,
                    artifacts=run.artifacts,
                )
            )
        except asyncio.CancelledError as exc:
            # A multi-call node may have completed billable requests before
            # cancellation. Record only accounting, never its partial result.
            usage = getattr(exc, "usage", None)
            if isinstance(usage, Usage):
                run.state.steps.append(
                    Step(
                        id=step_id,
                        node_id=node_id,
                        inputs=window,
                        output=StepOutput(error="execution canceled"),
                        usage=usage,
                        duration_ms=int((time.monotonic() - started) * 1000),
                        events=events,
                    )
                )
            raise
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            self._record_failure(run, step_id, node_id, window, events, emit, exc, duration_ms, context_build_ms)
            raise

        duration_ms = int((time.monotonic() - started) * 1000)
        self._persist_result(result, run, node_id, step_id, emit=emit)
        self._update_pending_tools(result, run.state)
        post_summary_context = None
        if result.summary and self.summary_context_provider is not None:
            try:
                post_summary_context = ContextUsageSnapshot.from_window(self.summary_context_provider())
            except Exception:
                # The summary is already committed; a display estimate must
                # not turn it into a failed/retried compaction.
                logger.exception("post-summary context estimation failed")
        self._record_step(result, run, step_id, node_id, window, events, duration_ms, post_summary_context)
        emit(
            EventKind.NODE_COMPLETED,
            {"stop": result.stop, "duration_ms": duration_ms, "context_build_ms": context_build_ms},
        )
        return result

    def _record_failure(
        self,
        run: Run,
        step_id: str,
        node_id: str,
        window: ContextWindow,
        events: list[Event],
        emit: Callable[[EventKind, dict], None],
        exc: Exception,
        duration_ms: int,
        context_build_ms: int,
    ) -> None:
        progress = getattr(exc, "tool_batch_progress", None)
        partial = NodeResult()
        if isinstance(progress, ToolBatchProgress):
            partial.tool_observations = progress.observations
            self._persist_result(
                partial,
                run,
                node_id,
                step_id,
                emit=emit,
                tool_batch_complete=not progress.pending_tool_calls,
            )
            run.state.pending_tool_calls = list(progress.pending_tool_calls)
            run.state.done = progress.stop
            if progress.stop:
                run.state.current_node = None
        else:
            run.state.done = False
        error_text = f"{type(exc).__name__}: {exc}"
        payload = {"error": error_text, "duration_ms": duration_ms, "context_build_ms": context_build_ms}
        rejection = request_rejection(exc)
        if rejection is not None:
            payload["request_rejection"] = rejection.to_dict()
        emit(EventKind.NODE_FAILED, payload)
        # Exceptions with __slots__ cannot carry the mark; they then simply
        # count as not shown and the frontend prints them again.
        with suppress(AttributeError):
            setattr(exc, _NODE_FAILED_EMITTED, True)
        # A node exception may carry the token usage its failed LLM calls
        # consumed (e.g. SummaryComplianceError); record it so /stats and
        # SDK accounting still cover failed attempts.
        usage = getattr(exc, "usage", None)
        if not isinstance(usage, Usage):
            usage = NodeResult().usage
        run.state.steps.append(
            Step(
                id=step_id,
                node_id=node_id,
                inputs=window,
                output=StepOutput(error=error_text, tool_observations=partial.tool_observations),
                usage=usage,
                duration_ms=duration_ms,
                events=events,
            )
        )

    def _persist_result(
        self,
        result: NodeResult,
        run: Run,
        node_id: str,
        step_id: str,
        emit: Callable[[EventKind, dict], None],
        *,
        tool_batch_complete: bool = True,
    ) -> None:
        meta = node_metadata(run.id, node_id, step_id)
        if result.summary:
            # The summary paraphrase excludes reminders and projection reads
            # only items after it, so the still-open turn's reminders are
            # re-appended verbatim behind the summary to survive compaction.
            # Deliberate exception to the user_injection entry point: this is
            # context preservation, not a new injection — nothing is marked,
            # counted, displayed, or deferred here.
            carried = carried_reminder_messages(run.history.items())
            run.history.append_summary(result.summary, metadata=meta)
            # Completion marker for the gate's no-progress guard: set only
            # when a summary actually lands, so an abandoned or failed
            # compaction never masquerades as one that ran.
            mark_compact_completed(run.state)
            # The notice warns the model that the summary is a paraphrase, not
            # a transcript. It goes first (right behind the summary it
            # qualifies); the still-open turn's carried reminders follow, and
            # regenerated state projections come last (freshest wins under
            # the reminder contract). no_carry keeps the notice and the
            # regenerated reminders out of the next carry, so repeated
            # same-turn compactions never accumulate stale copies.
            no_carry_meta = replace(meta, runtime_reminder=True, runtime_reminder_no_carry=True)
            run.history.append_message(runtime_reminder_message([COMPACTION_NOTICE]), metadata=no_carry_meta)
            for message in carried:
                run.history.append_message(message, metadata=replace(meta, runtime_reminder=True))
            if self.summary_reminder_provider is not None:
                regenerated = self.summary_reminder_provider()
                if regenerated:
                    # Deliberate coercion, not a missed carry split: anything
                    # regenerated behind a summary must be no-carry or the
                    # next same-turn compaction would carry the old copy AND
                    # regenerate a fresh one (see the channel contract in
                    # __init__).
                    run.history.append_message(runtime_reminder_message(regenerated), metadata=no_carry_meta)
        else:
            messages = _result_llm_messages(result)
            for index, message in enumerate(messages):
                run.history.append_message(message, metadata=meta.merge(result.message_metadata.get(index)))
        processed: list[ToolObservation] = []
        for observation in result.tool_observations:
            processed.append(self._process_artifacts(observation, run, node_id, step_id))
        result.tool_observations = processed
        for observation in processed:
            run.history.append_tool_observation(observation, metadata=meta)
        # Reminder providers consume notifications. A partial commit must not
        # drain them or insert a user message into an unfinished tool batch.
        if tool_batch_complete and processed and self.tool_reminder_provider is not None:
            # 显示事件是 step-scoped(随 emit 闭包同落 Step.events / run.events /
            # on_event);入口保证它在写入和标记之后发射,且发射异常(kind 还原
            # 失败、下游 UI handler bug)不会变成节点失败。
            def display(event: ReminderDisplayEvent) -> None:
                emit(EventKind(event.kind), dict(event.payload))

            inject_reminders(
                run.history,
                self.tool_reminder_provider(processed),
                run_id=run.id,
                batch_open=False,
                extra=HistoryMetadata(node_id=node_id, step_id=step_id),
                display=display,
            )

    def _process_artifacts(
        self,
        observation: ToolObservation,
        run: Run,
        node_id: str,
        step_id: str,
    ) -> ToolObservation:
        return store_observation_artifacts(observation, run, node_id=node_id, step_id=step_id)

    def _update_pending_tools(self, result: NodeResult, state: RunState) -> None:
        if result.tool_calls:
            state.pending_tool_calls = result.tool_calls
        elif result.tool_observations:
            state.pending_tool_calls = []

    def _record_step(
        self,
        result: NodeResult,
        run: Run,
        step_id: str,
        node_id: str,
        window: ContextWindow,
        events: list[Event],
        duration_ms: int,
        post_summary_context: ContextUsageSnapshot | None = None,
    ) -> None:
        run.state.steps.append(
            Step(
                id=step_id,
                node_id=node_id,
                inputs=window,
                output=StepOutput(
                    reasoning=result.reasoning,
                    text=result.output_text,
                    reasoning_details=result.reasoning_details,
                    tool_calls=result.tool_calls,
                    tool_observations=result.tool_observations,
                    outcome=result.outcome,
                    post_summary_context=post_summary_context,
                ),
                usage=result.usage,
                duration_ms=duration_ms,
                events=events,
            )
        )

    def _next_node(self, graph: Graph, current: str, result: NodeResult, run: Run) -> str | None:
        for route in graph.conditional_routes:
            if route.source != current:
                continue
            matched, target = route.resolve(run, current, result)
            if matched:
                return target
        return graph.default_next(current)

    def _emit(
        self,
        run: Run,
        step_id: str,
        node_id: str,
        kind: EventKind,
        payload: dict,
        on_event: Callable[[Event], None] | None,
    ) -> None:
        event = Event(run_id=run.id, step_id=step_id, node_id=node_id, kind=kind, payload=payload)
        run.events.append(event)
        if on_event:
            on_event(event)

    def _checkpoint(
        self,
        run: Run,
        checkpoint: Callable[[Run], None] | None,
    ) -> None:
        if checkpoint:
            checkpoint(run)


def _result_llm_messages(result: NodeResult) -> list[LLMMessage]:
    return result.llm_messages
