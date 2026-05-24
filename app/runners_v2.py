"""core_v2 ReAct execution adapter for the REPL loop."""

from __future__ import annotations

import uuid

from core_v2.agents import build_react_graph
from core_v2.orchestration.engine import GraphEngine
from core_v2.runtime.run import Run

from app.runtime_v2 import AgentRuntimeV2
from tui.activity import ActivityCursor
from tui.events_v2 import on_event_v2, reset_event_stream_v2
from tui.markdown import flush_markdown_stream


async def run_react_v2(runtime: AgentRuntimeV2, user_input: str) -> Run:
    reset_event_stream_v2()
    runtime.memory.append_message({"role": "user", "content": user_input})
    run = Run(id=str(uuid.uuid4()), memory=runtime.memory)
    if runtime.force_compact:
        run.state.data["force_compact"] = True
        runtime.force_compact = False

    llm_context, compact_context = runtime.build_context_builders()
    graph = build_react_graph(
        runtime.llm,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
    )

    async with ActivityCursor() as cursor:
        event_cb = cursor.wrap_event_v2(on_event_v2)
        raw_approval = runtime.approval_callback
        if raw_approval is not None:
            runtime.executor.approval_callback = cursor.wrap_async_callback(raw_approval)
        engine = GraphEngine(max_steps=runtime.max_steps)
        try:
            await engine.run(graph, run, on_event=event_cb)
        finally:
            if raw_approval is not None:
                runtime.executor.approval_callback = raw_approval
            flush_markdown_stream()
    print()
    return run
