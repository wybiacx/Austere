"""austere.core ReAct execution adapter for the REPL loop."""

from __future__ import annotations

import asyncio

from austere.app.frontend import NULL_FRONTEND, EventSink
from austere.app.runtime import AgentRuntimeV2
from austere.core.agents import build_plannable_react_graph
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.plan import PlanClarificationResult, PlanReviewResult
from austere.core.runtime.run import Run


async def run_react_v2(
    runtime: AgentRuntimeV2,
    user_input: str,
    frontend: EventSink = NULL_FRONTEND,
) -> Run:
    try:
        frontend.reset_event_stream()
        run = runtime.begin_turn(user_input)
        await _execute_with_reason_capture(runtime, run, frontend)
    finally:
        frontend.flush_display()
    return run


async def run_plan_v2(
    runtime: AgentRuntimeV2,
    user_input: str,
    frontend: EventSink = NULL_FRONTEND,
) -> Run:
    try:
        frontend.reset_event_stream()
        run = runtime.begin_plan_turn(user_input)
        await _execute_with_reason_capture(runtime, run, frontend)
    finally:
        frontend.flush_display()
    return run


async def resume_react_v2(
    runtime: AgentRuntimeV2,
    frontend: EventSink = NULL_FRONTEND,
) -> Run:
    try:
        frontend.reset_event_stream()
        run = runtime.run
        if not runtime.can_resume():
            return run
        await _execute_with_reason_capture(runtime, run, frontend)
    finally:
        frontend.flush_display()
    return run


async def _execute_with_reason_capture(runtime: AgentRuntimeV2, run: Run, frontend: EventSink) -> None:
    """Run the graph and record why it stopped if it stops abnormally.

    The reason is persisted under `InterruptStateKey.CANCEL_REASON` so that
    the next turn's `begin_turn()` can turn unmatched `pending_tool_calls`
    into a truthful synthetic `ToolObservation(status="denied", text=reason)`.
    """
    try:
        await _run_current_react(runtime, run, frontend)
    except KeyboardInterrupt:
        run.state.data.setdefault(
            InterruptStateKey.CANCEL_REASON.value,
            "user pressed Ctrl+C before the pending tool call received a result",
        )
        _checkpoint_cancel_reason(runtime, run)
        raise
    except asyncio.CancelledError:
        run.state.data.setdefault(
            InterruptStateKey.CANCEL_REASON.value,
            "execution was canceled before the pending tool call received a result",
        )
        _checkpoint_cancel_reason(runtime, run)
        raise
    except RuntimeError as exc:
        if "max_auto_steps" in str(exc) or "max_steps" in str(exc):
            run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
                f"reached the max_auto_steps limit ({runtime.max_auto_steps}) "
                "before the run paused, stopped, or completed"
            )
        else:
            run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
                f"runtime error before the pending tool call received a result: {exc}"
            )
        _checkpoint_cancel_reason(runtime, run)
        raise
    except Exception as exc:
        run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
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


async def _run_current_react(runtime: AgentRuntimeV2, run: Run, frontend: EventSink) -> None:
    llm_context, compact_context = runtime.build_context_builders()
    graph = build_plannable_react_graph(
        runtime.llm,
        runtime.executor,
        plan_clarification_callback=getattr(frontend, "request_plan_clarification", _defer_plan_clarification),
        plan_review_callback=getattr(frontend, "request_plan_review", _cancel_plan_review),
        llm_context=llm_context,
        compact_context=compact_context,
        instruction_layers=runtime.instruction_layers,
    )

    engine = GraphEngine(max_auto_steps=runtime.max_auto_steps)
    await engine.run(
        graph,
        run,
        on_event=frontend.on_event,
        checkpoint=runtime.checkpoint_run if runtime.autosave else None,
    )


async def _cancel_plan_review(_request) -> PlanReviewResult:
    return PlanReviewResult(action="cancel", feedback="plan review unavailable")


async def _defer_plan_clarification(_request) -> PlanClarificationResult:
    return PlanClarificationResult(action="defer", feedback="plan clarification unavailable")
