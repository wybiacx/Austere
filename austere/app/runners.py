"""austere.core ReAct execution adapter for the REPL loop."""

from __future__ import annotations

import asyncio

from austere.app.runtime import AgentRuntimeV2
from austere.core.agents import build_react_graph
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.run import Run
from austere.tui.display import get_display
from austere.tui.events import on_event_v2, reset_event_stream_v2


async def run_react_v2(runtime: AgentRuntimeV2, user_input: str) -> Run:
    try:
        reset_event_stream_v2()
        run = runtime.begin_turn(user_input)
        await _execute_with_reason_capture(runtime, run)
    finally:
        get_display().reset()
    return run


async def resume_react_v2(runtime: AgentRuntimeV2) -> Run:
    try:
        reset_event_stream_v2()
        run = runtime.run
        if not runtime.can_resume():
            return run
        await _execute_with_reason_capture(runtime, run)
    finally:
        get_display().reset()
    return run


async def _execute_with_reason_capture(runtime: AgentRuntimeV2, run: Run) -> None:
    """Run the graph and record why it stopped if it stops abnormally.

    The reason is persisted in `run.state.data['cancel_reason']` so that the
    next turn's `begin_turn()` can turn unmatched `pending_tool_calls` into a
    truthful synthetic `ToolObservation(status="denied", text=reason)`.
    """
    try:
        await _run_current_react(runtime, run)
    except KeyboardInterrupt:
        run.state.data["cancel_reason"] = "user pressed Ctrl+C before the pending tool call received a result"
        _checkpoint_cancel_reason(runtime, run)
        raise
    except asyncio.CancelledError:
        run.state.data["cancel_reason"] = "execution was canceled before the pending tool call received a result"
        _checkpoint_cancel_reason(runtime, run)
        raise
    except RuntimeError as exc:
        if "max_steps" in str(exc):
            run.state.data["cancel_reason"] = (
                f"reached the max_steps limit ({runtime.max_steps}) before the pending tool call received a result"
            )
        else:
            run.state.data["cancel_reason"] = (
                f"runtime error before the pending tool call received a result: {exc}"
            )
        _checkpoint_cancel_reason(runtime, run)
        raise
    except Exception as exc:
        run.state.data["cancel_reason"] = (
            f"unexpected error before the pending tool call received a result: {type(exc).__name__}: {exc}"
        )
        _checkpoint_cancel_reason(runtime, run)
        raise


def _checkpoint_cancel_reason(runtime: AgentRuntimeV2, run: Run) -> None:
    try:
        runtime.checkpoint_run(run)
    except Exception:
        # Preserve the original execution failure; this save is best-effort.
        pass


async def _run_current_react(runtime: AgentRuntimeV2, run: Run) -> None:
    llm_context, compact_context = runtime.build_context_builders()
    graph = build_react_graph(
        runtime.llm,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
    )

    engine = GraphEngine(max_steps=runtime.max_steps)
    await engine.run(
        graph,
        run,
        on_event=on_event_v2,
        checkpoint=runtime.checkpoint_run if runtime.autosave else None,
    )
