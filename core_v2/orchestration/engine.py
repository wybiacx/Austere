from __future__ import annotations

import time
import uuid
from collections.abc import Callable

from core_v2.context.builders import ContextBuilder, FullHistoryBuilder
from core_v2.orchestration.graph import Graph
from core_v2.orchestration.node import NodeContext, NodeResult
from core_v2.runtime.event import Event, EventKind
from core_v2.runtime.run import Run
from core_v2.runtime.step import Step, StepOutput


class GraphEngine:
    def __init__(self, context_builder: ContextBuilder | None = None, max_steps: int = 50):
        self.context_builder = context_builder or FullHistoryBuilder()
        self.max_steps = max_steps

    async def run(
        self,
        graph: Graph,
        run: Run,
        *,
        on_event: Callable[[Event], None] | None = None,
    ) -> Run:
        current = run.state.current_node or graph.entry
        for _ in range(self.max_steps):
            run.state.current_node = current
            result = await self._run_node(graph, run, current, on_event=on_event)
            next_node = self._next_node(graph, current, result)
            run.state.iteration += 1
            if result.stop or next_node is None:
                run.state.current_node = None
                run.state.done = True
                self._emit(run, "", "", EventKind.RUN_COMPLETED, {}, on_event)
                return run
            current = next_node
        raise RuntimeError(f"graph exceeded max_steps={self.max_steps}")

    async def _run_node(
        self,
        graph: Graph,
        run: Run,
        node_id: str,
        *,
        on_event: Callable[[Event], None] | None,
    ) -> NodeResult:
        node = graph.get_node(node_id)
        step_id = str(uuid.uuid4())
        window = await self.context_builder.build(run.memory, node_id=node_id, state=run.state)
        events: list[Event] = []

        def emit(kind: EventKind, payload: dict) -> None:
            event = Event(run_id=run.id, step_id=step_id, node_id=node_id, kind=kind, payload=payload)
            events.append(event)
            if on_event:
                on_event(event)

        emit(EventKind.NODE_STARTED, {})
        started = time.monotonic()
        try:
            result = await node.run(
                NodeContext(
                    window=window,
                    memory=run.memory,
                    state=run.state,
                    run_id=run.id,
                    step_id=step_id,
                    node_id=node_id,
                    emit=emit,
                )
            )
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            error_text = f"{type(exc).__name__}: {exc}"
            emit(EventKind.NODE_FAILED, {"error": error_text})
            run.state.done = False
            run.state.steps.append(
                Step(
                    id=step_id,
                    node_id=node_id,
                    inputs=window,
                    output=StepOutput(error=error_text),
                    usage=NodeResult().usage,
                    duration_ms=duration_ms,
                    events=events,
                )
            )
            raise
        duration_ms = int((time.monotonic() - started) * 1000)
        for message in result.messages:
            run.memory.append_message(message, metadata={"node_id": node_id, "step_id": step_id})
        for observation in result.tool_observations:
            run.memory.append_tool_observation(observation, metadata={"node_id": node_id, "step_id": step_id})
        if result.tool_calls:
            run.state.pending_tool_calls = result.tool_calls
        elif result.tool_observations:
            run.state.pending_tool_calls = []

        emit(EventKind.NODE_COMPLETED, {"next_node": result.next_node, "stop": result.stop})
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
                ),
                usage=result.usage,
                duration_ms=duration_ms,
                events=events,
            )
        )
        return result

    def _next_node(self, graph: Graph, current: str, result: NodeResult) -> str | None:
        if result.next_node is not None:
            return result.next_node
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
        if on_event:
            on_event(Event(run_id=run.id, step_id=step_id, node_id=node_id, kind=kind, payload=payload))
