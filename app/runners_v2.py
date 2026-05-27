"""core_v2 ReAct execution adapter for the REPL loop."""

from __future__ import annotations

from core_v2.agents import build_react_graph
from core_v2.orchestration.engine import GraphEngine
from core_v2.runtime.run import Run

from app.runtime_v2 import AgentRuntimeV2
from tui.v2.display import get_display
from tui.v2.events import on_event_v2, reset_event_stream_v2


async def run_react_v2(runtime: AgentRuntimeV2, user_input: str) -> Run:
    try:
        reset_event_stream_v2()
        run = runtime.begin_turn(user_input)

        llm_context, compact_context = runtime.build_context_builders()
        graph = build_react_graph(
            runtime.llm,
            runtime.executor,
            llm_context=llm_context,
            compact_context=compact_context,
        )

        engine = GraphEngine(max_steps=runtime.max_steps)
        await engine.run(graph, run, on_event=on_event_v2)
    finally:
        get_display().reset()
    return run
