"""austere.core ReAct execution adapter for app sessions."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from austere.app.attachments import AttachmentInput
from austere.app.interactions import DENY_USER_INTERACTION_PORT, UserInteractionPort
from austere.app.runtime import MANUAL_COMPACT_GRAPH, AgentRuntimeV2
from austere.app.runtime.reminders import ensure_plan_state_reminder
from austere.app.runtime.scheduled_reminders import ensure_reminder_invalidations
from austere.core.agents import build_manual_compact_graph, build_react_graph
from austere.core.context.history_metadata import HostContext
from austere.core.orchestration.engine import GraphEngine, StepLimitExceeded
from austere.core.runtime.event import Event
from austere.core.runtime.human import is_waiting_for_human
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.run import Run

# runner 是低层执行层，只输出原始事件流（on_event 回调）。RunEventSink 的
# 生命周期（reset_run_events / flush_run_events）由 AgentSession._run_turn
# 驱动——runner 拿不到 sink，类型上就无法驱动、也无法被误加生命周期调用。

OnEvent = Callable[[Event], None]


async def run_react_v2(
    runtime: AgentRuntimeV2,
    user_input: str,
    *,
    on_event: OnEvent | None = None,
    interactions: UserInteractionPort = DENY_USER_INTERACTION_PORT,
    attachments: Sequence[AttachmentInput] | None = None,
    context: Sequence[HostContext] = (),
) -> Run:
    run = runtime.begin_turn(user_input, attachments=attachments, on_event=on_event, context=context)
    await _execute_with_reason_capture(runtime, run, on_event=on_event, interactions=interactions)
    return run


async def run_plan_v2(
    runtime: AgentRuntimeV2,
    user_input: str,
    *,
    on_event: OnEvent | None = None,
    interactions: UserInteractionPort = DENY_USER_INTERACTION_PORT,
    attachments: Sequence[AttachmentInput] | None = None,
    context: Sequence[HostContext] = (),
) -> Run:
    run = runtime.begin_plan_turn(user_input, attachments=attachments, on_event=on_event, context=context)
    await _execute_with_reason_capture(runtime, run, on_event=on_event, interactions=interactions)
    return run


async def run_wake_v2(
    runtime: AgentRuntimeV2,
    *,
    on_event: OnEvent | None = None,
    interactions: UserInteractionPort = DENY_USER_INTERACTION_PORT,
) -> Run:
    """Run a background-completion wake turn: no user message, opened by the
    completion reminder. A no-op returning the current run when nothing is
    pending (the session pre-checks, so this is only a race guard)."""
    run = runtime.begin_wake_turn(on_event=on_event)
    if run is None:
        return runtime.run
    await _execute_with_reason_capture(runtime, run, on_event=on_event, interactions=interactions)
    return run


async def resume_react_v2(
    runtime: AgentRuntimeV2,
    *,
    on_event: OnEvent | None = None,
    interactions: UserInteractionPort = DENY_USER_INTERACTION_PORT,
) -> Run:
    run = runtime.run
    if not runtime.can_resume():
        return run
    await _execute_with_reason_capture(runtime, run, on_event=on_event, interactions=interactions)
    return run


async def run_manual_compact_v2(
    runtime: AgentRuntimeV2,
    *,
    on_event: OnEvent | None = None,
    interactions: UserInteractionPort = DENY_USER_INTERACTION_PORT,
) -> Run:
    run = runtime.begin_manual_compact()
    await _execute_with_reason_capture(
        runtime,
        run,
        run_graph=_run_manual_compact,
        on_event=on_event,
        interactions=interactions,
        graph_name=MANUAL_COMPACT_GRAPH,
    )
    if is_waiting_for_human(run.state):
        runtime.clear_resume_graph(MANUAL_COMPACT_GRAPH)
        runtime.checkpoint_run(run, graph_name=MANUAL_COMPACT_GRAPH)
    return run


async def resume_manual_compact_v2(
    runtime: AgentRuntimeV2,
    *,
    on_event: OnEvent | None = None,
    interactions: UserInteractionPort = DENY_USER_INTERACTION_PORT,
) -> Run:
    run = runtime.run
    if not runtime.can_resume():
        return run
    await _execute_with_reason_capture(
        runtime,
        run,
        run_graph=_run_manual_compact,
        on_event=on_event,
        interactions=interactions,
        graph_name=MANUAL_COMPACT_GRAPH,
    )
    if is_waiting_for_human(run.state):
        runtime.clear_resume_graph(MANUAL_COMPACT_GRAPH)
        runtime.checkpoint_run(run, graph_name=MANUAL_COMPACT_GRAPH)
    return run


RunGraph = Callable[[AgentRuntimeV2, Run, "OnEvent | None", UserInteractionPort], Awaitable[None]]


async def _execute_with_reason_capture(
    runtime: AgentRuntimeV2,
    run: Run,
    *,
    on_event: OnEvent | None,
    interactions: UserInteractionPort,
    run_graph: RunGraph | None = None,
    graph_name: str = "plannable_react",
) -> None:
    """Run the graph and record why it stopped if it stops abnormally.

    The reason is persisted under `InterruptStateKey.CANCEL_REASON` so that
    the next turn's `begin_turn()` can turn unmatched `pending_tool_calls`
    into a truthful synthetic `ToolObservation(status="denied", text=reason)`.
    """
    if run_graph is None:
        run_graph = _run_current_react
    try:
        ensure_plan_state_reminder(runtime)
        ensure_reminder_invalidations(runtime, on_event=on_event)
        await run_graph(runtime, run, on_event, interactions)
    except KeyboardInterrupt:
        run.state.data.setdefault(
            InterruptStateKey.CANCEL_REASON.value,
            "user pressed Ctrl+C before the pending tool call received a result",
        )
        _checkpoint_cancel_reason(runtime, run, graph_name=graph_name)
        raise
    except asyncio.CancelledError:
        run.state.data.setdefault(
            InterruptStateKey.CANCEL_REASON.value,
            "execution was canceled before the pending tool call received a result",
        )
        _checkpoint_cancel_reason(runtime, run, graph_name=graph_name)
        raise
    except RuntimeError as exc:
        if isinstance(exc, StepLimitExceeded):
            run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
                f"reached the max_auto_steps limit ({runtime.max_auto_steps}) "
                "before the run paused, stopped, or completed"
            )
        else:
            run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
                f"runtime error before the pending tool call received a result: {exc}"
            )
        _checkpoint_cancel_reason(runtime, run, graph_name=graph_name)
        raise
    except Exception as exc:
        run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
            f"unexpected error before the pending tool call received a result: {type(exc).__name__}: {exc}"
        )
        _checkpoint_cancel_reason(runtime, run, graph_name=graph_name)
        raise


def _checkpoint_cancel_reason(runtime: AgentRuntimeV2, run: Run, *, graph_name: str = "plannable_react") -> None:
    try:
        runtime.checkpoint_run(run, graph_name=graph_name)
    except Exception:
        # Preserve the original execution failure; this save is best-effort.
        pass


async def _run_current_react(
    runtime: AgentRuntimeV2,
    run: Run,
    on_event: OnEvent | None,
    interactions: UserInteractionPort,
) -> None:
    llm_context, compact_context = runtime.build_context_builders()
    runtime.executor.user_question_callback = interactions.request_user_questions
    graph = build_react_graph(
        runtime.model_router,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
        retry_delays=runtime.retry_delays,
    )

    engine = GraphEngine(
        max_auto_steps=runtime.max_auto_steps,
        tool_reminder_provider=runtime.collect_tool_reminders,
        summary_reminder_provider=runtime.collect_summary_reminders,
        summary_context_provider=lambda: compact_context.build_window(run.history, node_id="compact", run_id=run.id),
        input_boundary=lambda boundary_run, boundary: runtime.steer_inbox.boundary(
            runtime, boundary_run, boundary, on_event=on_event
        ),
    )
    await engine.run(
        graph,
        run,
        on_event=on_event,
        checkpoint=runtime.checkpoint_run if runtime.autosave else None,
    )


async def _run_manual_compact(
    runtime: AgentRuntimeV2,
    run: Run,
    on_event: OnEvent | None,
    interactions: UserInteractionPort,
) -> None:
    _llm_context, compact_context = runtime.build_context_builders()
    graph = build_manual_compact_graph(
        runtime.model_router,
        compact_context=compact_context,
        retry_delays=runtime.retry_delays,
    )
    engine = GraphEngine(
        max_auto_steps=runtime.max_auto_steps,
        summary_reminder_provider=runtime.collect_summary_reminders,
        summary_context_provider=lambda: compact_context.build_window(run.history, node_id="compact", run_id=run.id),
    )
    checkpoint = None
    if runtime.autosave:

        def checkpoint(run: Run) -> None:
            runtime.checkpoint_run(run, graph_name=MANUAL_COMPACT_GRAPH)

    await engine.run(
        graph,
        run,
        on_event=on_event,
        checkpoint=checkpoint,
    )
