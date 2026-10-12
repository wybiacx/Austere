"""Platform-neutral Agent Session command/query service."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Literal

from austere.app.attachments import AttachmentInput
from austere.app.events import NULL_RUN_EVENT_SINK, RunEventSink
from austere.app.interactions import DENY_USER_INTERACTION_PORT, UserInteractionPort
from austere.app.model_selection import ModelChoice, ModelSelection
from austere.app.output_details import ToolOutputPage, ToolOutputReference, read_output_page
from austere.app.reasoning import only_reasoning_changes
from austere.app.runners import (
    resume_manual_compact_v2,
    resume_react_v2,
    run_manual_compact_v2,
    run_plan_v2,
    run_react_v2,
    run_wake_v2,
)
from austere.app.runtime import MANUAL_COMPACT_GRAPH, REMOVED_PLAN_NODES, AgentRuntimeV2
from austere.app.runtime.assembly import close_llm_client
from austere.app.runtime.model_switch import ModelSwitchRejected, commit_model, prepare_model
from austere.app.views import (
    CheckpointsView,
    ContextStatusView,
    MessagesView,
    ModelRow,
    ModelsView,
    ModelSwitchView,
    ReasoningOptionsView,
    ReplayView,
    ResumeHintView,
    RollbackDraft,
    RunsView,
    StatsView,
    SummaryView,
    TaskPanelRow,
    ToolsView,
    build_checkpoints_view,
    build_context_status_view,
    build_messages_view,
    build_replay_view,
    build_resumable_runs_view,
    build_resume_candidates_view,
    build_resume_hint,
    build_rollback_draft,
    build_runs_view,
    build_stats_view,
    build_summary_view,
    build_task_panel_rows,
    build_tools_view,
)
from austere.core.context.history_metadata import HostContext
from austere.core.llm.errors import request_rejection
from austere.core.persistence import PersistenceError, RunCheckpoint
from austere.core.persistence.rollback_operation import RollbackPendingError, RollbackRecoveryInfo
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.human import is_waiting_for_human
from austere.core.runtime.interrupts import InterruptReason, InterruptStateKey
from austere.core.runtime.rollback import RollbackPreview, RollbackResult
from austere.core.runtime.run import Run
from austere.core.skills import SkillDescriptor, load_skill_body, render_skill_body
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import ApprovalMode, approval_mode_label
from austere.core.tools.implementations.shell import background as shell_background

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StopSignal:
    reason: str = "user requested to stop the current turn"


CommandStatus = Literal["ok", "stopped", "blocked", "not_found", "error", "noop"]


@dataclass(frozen=True)
class SessionCommandResult:
    status: CommandStatus
    message: str = ""
    run: Run | None = None


@dataclass(frozen=True)
class ClearConversationResult(SessionCommandResult):
    notice: str = ""


@dataclass(frozen=True)
class ModelSwitchResult(SessionCommandResult):
    view: ModelSwitchView = field(default_factory=ModelSwitchView)


@dataclass(frozen=True)
class BackgroundKillResult(SessionCommandResult):
    """A user-initiated kill's outcome, plus whether the frontend can stay quiet.

    `notice_expected` answers one question the frontend cannot answer itself:
    is a `BACKGROUND_TASK_KILLED` bubble guaranteed to reach the transcript
    soon? Only then may the keypress go without an echo. It is False whenever
    the notice never reached the mailbox (the run switched mid-kill) or
    nothing will drain it until the user speaks again (--no-auto-wake), so a
    successful kill can never end in silence.

    `settling` marks an "ok" subagent kill whose end is not confirmed yet; the
    task is still running and the kill can be retried.
    """

    notice_expected: bool = False
    settling: bool = False


SteerStatus = Literal["accepted", "closed", "no_turn"]


@dataclass(frozen=True)
class SteerAcceptance:
    """Outcome of ``AgentSession.accept_steer``.

    ``accepted``: queued for the running turn's next safe boundary (a
    ``user_steered`` event with ``steer_id`` follows once it lands).
    ``closed``: a turn is still settling but no longer accepts steer (it is
    closing, or it is a manual compaction) — send the text as a new message.
    ``no_turn``: nothing is running — send the text as a new message.
    """

    status: SteerStatus
    steer_id: str = ""


@dataclass(frozen=True)
class SessionStatus:
    mode: str
    model: str
    reasoning: str
    mcp_enabled: bool
    context_tokens: int
    context_limit_tokens: int
    context_overflow_tokens: int
    tasks: tuple[TaskPanelRow, ...]
    plan_active: bool = False


class AgentSession:
    """Command/query boundary shared by terminal, web, GUI, and headless callers."""

    def __init__(
        self,
        runtime: AgentRuntimeV2,
        *,
        events: RunEventSink = NULL_RUN_EVENT_SINK,
        interactions: UserInteractionPort = DENY_USER_INTERACTION_PORT,
        mode: str = "react-v2",
        model: str = "",
        reasoning: str = "default",
        mcp_enabled: bool = False,
        background_wake: bool = False,
        model_selection: ModelSelection | None = None,
    ):
        self.runtime = runtime
        self.events = events
        self.interactions = interactions
        self.mode = mode
        self.model = model
        self.reasoning = reasoning
        self.mcp_enabled = mcp_enabled
        self.background_wake = background_wake
        self.model_selection = model_selection
        self._model_switching = False
        self._effort_repair: tuple[Run, str, ModelChoice] | None = None
        self._active_task: asyncio.Task[object] | None = None
        self._turn_running = False
        self._active_graph_name = "plannable_react"
        self._stop_requested = False
        self._stop_reason = ""
        # Steer text the last turn ended without injecting (stop, error,
        # approval cancel, completion); the frontend takes it back.
        self._returned_steers: list[str] = []
        # Generic wake doorbell: producers call notify_wake() (from the event
        # loop) to signal "re-check wake conditions". Background-task exits are
        # the first producer; future ones (e.g. subagents) reuse the same bell.
        self._wake_event = asyncio.Event()
        self._background_wake_enabled = False
        self._task_exit_listener: Callable[[shell_background.BackgroundTaskExit], None] | None = None

    def read_tool_output(self, reference: ToolOutputReference, offset: int = 0) -> ToolOutputPage:
        """Read one bounded slice for a human-facing viewer, not model/tool execution.

        Callers perform the blocking read off the UI thread. The run identity is
        checked on both sides because loading a different conversation can race it.
        """
        result = read_output_page(
            self.runtime.tool_output_store,
            self.runtime.run.id,
            reference,
            offset,
            subagent_store=getattr(self.runtime, "subagent_output_store", None),
        )
        if self.runtime.run.id != reference.run_id:
            return ToolOutputPage(error="wrong_run")
        return result

    # Commands

    def request_rejection_view(self, exc: Exception) -> ModelSwitchView:
        rejection = request_rejection(exc)
        return ModelSwitchView(
            code="effort_rejected" if rejection and rejection.parameter else "parameters_rejected",
            operation="effort",
            model=self.model,
            reasoning=self.reasoning,
            effort_repair=self._can_repair_effort(),
        )

    def _can_repair_effort(self) -> bool:
        if self._effort_repair is None or self.model_selection is None or self._stop_requested:
            return False
        run, step_id, choice = self._effort_repair
        state = self.runtime.run.state
        return (
            run is self.runtime.run
            and choice == self.model_selection.current
            and bool(state.steps)
            and state.steps[-1].id == step_id
            and state.current_node == state.steps[-1].node_id
            and state.current_node in {"llm", "compact"}
            and not state.pending_tool_calls
            and self.runtime.can_resume()
        )

    def _model_switch_issue(self, *, effort: bool = False) -> str:
        if self.model_selection is None:
            return "unavailable"
        if self._turn_active():
            return "busy"
        if self.runtime.run.state.pending_tool_calls or (
            self.runtime.can_resume() and not (effort and self._can_repair_effort())
        ):
            return "paused"
        return ""

    def models_view(self, *, effort: bool = False) -> ModelsView:
        issue = self._model_switch_issue(effort=effort)
        if issue:
            return ModelsView(reasoning=self.reasoning, issue=issue)
        selection = self.model_selection
        return ModelsView(
            models=tuple(
                ModelRow(c.provider, c.model, c.model_name, c == selection.current) for c in selection.candidates()
            ),
            reasoning=self.reasoning,
        )

    def reasoning_options_view(self, provider: str, model: str) -> ReasoningOptionsView:
        selection = self.model_selection
        if selection is None:
            return ReasoningOptionsView(issue="unavailable")
        choice = next((c for c in selection.candidates() if (c.provider, c.model) == (provider, model)), None)
        if choice is None:
            return ReasoningOptionsView(issue="config_error")
        try:
            controls = selection.controls(choice)
            default = selection.resolve(choice)
        except Exception as exc:
            return ReasoningOptionsView(issue="config_error", error_type=type(exc).__name__)
        options = ("default", *controls.options)
        selected = selection.option if choice == selection.current else "default"
        source = controls.source
        if selected not in options and controls.accepts_native:
            options = (*options, selected)
            source = "protocol"
        return ReasoningOptionsView(
            model=ModelRow(choice.provider, choice.model, choice.model_name, choice == selection.current),
            options=options,
            selected=selected,
            default_reasoning=default.reasoning,
            accepts_native=controls.accepts_native,
            source=source,
            disabled_reason=controls.disabled_reason,
        )

    def preview_model(self, provider: str, model: str, option: str) -> ModelSwitchView:
        selection = self.model_selection
        if selection is None:
            return ModelSwitchView(code="unavailable")
        choice = next((c for c in selection.candidates() if (c.provider, c.model) == (provider, model)), None)
        if choice is None:
            return ModelSwitchView(code="config_error")
        try:
            resolved = selection.resolve(choice, option)
        except Exception as exc:
            return ModelSwitchView(code="config_error", error_type=type(exc).__name__)
        return ModelSwitchView(
            code="preview", model=choice.model_name, reasoning=resolved.reasoning, provider=choice.provider
        )

    def _model_result(
        self, status: CommandStatus, code: str, *, error_type: str = "", vision_unknown: bool = False
    ) -> ModelSwitchResult:
        return ModelSwitchResult(
            status,
            run=self.runtime.run,
            view=ModelSwitchView(
                code=code,
                model=self.model,
                reasoning=self.reasoning,
                error_type=error_type,
                vision_unknown=vision_unknown,
                provider=self.model_selection.current.provider if self.model_selection else "",
                effort_repair=self._can_repair_effort(),
            ),
        )

    async def set_model(self, provider: str, model: str, option: str = "default") -> ModelSwitchResult:
        current = self.model_selection.current if self.model_selection else None
        same_model = current is not None and (provider, model) == (current.provider, current.model)
        issue = self._model_switch_issue(effort=same_model)
        if issue:
            return self._model_result("blocked", issue)
        selection = self.model_selection
        choice = next((c for c in selection.candidates() if (c.provider, c.model) == (provider, model)), None)
        if choice is None:
            return self._model_result("error", "config_error")
        self._model_switching = True
        try:
            try:
                resolved = selection.resolve(choice, option)
            except Exception as exc:
                return self._model_result("error", "config_error", error_type=type(exc).__name__)
            if self._can_repair_effort() and not only_reasoning_changes(self.runtime.llm_config, resolved.config):
                return self._model_result("blocked", "paused")
            if choice == selection.current and resolved.config == self.runtime.llm_config:
                selection.commit(resolved)
                return self._model_result("noop", "unchanged")
            try:
                prepared = await prepare_model(self.runtime, resolved)
            except ModelSwitchRejected as exc:
                return self._model_result("blocked", exc.code)
            except Exception as exc:
                return self._model_result("error", "prepare_error", error_type=type(exc).__name__)
            old_llm = commit_model(self.runtime, resolved, prepared)
            selection.commit(resolved)
            self.model = choice.model_name
            self.reasoning = resolved.reasoning
            try:
                if selection.reviewer_follows_main and self.runtime._safety_reviewer is not None:
                    await self.runtime._safety_reviewer.close()
                closed = await close_llm_client(old_llm)
                if closed and old_llm is not None:
                    self.runtime._retired_llms.remove(old_llm)
            except asyncio.CancelledError:
                # The commit already happened. Do not report it as a canceled
                # selection or restore a client whose close may have started.
                return self._model_result("ok", "cleanup_warning", vision_unknown=prepared.vision_unknown)
            except Exception as exc:
                return self._model_result(
                    "ok", "cleanup_warning", error_type=type(exc).__name__, vision_unknown=prepared.vision_unknown
                )
            return self._model_result(
                "ok", "changed" if closed else "cleanup_warning", vision_unknown=prepared.vision_unknown
            )
        finally:
            self._model_switching = False

    async def submit_message(
        self,
        text: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        context: Sequence[HostContext] = (),
    ) -> SessionCommandResult:
        return await self._run_turn(
            lambda: run_react_v2(
                self.runtime,
                text,
                on_event=self.events.on_event,
                interactions=self.interactions,
                attachments=attachments,
                context=context,
            )
        )

    def accept_steer(self, text: str) -> SteerAcceptance:
        """Add text-only instructions to the running turn (synchronous).

        Never starts a turn and never blocks: the caller decides what to do
        with ``closed`` / ``no_turn`` (the TUI sends the text as a new
        message). The SDK exposes it as ``Client.steer``.
        """
        if not self._turn_active():
            return SteerAcceptance("no_turn")
        ticket = self.runtime.steer_inbox.accept(text)
        if ticket is None:
            return SteerAcceptance("closed")
        return SteerAcceptance("accepted", ticket.id)

    def take_returned_steers(self) -> tuple[str, ...]:
        """Steer text the last turn ended without injecting, oldest first."""
        returned, self._returned_steers = tuple(self._returned_steers), []
        return returned

    async def submit_plan(
        self,
        task: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        context: Sequence[HostContext] = (),
    ) -> SessionCommandResult:
        return await self._run_turn(
            lambda: run_plan_v2(
                self.runtime,
                task,
                on_event=self.events.on_event,
                interactions=self.interactions,
                attachments=attachments,
                context=context,
            )
        )

    async def submit_skill_prompt(
        self,
        name: str,
        task: str = "",
        *,
        attachments: Sequence[AttachmentInput] | None = None,
    ) -> SessionCommandResult:
        descriptor = self.runtime.skill_registry.get(name)
        if descriptor is None:
            available = ", ".join(d.name for d in self.runtime.skill_registry.descriptors()) or "(none)"
            return SessionCommandResult("not_found", f"unknown skill: {name}. available: {available}")
        try:
            loaded = load_skill_body(descriptor)
        except (OSError, UnicodeDecodeError) as exc:
            return SessionCommandResult("error", f"failed to read skill '{name}': {exc}. Try /skill reload.")
        content = f"[Loaded skill: {name}]\n\n{render_skill_body(loaded)}"
        if task:
            content = f"{content}\n\n{task}"
        return await self.submit_message(content, attachments=attachments)

    # Background wake

    def enable_background_wake(self) -> None:
        """Arm the background-task exit listener (idempotent; called at REPL start).

        Captures the running loop so waiter threads can ring the doorbell via
        call_soon_threadsafe. A no-op when the session was constructed with
        background_wake=False (--no-auto-wake / headless): the listener is
        purely a latency optimization — the reminder channels still deliver
        every completion at the next injection point.
        """
        if not self.background_wake or self._background_wake_enabled:
            return
        loop = asyncio.get_running_loop()

        def _on_task_exit(_exit: shell_background.BackgroundTaskExit) -> None:
            try:
                loop.call_soon_threadsafe(self.notify_wake)
            except RuntimeError:
                # Loop already closed (shutdown). The exit stays in the
                # pending set; nothing is lost, only the doorbell.
                pass

        shell_background.set_task_exit_listener(_on_task_exit)
        self._task_exit_listener = _on_task_exit
        registry = self.runtime.subagent_registry
        if registry is not None:
            # Same doorbell, second producer. Subagent completions fire on
            # the event loop (asyncio task completion path), so no
            # call_soon_threadsafe hop is needed.
            registry.set_completion_listener(lambda _completion: self.notify_wake())
        if self.runtime.reminder_registry is not None:
            self.runtime.reminder_registry.set_listener(self.notify_wake)
        self._background_wake_enabled = True

    def disable_background_wake(self) -> None:
        """Release the process-global exit listener this session installed.

        The listener closes over the session, so leaving it installed keeps a
        closed session and its runtime alive. A listener another session
        installed later is left in place. Subagent and reminder listeners live
        on this session's runtime and go away with it.
        """
        if self._task_exit_listener is not None:
            shell_background.clear_task_exit_listener(self._task_exit_listener)
            self._task_exit_listener = None
        self._background_wake_enabled = False

    def notify_wake(self) -> None:
        """Ring the wake doorbell (event-loop thread). Generic entry point for
        future wake producers beyond background tasks."""
        self._wake_event.set()

    def has_pending_background_wake(self) -> bool:
        if not self.background_wake or self._turn_active():
            return False
        try:
            self.runtime.require_recovery_resolved()
        except RollbackPendingError:
            return False
        return self.runtime.has_pending_wake()

    async def wait_for_background_wake(self) -> None:
        """Return when a wake-worthy background completion is pending.

        Check-first ordering closes the lost-wakeup window between a turn
        finishing (task exits while HumanNode routing lands) and the caller
        starting to wait on the doorbell.
        """
        while True:
            if self.has_pending_background_wake():
                return
            self._wake_event.clear()
            await self._wake_event.wait()

    async def submit_background_wake(self) -> SessionCommandResult:
        if not self.has_pending_background_wake():
            return SessionCommandResult("noop", "no background completion pending.", self.runtime.run)
        return await self._run_turn(
            lambda: run_wake_v2(
                self.runtime,
                on_event=self.events.on_event,
                interactions=self.interactions,
            )
        )

    async def compact(self) -> SessionCommandResult:
        result = await self._run_turn(
            lambda: run_manual_compact_v2(
                self.runtime,
                on_event=self.events.on_event,
                interactions=self.interactions,
            ),
            graph_name=MANUAL_COMPACT_GRAPH,
        )
        if result.status == "ok" and result.run is not None and is_waiting_for_human(result.run.state):
            return SessionCommandResult("ok", "conversation compacted.", result.run)
        return result

    async def resume_current(self) -> SessionCommandResult:
        if issue := self._rollback_recovery_issue():
            return SessionCommandResult("blocked", issue, self.runtime.run)
        if not self.runtime.can_resume():
            return SessionCommandResult("noop", "run is already complete; nothing to resume.", self.runtime.run)
        if self.runtime.is_resume_graph(MANUAL_COMPACT_GRAPH):
            return await self._run_turn(
                lambda: resume_manual_compact_v2(
                    self.runtime,
                    on_event=self.events.on_event,
                    interactions=self.interactions,
                ),
                graph_name=MANUAL_COMPACT_GRAPH,
            )
        return await self._run_turn(
            lambda: resume_react_v2(
                self.runtime,
                on_event=self.events.on_event,
                interactions=self.interactions,
            )
        )

    def _pending_kill_task_ids(self) -> tuple[str, ...]:
        """Kill notices still waiting in the mailbox, newest last.

        Read BEFORE a command that replaces the run: `_reset_turn_notices`
        drops the whole mailbox, so anything listed here is about to lose its
        `Killed by user` bubble.
        """
        return tuple(notice.task_id for notice in self.runtime._user_kill_notices.values())

    @staticmethod
    def _dropped_kill_notice_note(task_ids: Sequence[str]) -> str:
        """User-facing line for kills whose notice died with the old run.

        The frontend stayed quiet at keypress time on the promise of a bubble
        (`BackgroundKillResult.notice_expected`); a run reset breaks that
        promise after the fact, so this is the kill's only surviving record.
        """
        if not task_ids:
            return ""
        listed = ", ".join(f"'{task_id}'" for task_id in task_ids)
        return f"note: the pending kill notice for {listed} went with it — the agent was never told."

    async def load_run(self, run_id: str) -> SessionCommandResult:
        if issue := self._run_replacement_issue():
            return SessionCommandResult("blocked", issue, self.runtime.run)
        dropped = self._pending_kill_task_ids()
        try:
            snapshot = self.runtime.load_latest_run() if run_id == "latest" else self.runtime.load_run(run_id)
        except FileNotFoundError:
            return SessionCommandResult("not_found", f"saved run not found: {run_id}")
        except ValueError as exc:
            return SessionCommandResult("error", str(exc))
        except PersistenceError as exc:
            return SessionCommandResult("error", f"saved run could not be loaded: {exc}")

        self._effort_repair = None
        status = _snapshot_status(self.runtime, snapshot)
        node = snapshot.state.get("current_node") or "-"
        messages = [f"loaded run: {snapshot.run_id} ({status}, node={node})"]
        note = self._dropped_kill_notice_note(dropped)
        if note:
            messages.append(note)
        if run_id == "latest" and self.runtime.latest_run_used_workspace_fallback:
            messages.append("no saved run matched the current workspace; loaded the latest saved run globally.")
        messages.extend(f"warning: {warning}" for warning in self._resume_warnings(snapshot))
        if recovery := self.rollback_recovery():
            if recovery.pending:
                return SessionCommandResult("ok", "\n".join(messages), self.runtime.run)
        if is_waiting_for_human(self.runtime.run.state):
            messages.append("run is waiting for user input; type your next message to continue.")
            return SessionCommandResult("ok", "\n".join(messages), self.runtime.run)
        if self.runtime.can_resume():
            messages.append("run is resumable; use /resume to continue.")
            return SessionCommandResult("ok", "\n".join(messages), self.runtime.run)
        messages.append("run is already complete; nothing to resume.")
        return SessionCommandResult("noop", "\n".join(messages), self.runtime.run)

    def save_run(self) -> SessionCommandResult:
        try:
            snapshot = self.runtime.save_run()
        except RollbackPendingError as exc:
            return SessionCommandResult("blocked", str(exc), self.runtime.run)
        except (PersistenceError, OSError, ValueError) as exc:
            return SessionCommandResult("error", f"run could not be saved: {exc}", self.runtime.run)
        return SessionCommandResult("ok", f"saved run: {snapshot.run_id}", self.runtime.run)

    def clear_conversation(self) -> ClearConversationResult:
        if issue := self._run_replacement_issue():
            return ClearConversationResult("blocked", issue, self.runtime.run)
        dropped = self._pending_kill_task_ids()
        self.runtime.clear_history()
        self._effort_repair = None
        message = "conversation cleared."
        note = self._dropped_kill_notice_note(dropped)
        if note:
            message = f"{message}\n{note}"
        return ClearConversationResult("ok", message, self.runtime.run, notice=note)

    def delete_run(self, run_id: str) -> SessionCommandResult:
        if run_id == "latest":
            return SessionCommandResult("error", "usage: /delete-run <run_id>")
        try:
            self.runtime.delete_saved_run(run_id)
        except ValueError as exc:
            return SessionCommandResult("error", str(exc))
        return SessionCommandResult("ok", f"deleted run: {run_id}", self.runtime.run)

    def prune_done_runs(self) -> SessionCommandResult:
        count = self.runtime.prune_done_runs()
        return SessionCommandResult("ok", f"deleted {count} completed run(s).", self.runtime.run)

    def set_approval_mode(self, mode: ApprovalMode) -> SessionCommandResult:
        self.runtime.policy.approval_mode = mode
        return SessionCommandResult("ok", f"approval mode: {self.approval_mode_label()}", self.runtime.run)

    def exit_plan_mode(self) -> SessionCommandResult:
        """Explicit user exit for persistent plan mode (bare ``/plan``)."""
        if self.plan_mode_active() and (issue := self._run_replacement_issue() or self._rollback_recovery_issue()):
            return SessionCommandResult("blocked", issue, self.runtime.run)
        if self.runtime.exit_plan_mode():
            # The flag flip happens outside any graph run, so no node-boundary
            # autosave will follow; persist the projection now or a reload
            # would resurrect plan mode the user just saw turn off.
            self.runtime.checkpoint_run(self.runtime.run)
            return SessionCommandResult("ok", "plan mode off.", self.runtime.run)
        return SessionCommandResult("noop", "not in plan mode.", self.runtime.run)

    def plan_mode_active(self) -> bool:
        from austere.core.runtime.plan import is_plan_active

        return is_plan_active(self.runtime.run.state)

    def cycle_approval_mode(self) -> ApprovalMode:
        return self.runtime.policy.cycle_approval_mode()

    def should_auto_approve(self, invocation: ToolInvocation) -> bool:
        """Whether the current mode already covers this call.

        The approval panel asks after cycling the mode, to decide whether the
        pending call can go through without another keypress. Frontends must
        not read the policy object themselves — the mode is runtime state, not
        UI state, and a second reader would drift from the one the executor
        actually consults.
        """
        return self.runtime.policy.should_auto_approve(invocation)

    @property
    def auto_approve(self) -> bool:
        """Whether the current mode approves everything (full auto)."""
        return self.runtime.policy.auto_approve

    async def kill_background_task(self, kind: str, task_id: str) -> BackgroundKillResult:
        """User-initiated kill of a background task (bash/shell or subagent).

        Allowed while a turn is active: the kill notice reaches the model
        through the tool-batch channel mid-turn, or begin_turn otherwise.
        """
        try:
            outcome = await self.runtime.kill_background_task(kind, task_id)
        except Exception as exc:
            return BackgroundKillResult("error", f"kill failed: {exc}")
        if outcome.status == "ok":
            # The kill suppressed the task's completion notification forever;
            # an agent idle-waiting on it would deadlock until the next user
            # message. Ring the doorbell so the stashed kill notice opens a
            # wake turn immediately (harmless when wake is disabled).
            self.notify_wake()
        # Auto-wake is what makes the delivery timely, whether the notice
        # goes out through the tool-batch channel of a running turn or a wake
        # turn started by the doorbell above. With it off, the notice waits
        # for a turn the user may never start, so the frontend has to speak.
        notice_expected = outcome.status == "ok" and outcome.notice_stashed and self.background_wake
        return BackgroundKillResult(
            outcome.status,
            outcome.message,
            self.runtime.run,
            notice_expected=notice_expected,
            settling=outcome.settling,
        )

    def request_stop(self, reason: str = "user requested to stop the current turn") -> bool:
        if self._active_task is None or self._active_task.done():
            return False
        self._stop_requested = True
        self._stop_reason = reason or InterruptReason.USER_STOP.value
        self.runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
        self.runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = self._stop_reason
        self._checkpoint_after_stop(graph_name=self._active_graph_name)
        self._active_task.cancel()
        return True

    def rollback(
        self,
        checkpoint_id: str,
        *,
        restore_workspace: bool,
        force: bool = False,
    ) -> SessionCommandResult:
        if issue := self._run_replacement_issue():
            return SessionCommandResult("blocked", issue, self.runtime.run)
        if recovery := self.rollback_recovery():
            if recovery.pending:
                return SessionCommandResult("blocked", self._rollback_pending_message(recovery), self.runtime.run)
        dropped = self._pending_kill_task_ids()
        try:
            preview = self.runtime.preview_rollback(checkpoint_id)
        except FileNotFoundError:
            return SessionCommandResult("not_found", f"checkpoint not found: {checkpoint_id}", self.runtime.run)
        except RollbackPendingError as exc:
            return SessionCommandResult("blocked", str(exc), self.runtime.run)
        except (PersistenceError, OSError, ValueError) as exc:
            return SessionCommandResult("error", f"rollback could not be prepared: {exc}", self.runtime.run)
        if restore_workspace and preview.conflicts and not force:
            # 逐个点名：--force 覆盖的就是这些文件，而选范围时看到的那份预览是
            # 瞬态的，这条消息是用户事后唯一能查到「谁挡住了」的地方。
            conflicts = "\n".join(f"- {change.path}: {change.conflict}" for change in preview.conflicts)
            return SessionCommandResult(
                "blocked",
                f"rollback blocked by conflicts:\n{conflicts}\nRe-run with --force only if overwriting is intended.",
                self.runtime.run,
            )
        try:
            result = self.runtime.rollback(checkpoint_id, restore_workspace=restore_workspace, force=force)
        except RollbackPendingError as exc:
            return SessionCommandResult("blocked", str(exc), self.runtime.run)
        except (PersistenceError, OSError, ValueError) as exc:
            return SessionCommandResult("error", f"rollback could not be prepared: {exc}", self.runtime.run)
        return self._rollback_command_result(result, dropped)

    def rollback_recovery(self) -> RollbackRecoveryInfo | None:
        return self.runtime.rollback_recovery()

    def retry_rollback(self, *, force: bool = False) -> SessionCommandResult:
        if issue := self._run_replacement_issue():
            return SessionCommandResult("blocked", issue, self.runtime.run)
        dropped = self._pending_kill_task_ids()
        try:
            previous = self.rollback_recovery()
            result = self.runtime.retry_rollback(force=force)
        except (PersistenceError, OSError, ValueError) as exc:
            issue = self._rollback_recovery_issue()
            message = "\n".join(part for part in (str(exc), issue) if part)
            return SessionCommandResult("error", message, self.runtime.run)
        response = (
            self._rollback_cleanup_result(result)
            if previous is not None and not previous.pending
            else self._rollback_command_result(result, dropped)
        )
        if response.status == "ok":
            self.notify_wake()
        return response

    def _rollback_cleanup_result(self, result: RollbackResult) -> SessionCommandResult:
        # Terminal retry only repairs cleanup/index work. It does not restore
        # files again, replace the conversation, or discard its current notices.
        recovery = result.recovery
        if result.errors or recovery is None or recovery.pending:
            status = "error"
            lines = ["rollback cleanup failed.", *result.errors]
        elif issue := self._rollback_recovery_issue():
            status = "error"
            lines = [issue]
        else:
            status = "ok"
            lines = [f"rollback cleanup checked; recovery remains {recovery.phase}."]
        lines.extend(f"warning: {warning}" for warning in result.warnings)
        return SessionCommandResult(status, "\n".join(lines), self.runtime.run)

    def abandon_rollback(self) -> SessionCommandResult:
        if issue := self._run_replacement_issue():
            return SessionCommandResult("blocked", issue, self.runtime.run)
        try:
            recovery = self.runtime.abandon_rollback()
        except (PersistenceError, OSError, ValueError) as exc:
            issue = self._rollback_recovery_issue()
            message = "\n".join(part for part in (str(exc), issue) if part)
            return SessionCommandResult("error", message, self.runtime.run)
        self._effort_repair = None
        lines = ["rollback abandoned; files already restored remain changed."]
        lines.extend(f"- restored: {path}" for path in recovery.restored_paths)
        lines.extend(f"- restoration not confirmed: {path}" for path in recovery.pending_paths)
        lines.extend(f"warning: {warning}" for warning in recovery.warnings)
        self.notify_wake()
        return SessionCommandResult("ok", "\n".join(lines), self.runtime.run)

    @staticmethod
    def _rollback_pending_message(recovery: RollbackRecoveryInfo) -> str:
        return (
            f"rollback to checkpoint {recovery.checkpoint_id} is incomplete. "
            "Use /rollback --retry to continue, or /rollback --abandon to keep the current files and abandon it."
        )

    def _rollback_recovery_issue(self) -> str:
        try:
            self.runtime.require_recovery_resolved()
        except RollbackPendingError:
            try:
                recovery = self.rollback_recovery()
            except Exception:
                recovery = None
            if recovery is not None and recovery.pending:
                return self._rollback_pending_message(recovery)
            if recovery is not None and recovery.phase == "committed":
                state = "rollback committed"
            elif recovery is not None and recovery.phase == "abandoned":
                state = "rollback abandonment was saved"
            else:
                state = "rollback outcome is uncertain"
            return f"{state}; reload the current run with /load {self.runtime.run.id} before continuing."
        return ""

    def _rollback_command_result(self, result: RollbackResult, dropped: tuple[str, ...]) -> SessionCommandResult:
        self._effort_repair = None
        if not result.applied:
            lines = ["rollback failed.", *result.errors]
            lines.extend(f"- restored: {path}" for path in result.restored_paths)
            if result.recovery is not None and result.recovery.pending:
                lines.extend(f"- pending: {path}" for path in result.recovery.pending_paths)
                lines.append(self._rollback_pending_message(result.recovery))
            lines.extend(f"warning: {warning}" for warning in result.warnings)
            return SessionCommandResult("error", "\n".join(lines), self.runtime.run)
        if issue := self._rollback_recovery_issue():
            return SessionCommandResult(
                "error", "\n".join([issue, *(f"warning: {warning}" for warning in result.warnings)]), self.runtime.run
            )
        # 对话那一半不发回执：调用方紧接着重打的整份 transcript 就是它的证据。
        # 文件那一半没有这样的证据——两种范围回滚后的 transcript 逐字相同——
        # 所以真的还原了文件时留一行，它是「回滚只精确还原 first-party 写入」
        # 事后唯一可核查的落点。另加 status 说不出的那一句：随旧 run 一起丢掉
        # 的 kill 通知。
        lines = []
        restored = len(result.restored_paths)
        if restored:
            noun = "file operation" if restored == 1 else "file operations"
            lines.append(f"rollback applied: {restored} {noun} restored.")
        note = self._dropped_kill_notice_note(dropped)
        if note:
            lines.append(note)
        lines.extend(f"warning: {warning}" for warning in result.warnings)
        return SessionCommandResult("ok", "\n".join(lines), self.runtime.run)

    # Queries

    @property
    def current_run(self) -> Run:
        """The live run object, replaced on load/resume — read it fresh."""
        return self.runtime.run

    @property
    def landed_user_input_count(self) -> int:
        """How many submitted user messages have entered history so far.

        Frontends compare it across a submit to answer one question: did the
        user's message actually land? A turn that raised before the message
        entered history must not consume the attachments bound to it — even
        if opening the turn already appended other items (canceled tool calls).
        """
        return self.runtime.landed_user_inputs

    def can_resume(self) -> bool:
        """Whether the current run has a resumable paused graph state."""
        return self.runtime.can_resume()

    def latest_turn_checkpoint_id(self) -> str | None:
        """Checkpoint id for ``/rollback --last-turn``; None if there is none.

        Returns the id rather than the record: the id is all a rollback
        target needs, and handing out the persistence record would put a
        store type back into the frontend contract.
        """
        checkpoint = self.runtime.latest_turn_checkpoint()
        return checkpoint.checkpoint_id if checkpoint is not None else None

    def resume_hint(self) -> ResumeHintView:
        """How (or whether) this run can be resumed in a later process."""
        return build_resume_hint(self.runtime)

    def status(self) -> SessionStatus:
        # Deliberately NOT stats_view(): this runs on every idle prompt and on
        # every Shift+Tab (approval-mode cycle), and the full StatsView build
        # is far more work than the three numbers below need.
        context = self.context_status()
        return SessionStatus(
            mode=self.mode,
            model=self.model,
            reasoning=self.reasoning,
            mcp_enabled=self.mcp_enabled,
            plan_active=self.plan_mode_active(),
            context_tokens=context.context_tokens,
            context_limit_tokens=context.compact_at_tokens,
            context_overflow_tokens=context.context_overflow_tokens,
            tasks=self.task_rows(),
        )

    def messages_view(self) -> MessagesView:
        return build_messages_view(self.runtime.history)

    def summary_view(self) -> SummaryView:
        return build_summary_view(self.runtime.history)

    def stats_view(self) -> StatsView:
        return build_stats_view(self.runtime)

    def context_status(self) -> ContextStatusView:
        """Context usage alone — the query the persistent status row polls.

        Separate from `stats_view()` because the toolbar re-reads it on every
        repaint; see `ContextStatusView`.
        """
        return build_context_status_view(self.runtime)

    def tools_view(self) -> ToolsView:
        return build_tools_view(self.runtime)

    def runs_view(self) -> RunsView:
        return build_runs_view(self.runtime)

    def resumable_runs_view(self) -> RunsView:
        return build_resumable_runs_view(self.runtime)

    def resume_candidates_view(self) -> RunsView:
        return build_resume_candidates_view(self.runtime)

    def checkpoints_view(self) -> CheckpointsView:
        return build_checkpoints_view(self.runtime)

    def replay_view(self, run: Run | None = None) -> ReplayView:
        target = run or self.runtime.run
        records = self.runtime.tool_journal.records_for_run(target.id)
        return build_replay_view(target, tool_records=records or None)

    def rollback_preview(self, checkpoint_id: str) -> RollbackPreview:
        return self.runtime.preview_rollback(checkpoint_id)

    def rollback_draft(self, checkpoint: RunCheckpoint) -> RollbackDraft:
        """The user input the rollback would discard; call BEFORE rollback().

        Takes the preview's already-loaded checkpoint instead of an id so the
        snapshot is not read twice.
        """
        return build_rollback_draft(checkpoint, self.runtime.history)

    def task_rows(self) -> tuple[TaskPanelRow, ...]:
        return build_task_panel_rows(self.runtime)

    def approval_mode_label(self) -> str:
        return approval_mode_label(self.runtime.policy.approval_mode)

    def skill_descriptors(self) -> tuple[SkillDescriptor, ...]:
        return tuple(self.runtime.skill_registry.descriptors())

    def reload_skills(self) -> tuple[SkillDescriptor, ...]:
        self.runtime.reload_skills()
        return self.skill_descriptors()

    # Internals

    def _turn_active(self) -> bool:
        return (
            self._model_switching
            or self._turn_running
            or (self._active_task is not None and not self._active_task.done())
        )

    def _run_replacement_issue(self) -> str:
        if self._model_switching:
            return "model selection is being changed"
        if self._turn_active():
            return "a run is already active"
        return ""

    async def _run_turn(self, factory, *, graph_name: str = "plannable_react") -> SessionCommandResult:
        if self._turn_active():
            return SessionCommandResult("blocked", "a run is already active", self.runtime.run)
        if issue := self._rollback_recovery_issue():
            return SessionCommandResult("blocked", issue, self.runtime.run)
        self._stop_requested = False
        self._stop_reason = ""
        self._effort_repair = None
        self._active_graph_name = graph_name
        started = time.monotonic()
        steps_before = len(self.runtime.run.state.steps)
        # Own the whole event/checkpoint lifecycle, including the interval
        # after the graph task is done but before this waiter resumes.
        self._turn_running = True
        if graph_name != MANUAL_COMPACT_GRAPH:
            # Manual compaction has no model loop to continue: it never
            # accepts steer, so a /steer meanwhile becomes the next message.
            self.runtime.steer_inbox.open()
        try:
            # sink 生命周期归 session：reset → 图事件 → TURN_FINISHED → flush，
            # turn 汇总事件落在窗口内（见 RunEventSink 协议注释）。reset 与
            # create_task 在 try 内，与 finally 的 flush 配对——两者之间的
            # 任何异常都不会把 sink 留在"已 reset 未 flush"状态。
            self.events.reset_run_events()
            task = asyncio.create_task(factory())
            self._active_task = task
            run = await task
            if self._stop_requested:
                self._finish_turn("stopped", started, graph_name=graph_name, checkpoint=False)
                # 无 message：停止的用户反馈是 turn done 标记（"✕ stopped · …"），
                # 再打一行只会重复。与正常结束的 "ok" 一样保持静默。
                return SessionCommandResult("stopped", run=run)
            self._finish_turn(self._classify_outcome(run, steps_before), started, graph_name=graph_name)
            return SessionCommandResult("ok", run=run)
        except asyncio.CancelledError:
            if self._stop_requested:
                with suppress(asyncio.CancelledError):
                    await task
                # checkpoint=False：finally 里的 _checkpoint_after_stop 会持久化。
                self._finish_turn("stopped", started, graph_name=graph_name, checkpoint=False)
                return SessionCommandResult("stopped", run=self.runtime.run)
            raise
        except Exception as exc:
            rejection = request_rejection(exc)
            state = self.runtime.run.state
            if (
                rejection is not None
                and not rejection.partial
                and self.model_selection is not None
                and not self._stop_requested
                and not state.pending_tool_calls
                and len(state.steps) > steps_before
                and state.current_node in {"llm", "compact"}
                and state.steps[-1].node_id == state.current_node
            ):
                self._effort_repair = (self.runtime.run, state.steps[-1].id, self.model_selection.current)
            self._finish_turn("error", started, graph_name=graph_name)
            raise
        finally:
            try:
                if self._stop_requested:
                    # The turn is over; clear the in-process stop flag so it never
                    # lingers in live state. Persistence already drops it (see
                    # TRANSIENT_STATE_KEYS), so any checkpoint here is clean.
                    self.runtime.run.state.data.pop(InterruptStateKey.USER_STOP_REQUESTED.value, None)
                    self._checkpoint_after_stop(graph_name=graph_name)
            finally:
                try:
                    self.events.flush_run_events()
                finally:
                    self._returned_steers.extend(ticket.text for ticket in self.runtime.steer_inbox.drain())
                    self._active_task = None
                    self._turn_running = False

    def _classify_outcome(self, run: Run, steps_before: int) -> str:
        # approval-cancel 后还会路由到 human 节点，其 pause step 带
        # outcome="await_human"（不是空），所以"逆序找第一个非空 outcome"
        # 会误判成 ok。审批取消必然终结本 turn，存在性检查即等价于终态。
        if any(step.output.outcome == "approval_canceled" for step in run.state.steps[steps_before:]):
            return "canceled"
        return "ok"

    def _finish_turn(self, outcome: str, started: float, *, graph_name: str, checkpoint: bool = True) -> None:
        run = self.runtime.run
        event = Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={
                "duration_ms": int((time.monotonic() - started) * 1000),
                "outcome": outcome,
            },
        )
        run.events.append(event)
        self.events.on_event(event)
        if not checkpoint:
            return
        # 引擎最后一次 autosave 在 engine.run 内部（RUN_PAUSED/RUN_COMPLETED 处），
        # 此处 append 的事件需要再投影一次才会入库。
        try:
            self.runtime.checkpoint_run(run, graph_name=graph_name)
        except Exception:
            logger.warning("failed to checkpoint run after turn finished", exc_info=True)

    def _checkpoint_after_stop(self, *, graph_name: str) -> None:
        try:
            self.runtime.checkpoint_run(self.runtime.run, graph_name=graph_name)
        except Exception:
            logger.warning("failed to checkpoint run after user stop", exc_info=True)

    def _resume_warnings(self, snapshot) -> list[str]:
        return [message for _, message in self.recovery_warnings(snapshot)]

    def recovery_warnings(self, snapshot) -> list[tuple[str, str]]:
        warnings: list[tuple[str, str]] = []
        if recovery := self.rollback_recovery():
            if recovery.pending:
                warnings.append(("rollback_pending", self._rollback_pending_message(recovery)))
        supported_graphs = {"plannable_react", MANUAL_COMPACT_GRAPH}
        if snapshot.graph.name and snapshot.graph.name not in supported_graphs:
            warnings.append(
                (
                    "unsupported_graph",
                    f"snapshot graph is {snapshot.graph.name!r}; current supported graphs are "
                    f"{', '.join(sorted(supported_graphs))}",
                )
            )
        current_node = snapshot.state.get("current_node")
        if current_node in REMOVED_PLAN_NODES:
            warnings.append(
                (
                    "removed_plan_node",
                    f"snapshot paused inside the removed plan-mode subgraph (node={current_node}); "
                    "it cannot be resumed — send a new message to continue from its history",
                )
            )
        if snapshot.graph.version != 1:
            warnings.append(
                ("graph_version", f"snapshot graph version is {snapshot.graph.version}; current graph version is 1")
            )
        missing_tools = self._missing_pending_tools()
        if missing_tools:
            warnings.append(
                ("missing_tools", f"pending tool call(s) reference unavailable tool(s): {', '.join(missing_tools)}")
            )
        return warnings

    def _missing_pending_tools(self) -> list[str]:
        if not self.runtime.run.state.pending_tool_calls:
            return []
        try:
            definitions = self.runtime.executor.provider.list()
        except AttributeError:
            return ["tool provider unavailable"]
        available = {definition.name for definition in definitions}
        return sorted({call.name for call in self.runtime.run.state.pending_tool_calls if call.name not in available})


def _snapshot_status(runtime: AgentRuntimeV2, snapshot) -> str:
    recovery = runtime.rollback_recovery()
    if recovery is not None and recovery.pending:
        return "incomplete"
    if snapshot.state.get("done"):
        return "done"
    if is_waiting_for_human(runtime.run.state):
        return "waiting"
    return "incomplete"
