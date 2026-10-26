from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import replace
from functools import partial
from typing import Literal

from austere.api.background import SESSION_KINDS, list_background_tasks
from austere.api.config import ClientConfig
from austere.api.errors import (
    AustereConfigurationError,
    AustereExecutionError,
    AusterePersistenceError,
    AustereRunNotFoundError,
    AustereStateError,
)
from austere.api.interactions import ApprovalCallback, CallbackInteractions, QuestionCallback
from austere.api.notices import HostNoticeQueue
from austere.api.results import history_from_run
from austere.api.stream import TurnStream
from austere.api.tools import HostTool, HostToolProvider
from austere.api.turn import TurnExecution, await_cleanup
from austere.api.types import (
    BackgroundKillResult,
    BackgroundTask,
    BackgroundTaskKind,
    ClientStatus,
    HistorySnapshot,
    HostContext,
    ModelInfo,
    ModelSwitchResult,
    ReasoningOptions,
    RecoveryWarning,
    RollbackRecoveryInfo,
    SessionInfo,
    SteerResult,
    TurnResult,
    TurnTrigger,
)
from austere.app.attachments import AttachmentInput
from austere.app.config import resolve_reasoning_display
from austere.app.events import NULL_RUN_EVENT_SINK, RunEventSink
from austere.app.factory import build_headless_runtime_with_selection
from austere.app.model_selection import ModelSelection
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.persistence import RollbackPendingError
from austere.core.runtime import is_plan_active, is_waiting_for_human
from austere.core.tools.implementations.shell import background as shell_background

logger = logging.getLogger(__name__)


async def ask(
    prompt: str,
    *,
    config: ClientConfig | None = None,
    attachments: Sequence[AttachmentInput] | None = None,
    timeout: float | None = None,
    on_approval: ApprovalCallback | None = None,
    on_question: QuestionCallback | None = None,
    tools: Sequence[HostTool] | None = None,
) -> TurnResult:
    # Closing at the end of ask() would cancel background work and timers
    # before their results could ever reach the caller.
    for name in ("background_explore", "reminders"):
        if config is not None and getattr(config, name):
            raise AustereConfigurationError(f"{name} needs a long-lived Client; ask() closes on return")
    async with Client(config, on_approval=on_approval, on_question=on_question, tools=tools) as client:
        return await client.ask(prompt, attachments=attachments, timeout=timeout)


def _host_context(context: Sequence[HostContext] | None) -> tuple[HostContext, ...]:
    if context is None:
        return ()
    if not isinstance(context, Sequence) or isinstance(context, str):
        raise AustereConfigurationError("context must be a sequence of HostContext")
    for item in context:
        if not isinstance(item, HostContext):
            raise AustereConfigurationError("context items must be HostContext")
        if not isinstance(item.label, str) or not item.label.strip():
            raise AustereConfigurationError("HostContext.label must be a non-empty string")
        if not isinstance(item.content, str) or not item.content.strip():
            raise AustereConfigurationError("HostContext.content must be a non-empty string")
        if not isinstance(item.ref, str):
            raise AustereConfigurationError("HostContext.ref must be a string")
    return tuple(context)


class Client:
    def __init__(
        self,
        config: ClientConfig | None = None,
        *,
        on_approval: ApprovalCallback | None = None,
        on_question: QuestionCallback | None = None,
        tools: Sequence[HostTool] | None = None,
    ) -> None:
        self._config = deepcopy(config or ClientConfig())
        # Validated here so a bad declaration fails before any runtime starts;
        # name clashes with first-party/MCP tools surface from start().
        self._host_tools = HostToolProvider(tools) if tools else None
        if self._config.auto_plan:
            self._require_plan_reviewer(on_approval, "auto_plan=True")
        self._interactions = CallbackInteractions(on_approval, on_question, self._config.on_denied)
        self._notices = HostNoticeQueue()
        self._runtime: AgentRuntimeV2 | None = None
        self._session: AgentSession | None = None
        self._active: TurnExecution | None = None
        self._last_result: TurnResult | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._busy = False
        self._closed = False
        self._dirty = False
        self._lifecycle_task: asyncio.Task[None] | None = None
        self._close_requested: asyncio.Event | None = None
        # Runs this Client executed turns in; background shell tasks can only
        # start inside a turn, so these are the owners close() terminates.
        self._turn_run_ids: set[str] = set()
        # set_model awaits client preparation; nothing else may start meanwhile.
        self._switching_model = False

    def _require_plan_reviewer(self, on_approval: ApprovalCallback | None, what: str) -> None:
        # Without a reviewer the headless rule denies exit_plan_mode, so the
        # plan could never be approved; fail before starting such a turn.
        review_required = self._config.approval != "auto" or self._config.review_plans_in_auto
        if on_approval is None and review_required:
            raise AustereConfigurationError(
                f"{what} requires on_approval to review plans (or approval='auto' with review_plans_in_auto=False)"
            )

    @property
    def run_id(self) -> str | None:
        return self._runtime.run.id if self._runtime is not None else None

    async def __aenter__(self) -> Client:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    def _check_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not None and self._loop is not loop:
            raise AustereStateError("A Client belongs to a single asyncio event loop")
        self._loop = loop

    async def start(self) -> None:
        self._check_loop()
        if self._closed:
            raise AustereStateError("A closed Client cannot be restarted")
        if self._busy:
            raise AustereStateError("A Client operation is already active")
        if self._runtime is not None:
            return
        self._busy = True
        ready = asyncio.Event()
        closing = asyncio.Event()
        self._close_requested = closing
        task = asyncio.create_task(self._run_lifecycle(ready, closing))
        self._lifecycle_task = task

        def finished(owner: asyncio.Task[None]) -> None:
            ready.set()
            if not owner.cancelled():
                owner.exception()

        task.add_done_callback(finished)
        try:
            await ready.wait()
            if self._runtime is None or task.done():
                await await_cleanup(task)
                raise AustereStateError("Client closed before startup completed")
        except asyncio.CancelledError:
            if not task.done():
                if ready.is_set():
                    closing.set()
                else:
                    task.cancel()
            try:
                await await_cleanup(task)
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("failed to close canceled SDK startup", exc_info=True)
            raise
        except (RuntimeError, ValueError, OSError) as exc:
            raise AustereConfigurationError(str(exc)) from exc
        finally:
            if task.done() and self._runtime is None:
                self._lifecycle_task = None
                self._close_requested = None
            self._busy = False

    async def close(self) -> None:
        self._check_loop()
        if self._busy or self._switching_model:
            raise AustereStateError("Cannot close while another Client operation is active")
        self._closed = True
        if self._lifecycle_task is not None:
            assert self._close_requested is not None
            self._close_requested.set()
            await await_cleanup(self._lifecycle_task)

    async def _run_lifecycle(self, ready: asyncio.Event, closing: asyncio.Event) -> None:
        # runtime.start/close pair in this owned task, not in whichever task
        # calls the public methods. MCP transports keep their AnyIO cancel
        # scopes in per-server connection tasks, so their failures stay there.
        runtime = None
        failure: BaseException | None = None
        try:
            runtime_config = self._config.to_runtime_config()
            if self._host_tools is not None:
                runtime_config = replace(runtime_config, extra_tool_providers=(self._host_tools,))
            runtime, selection = build_headless_runtime_with_selection(runtime_config)
            await runtime.start(
                approval_callback=self._interactions.request_tool_approval,
                user_question_callback=self._interactions.request_user_questions,
            )
            runtime.register_notice_source(self._notices.notice_source())
            # Wake is pull-based: the session only rings its doorbell; turns
            # start when the host calls wake()/wake_stream().
            session = AgentSession(
                runtime,
                interactions=self._interactions,
                background_wake=True,
                model=runtime.llm_config.get("model_name", ""),
                reasoning=resolve_reasoning_display(runtime.llm_config),
                model_selection=selection,
            )
            session.enable_background_wake()
            self._runtime = runtime
            self._session = session
            ready.set()
            await closing.wait()
        except BaseException as exc:
            failure = exc
            raise
        finally:
            if not self._busy:
                self._closed = True
            try:
                try:
                    if self._active is not None:
                        active = self._active
                        if closing.is_set():
                            active.request_stop("SDK Client closed", finish_reason="client_closed")
                        else:
                            # client_closed means the consumer closed the Client.
                            logger.warning("SDK Client lifecycle ended unexpectedly", exc_info=failure)
                            active.request_stop(
                                "SDK Client lifecycle ended unexpectedly", finish_reason="execution_error"
                            )
                        if active.task is not None:
                            await asyncio.shield(active.task)
                finally:
                    if self._session is not None:
                        self._session.disable_background_wake()
                    if self._turn_run_ids:
                        try:
                            await asyncio.to_thread(
                                shell_background.terminate_tasks_for_runs, tuple(self._turn_run_ids)
                            )
                        except Exception:
                            logger.warning("failed to terminate SDK background shell tasks", exc_info=True)
                    if runtime is not None:
                        if failure is None:
                            await runtime.close()
                        else:
                            try:
                                await runtime.close()
                            except BaseException:
                                logger.warning(
                                    "failed to close SDK runtime after startup or lifecycle failure", exc_info=True
                                )
            finally:
                self._runtime = None
                self._session = None

    def _require_runtime(self, *, idle: bool = False) -> AgentRuntimeV2:
        self._check_loop()
        if self._closed or self._runtime is None:
            raise AustereStateError("Client is not open; use 'async with Client(...)'")
        if self._busy or self._switching_model or (idle and self._active is not None):
            raise AustereStateError("A Client operation is already active")
        return self._runtime

    def _begin(
        self,
        prompt: str | None,
        *,
        plan: bool = False,
        wake: bool = False,
        context: Sequence[HostContext] | None = None,
        attachments: Sequence[AttachmentInput] | None = None,
        timeout: float | None = None,
        events: RunEventSink = NULL_RUN_EVENT_SINK,
    ) -> TurnExecution:
        runtime = self._require_runtime(idle=True)
        host_context = _host_context(context)
        if plan:
            if not (prompt or "").strip():
                raise AustereConfigurationError("a plan turn requires a non-empty task")
            self._require_plan_reviewer(self._interactions.on_approval, "plan=True")
        try:
            runtime.require_recovery_resolved()
        except RollbackPendingError as exc:
            raise AustereStateError(
                "Resolve rollback recovery before another turn: call retry_rollback() or abandon_rollback() "
                "while recovery is pending; call load_run(run_id) if a committed rollback requires reload."
            ) from exc
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise AustereConfigurationError("timeout must be finite and positive")
        bounded_steps = type(runtime.max_auto_steps) is int and runtime.max_auto_steps > 0
        if self._config.on_denied == "continue" and timeout is None and not bounded_steps:
            raise AustereConfigurationError("on_denied='continue' requires timeout or max_steps")
        session = self._session
        assert session is not None
        if wake:
            if not session.has_pending_background_wake():
                raise AustereStateError("No pending notification to wake on; await wait_for_wake() first")
        elif prompt is None and not runtime.can_resume():
            raise AustereStateError("This run cannot resume; send a new message instead")
        session.events = events
        trigger: TurnTrigger
        if wake:
            factory, trigger = session.submit_background_wake, "wake"
        elif prompt is None:
            factory, trigger = session.resume_current, "resume"
        else:
            submit = session.submit_plan if plan else session.submit_message
            factory = partial(submit, prompt, attachments=attachments, context=host_context)
            trigger = "plan" if plan else "message"
        self._interactions.stop_reason = None
        execution = TurnExecution(
            session,
            factory,
            timeout=timeout,
            on_done=self._turn_done,
            decision_reason=lambda: self._interactions.stop_reason,
            trigger=trigger,
        )
        self._active = execution
        self._dirty = True
        self._turn_run_ids.add(runtime.run.id)
        execution.start()
        return execution

    def _turn_done(self) -> None:
        if self._active is not None and self._active.result is not None:
            self._last_result = self._active.result
        self._active = None
        if self._session is not None:
            self._session.events = NULL_RUN_EVENT_SINK
        self._recheck_wake()

    def _recheck_wake(self) -> None:
        # wait_for_wake() may run alongside turns; a notice that found no
        # injection point during a turn becomes wakeable only once idle.
        if self._session is not None:
            self._session.notify_wake()

    async def ask(
        self,
        prompt: str,
        *,
        plan: bool = False,
        context: Sequence[HostContext] | None = None,
        attachments: Sequence[AttachmentInput] | None = None,
        timeout: float | None = None,
    ) -> TurnResult:
        if not isinstance(prompt, str):
            raise AustereConfigurationError("prompt must be a string")
        return await self._begin(prompt, plan=plan, context=context, attachments=attachments, timeout=timeout).wait()

    def stream(
        self,
        prompt: str,
        *,
        plan: bool = False,
        context: Sequence[HostContext] | None = None,
        attachments: Sequence[AttachmentInput] | None = None,
        timeout: float | None = None,
    ) -> TurnStream:
        if not isinstance(prompt, str):
            raise AustereConfigurationError("prompt must be a string")
        return TurnStream(self, prompt, plan=plan, context=context, attachments=attachments, timeout=timeout)

    def resume_stream(self, *, timeout: float | None = None) -> TurnStream:
        return TurnStream(self, None, timeout=timeout)

    async def resume(self, *, timeout: float | None = None) -> TurnResult:
        return await self._begin(None, timeout=timeout).wait()

    def notify(self, source: str, text: str) -> None:
        """Queue an external notification (in-process only; lost when the process exits).

        During a turn it lands at the next injection point without
        interrupting; while idle it makes ``wait_for_wake()`` return. It is
        information for the agent, never a user approval.
        """
        self._check_loop()
        for name, value in (("source", source), ("text", text)):
            if not isinstance(value, str) or not value.strip():
                raise AustereConfigurationError(f"notification {name} must be a non-empty string")
        if self._closed or self._session is None:
            raise AustereStateError("Client is not open; use 'async with Client(...)'")
        self._notices.push(source, text)
        self._session.notify_wake()

    async def wait_for_wake(self) -> None:
        """Return once the Client is idle with a wake-worthy notification pending.

        Does not occupy the single-operation slot and never starts a turn;
        follow it with ``wake()`` or ``wake_stream()``. Raises
        ``AustereStateError`` when the Client is or becomes closed.
        """
        self._check_loop()
        session, closing = self._session, self._close_requested
        if self._closed or session is None or closing is None:
            raise AustereStateError("Client is not open; use 'async with Client(...)'")
        waiter = asyncio.ensure_future(session.wait_for_background_wake())
        closer = asyncio.ensure_future(closing.wait())
        try:
            await asyncio.wait({waiter, closer}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (waiter, closer):
                task.cancel()
            await asyncio.gather(waiter, closer, return_exceptions=True)
        if self._closed or not waiter.done() or waiter.cancelled():
            raise AustereStateError("Client closed while waiting for a wake")
        waiter.result()

    async def wake(self, *, timeout: float | None = None) -> TurnResult:
        """Run a wake turn opened by pending notifications (no user message)."""
        return await self._begin(None, wake=True, timeout=timeout).wait()

    def wake_stream(self, *, timeout: float | None = None) -> TurnStream:
        return TurnStream(self, None, wake=True, timeout=timeout)

    def steer(self, text: str) -> SteerResult:
        """Add text-only instructions to the running turn without starting one.

        ``closed`` / ``no_turn`` mean the text did not enter this turn; send it
        as a new message. Accepted text that the turn ends without injecting
        comes back in ``TurnResult.returned_steers``.
        """
        self._check_loop()
        if not isinstance(text, str) or not text.strip():
            raise AustereConfigurationError("steer text must be a non-empty string")
        if self._closed or self._session is None:
            raise AustereStateError("Client is not open; use 'async with Client(...)'")
        if self._active is None:
            return SteerResult("no_turn")
        acceptance = self._session.accept_steer(text)
        return SteerResult(acceptance.status, acceptance.steer_id)

    def background_tasks(self) -> tuple[BackgroundTask, ...]:
        """Still-running background shell tasks and explorations of the current run.

        A pure peek usable at any time while open, including during a turn; it
        never consumes output or the notification the agent is owed.
        """
        self._check_loop()
        if self._closed or self._runtime is None:
            raise AustereStateError("Client is not open; use 'async with Client(...)'")
        return list_background_tasks(self._runtime)

    async def kill_background_task(self, kind: BackgroundTaskKind, task_id: str) -> BackgroundKillResult:
        """Terminate a background task on the host's behalf, even mid-turn.

        On ``killed`` or ``terminating`` the agent receives a kill notice at the
        next injection point, or through ``wait_for_wake()`` while idle.
        ``terminating`` (explore only) means the end is not confirmed yet: the
        task stays listed and no finished event is emitted until a retry
        returns ``killed``.
        """
        self._check_loop()
        session_kind = SESSION_KINDS.get(kind) if isinstance(kind, str) else None
        if session_kind is None:
            raise AustereConfigurationError("kind must be 'shell' or 'explore'")
        if not isinstance(task_id, str) or not task_id.strip():
            raise AustereConfigurationError("task_id must be a non-empty string")
        session = self._session
        if self._closed or session is None:
            raise AustereStateError("Client is not open; use 'async with Client(...)'")
        result = await session.kill_background_task(session_kind, task_id)
        if result.status == "ok":
            return BackgroundKillResult("terminating" if result.settling else "killed", result.message)
        if result.status == "noop":
            return BackgroundKillResult("already_finished", result.message)
        if result.status == "not_found":
            return BackgroundKillResult("not_found", result.message)
        raise AustereExecutionError(result.message, run_id=self.run_id, code="background_kill_failed")

    def request_stop(self, reason: str = "SDK user requested stop") -> bool:
        self._check_loop()
        return self._active.request_stop(reason) if self._active is not None else False

    async def exit_plan_mode(self) -> bool:
        """Leave plan mode while idle; True if it was active, False if not.

        Leaving is not approving the plan: the agent is told plan mode was
        closed. Raises ``AustereStateError`` during a turn (stop it first) or
        while a rollback recovery is pending.
        """
        self._require_runtime(idle=True)
        session = self._session
        assert session is not None
        result = session.exit_plan_mode()
        if result.status == "blocked":
            raise AustereStateError(f"Cannot leave plan mode now: {result.message}")
        if result.status != "ok":
            return False
        self._dirty = True
        return True

    def _model_selection(self) -> ModelSelection:
        self._check_loop()
        session = self._session
        if self._closed or session is None:
            raise AustereStateError("Client is not open; use 'async with Client(...)'")
        if session.model_selection is None:
            raise AustereConfigurationError("Model switching is unavailable: the starting model is not in the catalog")
        return session.model_selection

    def models(self) -> tuple[ModelInfo, ...]:
        """Switchable models from the settings catalog (built-ins without one)."""
        selection = self._model_selection()
        return tuple(
            ModelInfo(choice.provider, choice.model, choice.model_name, choice == selection.current)
            for choice in selection.candidates()
        )

    def reasoning_options(self, provider: str, model: str) -> ReasoningOptions:
        """Reasoning choices for one candidate; pass one as ``set_model(reasoning=...)``."""
        self._model_selection()
        assert self._session is not None
        view = self._session.reasoning_options_view(provider, model)
        if view.issue or view.model is None:
            detail = f" ({view.error_type})" if view.error_type else ""
            raise AustereConfigurationError(f"No reasoning options for {provider}/{model}: {view.issue}{detail}")
        return ReasoningOptions(
            provider=view.model.provider,
            model=view.model.model,
            options=tuple(view.options),
            selected=view.selected,
            default_reasoning=view.default_reasoning,
            accepts_native=view.accepts_native,
            disabled_reason=view.disabled_reason or "",
        )

    async def set_model(self, provider: str, model: str, reasoning: str = "default") -> ModelSwitchResult:
        """Switch model and/or reasoning while idle; later turns use the new choice.

        Raises ``AustereStateError`` while busy or while the run holds
        resumable work, ``AustereConfigurationError`` for an unknown model or
        option. Preparation rejections return ``status="rejected"`` and leave
        the current model and history unchanged.
        """
        for name, value in (("provider", provider), ("model", model), ("reasoning", reasoning)):
            if not isinstance(value, str) or not value.strip():
                raise AustereConfigurationError(f"{name} must be a non-empty string")
        self._require_runtime(idle=True)
        self._model_selection()
        session = self._session
        assert session is not None
        self._switching_model = True
        try:
            result = await session.set_model(provider, model, reasoning)
        finally:
            self._switching_model = False
            # The session reports no wake while switching, so a notice that
            # arrived meanwhile only becomes wakeable now.
            self._recheck_wake()
        view = result.view
        code = view.code
        if result.status == "blocked" and code == "busy":
            raise AustereStateError("Cannot switch models while a turn is active")
        if result.status == "blocked" and code == "paused":
            raise AustereStateError("The run holds resumable work; resume it or send a message before switching")
        if result.status == "blocked" and code == "unavailable":
            raise AustereConfigurationError("Model switching is unavailable for this configuration")
        if result.status == "error" and code == "config_error":
            detail = f" ({view.error_type})" if view.error_type else ""
            raise AustereConfigurationError(f"{provider}/{model} with reasoning {reasoning!r} is not available{detail}")
        current = session.model_selection
        assert current is not None
        status: Literal["changed", "unchanged", "rejected"]
        if result.status == "ok":
            status = "changed"
        elif result.status == "noop":
            status = "unchanged"
        else:
            status = "rejected"
        return ModelSwitchResult(
            status=status,
            code=code,
            provider=current.current.provider,
            model=current.current.model,
            model_name=current.current.model_name,
            reasoning=session.reasoning,
            warning="cleanup_failed" if code == "cleanup_warning" else "",
        )

    def history(self) -> HistorySnapshot:
        return history_from_run(self._require_runtime(idle=True).run)

    def status(self) -> ClientStatus:
        """Synchronous live state; usable at any time, including during a turn."""
        self._check_loop()
        last = self._last_result
        last_fields = {
            "last_status": last.status if last else None,
            "last_finish_reason": last.finish_reason if last else None,
        }
        runtime = self._runtime
        if self._closed:
            return ClientStatus("closed", **last_fields)
        if runtime is None:
            return ClientStatus("starting" if self._busy else "not_started", **last_fields)
        session = self._session
        selection = session.model_selection if session is not None else None
        common = {
            "run_id": runtime.run.id,
            "plan_mode": is_plan_active(runtime.run.state),
            "can_resume": runtime.can_resume(),
            "provider": selection.current.provider if selection else runtime.model_provider_alias,
            "model": selection.current.model if selection else runtime.llm_config.get("model_name"),
            "reasoning": session.reasoning if session is not None else None,
            **last_fields,
        }
        active = self._active
        if active is not None:
            pending = self._interactions.pending
            return ClientStatus(
                "awaiting_interaction" if pending else "running",
                turn_id=active.id,
                turn_trigger=active.trigger,
                interaction=pending[0] if pending else None,
                interaction_tool_call_id=pending[1] if pending else "",
                **common,
            )
        if self._busy:
            return ClientStatus("starting", **common)
        try:
            runtime.require_recovery_resolved()
        except RollbackPendingError:
            return ClientStatus("recovery_required", **common)
        session = self._session
        wake_pending = session is not None and session.has_pending_background_wake()
        return ClientStatus("idle", wake_pending=wake_pending, **common)

    def _info(self, warnings: tuple[RecoveryWarning, ...] = ()) -> SessionInfo:
        runtime = self._require_runtime()
        recovery = runtime.rollback_recovery()
        if recovery is not None and recovery.pending:
            warnings = tuple(warning for warning in warnings if warning.code != "rollback_pending") + (
                RecoveryWarning(
                    "rollback_pending",
                    f"Rollback to checkpoint {recovery.checkpoint_id} is incomplete; "
                    "call retry_rollback() or abandon_rollback() before continuing.",
                ),
            )
            return SessionInfo(runtime.run.id, "incomplete", False, warnings)
        resumable = runtime.can_resume()
        state = (
            "done"
            if runtime.run.state.done
            else ("waiting" if is_waiting_for_human(runtime.run.state) else "resumable" if resumable else "incomplete")
        )
        return SessionInfo(runtime.run.id, state, resumable, warnings)

    async def save_run(self) -> SessionInfo:
        runtime = self._require_runtime(idle=True)
        try:
            runtime.save_run()
        except Exception as exc:
            raise AusterePersistenceError(str(exc)) from exc
        self._dirty = False
        return self._info()

    async def load_run(self, run_id: str) -> SessionInfo:
        runtime = self._require_runtime(idle=True)
        if run_id == "latest":
            raise AustereStateError("load_run requires an explicit run_id")
        await self._save_before_run_switch(runtime)
        try:
            snapshot = runtime.load_run(run_id)
        except FileNotFoundError as exc:
            raise AustereRunNotFoundError(f"Saved run not found: {run_id}") from exc
        except Exception as exc:
            raise AusterePersistenceError(str(exc)) from exc
        self._dirty = False
        assert self._session is not None
        warnings = tuple(RecoveryWarning(code, text) for code, text in self._session.recovery_warnings(snapshot))
        self._recheck_wake()
        return self._info(warnings)

    async def new_run(self, *, discard_unsaved: bool = False) -> SessionInfo:
        runtime = self._require_runtime(idle=True)
        if not discard_unsaved:
            await self._save_before_run_switch(runtime)
        runtime.clear_history()
        self._dirty = False
        self._recheck_wake()
        return self._info()

    async def _save_before_run_switch(self, runtime: AgentRuntimeV2) -> None:
        if not self._dirty:
            return
        try:
            runtime.require_recovery_resolved()
        except RollbackPendingError:
            # The recovery operation owns the durable original projection.
            # Switching runs must not overwrite it with partial or stale state.
            return
        await self.save_run()

    def rollback_recovery(self) -> RollbackRecoveryInfo | None:
        runtime = self._require_runtime(idle=True)
        try:
            return runtime.rollback_recovery()
        except Exception as exc:
            raise AusterePersistenceError(str(exc)) from exc

    async def retry_rollback(self, *, force: bool = False) -> RollbackRecoveryInfo:
        runtime = self._require_runtime(idle=True)
        previous_run = runtime.run
        try:
            result = runtime.retry_rollback(force=force)
            recovery = result.recovery or runtime.rollback_recovery()
            abandoned = recovery is not None and recovery.phase == "abandoned"
            if result.errors or (not result.applied and not abandoned):
                details = ["Rollback cleanup failed." if abandoned else "Rollback retry failed.", *result.errors]
                details.extend(f"Restored: {path}" for path in result.restored_paths)
                details.extend(f"Warning: {warning}" for warning in result.warnings)
                details.append(
                    "Call retry_rollback() to retry cleanup."
                    if abandoned
                    else "Call retry_rollback() to continue or abandon_rollback() to keep the current files."
                )
                raise AusterePersistenceError("\n".join(details))
            if recovery is None:
                raise AusterePersistenceError("Rollback retry did not return recovery information")
        except AusterePersistenceError:
            raise
        except Exception as exc:
            raise AusterePersistenceError(str(exc)) from exc
        if runtime.run is not previous_run:
            self._dirty = False
        self._recheck_wake()
        return recovery

    async def abandon_rollback(self) -> RollbackRecoveryInfo:
        runtime = self._require_runtime(idle=True)
        try:
            recovery = runtime.abandon_rollback()
        except Exception as exc:
            raise AusterePersistenceError(str(exc)) from exc
        self._dirty = False
        self._recheck_wake()
        return recovery
