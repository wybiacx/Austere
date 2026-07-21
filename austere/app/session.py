"""Platform-neutral Agent Session command/query service."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

from austere.app.attachments import AttachmentInput
from austere.app.events import NULL_RUN_EVENT_SINK, RunEventSink
from austere.app.interactions import DENY_USER_INTERACTION_PORT, UserInteractionPort
from austere.app.runners import (
    resume_manual_compact_v2,
    resume_react_v2,
    run_manual_compact_v2,
    run_plan_v2,
    run_react_v2,
)
from austere.app.runtime import MANUAL_COMPACT_GRAPH, REMOVED_PLAN_NODES, AgentRuntimeV2
from austere.app.views import (
    CheckpointsView,
    MessagesView,
    ReplayView,
    RunsView,
    StatsView,
    SummaryView,
    TaskPanelRow,
    ToolsView,
    build_checkpoints_view,
    build_messages_view,
    build_replay_view,
    build_resumable_runs_view,
    build_resume_candidates_view,
    build_runs_view,
    build_stats_view,
    build_summary_view,
    build_task_panel_view,
    build_tools_view,
)
from austere.core.persistence import PersistenceError
from austere.core.runtime.human import is_waiting_for_human
from austere.core.runtime.interrupts import InterruptReason, InterruptStateKey
from austere.core.runtime.rollback import RollbackPreview
from austere.core.runtime.run import Run
from austere.core.skills import SkillDescriptor, load_skill_body, render_skill_body
from austere.core.tools.flow.policy import ApprovalMode, approval_mode_label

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
class SessionStatus:
    mode: str
    model: str
    reasoning: str
    mcp_enabled: bool
    approval_mode: ApprovalMode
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
    ):
        self.runtime = runtime
        self.events = events
        self.interactions = interactions
        self.mode = mode
        self.model = model
        self.reasoning = reasoning
        self.mcp_enabled = mcp_enabled
        self._active_task: asyncio.Task[object] | None = None
        self._stop_requested = False
        self._stop_reason = ""

    # Commands

    async def submit_message(
        self,
        text: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
    ) -> SessionCommandResult:
        return await self._run_turn(
            lambda: run_react_v2(
                self.runtime,
                text,
                events=self.events,
                interactions=self.interactions,
                attachments=attachments,
            )
        )

    async def submit_plan(
        self,
        task: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
    ) -> SessionCommandResult:
        return await self._run_turn(
            lambda: run_plan_v2(
                self.runtime,
                task,
                events=self.events,
                interactions=self.interactions,
                attachments=attachments,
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

    async def compact(self) -> SessionCommandResult:
        result = await self._run_turn(
            lambda: run_manual_compact_v2(
                self.runtime,
                events=self.events,
                interactions=self.interactions,
            )
        )
        if result.status == "ok" and result.run is not None and is_waiting_for_human(result.run.state):
            return SessionCommandResult("ok", "conversation compacted.", result.run)
        return result

    async def resume_current(self) -> SessionCommandResult:
        if not self.runtime.can_resume():
            return SessionCommandResult("noop", "run is already complete; nothing to resume.", self.runtime.run)
        if self.runtime.is_resume_graph(MANUAL_COMPACT_GRAPH):
            return await self._run_turn(
                lambda: resume_manual_compact_v2(
                    self.runtime,
                    events=self.events,
                    interactions=self.interactions,
                )
            )
        return await self._run_turn(
            lambda: resume_react_v2(
                self.runtime,
                events=self.events,
                interactions=self.interactions,
            )
        )

    async def load_run(self, run_id: str) -> SessionCommandResult:
        try:
            snapshot = self.runtime.load_latest_run() if run_id == "latest" else self.runtime.load_run(run_id)
        except FileNotFoundError:
            return SessionCommandResult("not_found", f"saved run not found: {run_id}")
        except ValueError as exc:
            return SessionCommandResult("error", str(exc))
        except PersistenceError as exc:
            return SessionCommandResult("error", f"saved run could not be loaded: {exc}")

        status = _snapshot_status(self.runtime, snapshot)
        node = snapshot.state.get("current_node") or "-"
        messages = [f"loaded run: {snapshot.run_id} ({status}, node={node})"]
        if run_id == "latest" and self.runtime.latest_run_used_workspace_fallback:
            messages.append("no saved run matched the current workspace; loaded the latest saved run globally.")
        messages.extend(f"warning: {warning}" for warning in self._resume_warnings(snapshot))
        if is_waiting_for_human(self.runtime.run.state):
            messages.append("run is waiting for user input; type your next message to continue.")
            return SessionCommandResult("ok", "\n".join(messages), self.runtime.run)
        if self.runtime.can_resume():
            messages.append("run is resumable; use /resume to continue.")
            return SessionCommandResult("ok", "\n".join(messages), self.runtime.run)
        messages.append("run is already complete; nothing to resume.")
        return SessionCommandResult("noop", "\n".join(messages), self.runtime.run)

    def save_run(self) -> SessionCommandResult:
        snapshot = self.runtime.save_run()
        return SessionCommandResult("ok", f"saved run: {snapshot.run_id}", self.runtime.run)

    def clear_conversation(self) -> SessionCommandResult:
        self.runtime.clear_history()
        return SessionCommandResult("ok", "conversation cleared.", self.runtime.run)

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

    def request_stop(self, reason: str = "user requested to stop the current turn") -> bool:
        if self._active_task is None or self._active_task.done():
            return False
        self._stop_requested = True
        self._stop_reason = reason or InterruptReason.USER_STOP.value
        self.runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
        self.runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = self._stop_reason
        self._checkpoint_after_stop()
        self._active_task.cancel()
        return True

    def rollback(
        self,
        checkpoint_id: str,
        *,
        restore_workspace: bool,
        force: bool = False,
    ) -> SessionCommandResult:
        try:
            preview = self.runtime.preview_rollback(checkpoint_id)
        except FileNotFoundError:
            return SessionCommandResult("not_found", f"checkpoint not found: {checkpoint_id}", self.runtime.run)
        if restore_workspace and preview.conflicts and not force:
            return SessionCommandResult(
                "blocked",
                "rollback blocked by conflicts. Re-run with --force only if overwriting is intended.",
                self.runtime.run,
            )
        result = self.runtime.rollback(checkpoint_id, restore_workspace=restore_workspace, force=force)
        if not result.applied:
            details = "\n".join(result.errors)
            message = "rollback failed." if not details else f"rollback failed.\n{details}"
            return SessionCommandResult("error", message, self.runtime.run)
        if restore_workspace:
            message = f"rollback applied: {len(result.restored_paths)} file operation(s) restored."
        else:
            message = "rollback applied: conversation restored; workspace files unchanged."
        return SessionCommandResult("ok", message, self.runtime.run)

    # Queries

    def status(self) -> SessionStatus:
        stats = self.stats_view()
        return SessionStatus(
            mode=self.mode,
            model=self.model,
            reasoning=self.reasoning,
            mcp_enabled=self.mcp_enabled,
            approval_mode=self.runtime.policy.approval_mode,
            plan_active=self.plan_mode_active(),
            context_tokens=stats.context_tokens,
            context_limit_tokens=stats.compact_at_tokens,
            context_overflow_tokens=stats.context_overflow_tokens,
            tasks=self.task_rows(),
        )

    def messages_view(self) -> MessagesView:
        return build_messages_view(self.runtime.history)

    def summary_view(self) -> SummaryView:
        return build_summary_view(self.runtime.history)

    def stats_view(self) -> StatsView:
        return build_stats_view(self.runtime)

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

    def task_rows(self) -> tuple[TaskPanelRow, ...]:
        return build_task_panel_view(self.runtime).rows

    def approval_mode_label(self) -> str:
        return approval_mode_label(self.runtime.policy.approval_mode)

    def skill_descriptors(self) -> tuple[SkillDescriptor, ...]:
        return tuple(self.runtime.skill_registry.descriptors())

    def reload_skills(self) -> tuple[SkillDescriptor, ...]:
        self.runtime.reload_skills()
        return self.skill_descriptors()

    # Internals

    async def _run_turn(self, factory) -> SessionCommandResult:
        if self._active_task is not None and not self._active_task.done():
            return SessionCommandResult("blocked", "a run is already active", self.runtime.run)
        self._stop_requested = False
        self._stop_reason = ""
        task = asyncio.create_task(factory())
        self._active_task = task
        try:
            run = await task
            if self._stop_requested:
                return SessionCommandResult("stopped", "stopped current turn.", run)
            return SessionCommandResult("ok", run=run)
        except asyncio.CancelledError:
            if self._stop_requested:
                with suppress(asyncio.CancelledError):
                    await task
                return SessionCommandResult("stopped", "stopped current turn.", self.runtime.run)
            raise
        finally:
            if self._stop_requested:
                # The turn is over; clear the in-process stop flag so it never
                # lingers in live state. Persistence already drops it (see
                # TRANSIENT_STATE_KEYS), so any checkpoint here is clean.
                self.runtime.run.state.data.pop(InterruptStateKey.USER_STOP_REQUESTED.value, None)
                self._checkpoint_after_stop()
            self._active_task = None

    def _checkpoint_after_stop(self) -> None:
        try:
            self.runtime.checkpoint_run(self.runtime.run)
        except Exception:
            logger.warning("failed to checkpoint run after user stop", exc_info=True)

    def _resume_warnings(self, snapshot) -> list[str]:
        warnings: list[str] = []
        supported_graphs = {"plannable_react", MANUAL_COMPACT_GRAPH}
        if snapshot.graph.name and snapshot.graph.name not in supported_graphs:
            warnings.append(
                f"snapshot graph is {snapshot.graph.name!r}; current supported graphs are "
                f"{', '.join(sorted(supported_graphs))}"
            )
        current_node = snapshot.state.get("current_node")
        if current_node in REMOVED_PLAN_NODES:
            warnings.append(
                f"snapshot paused inside the removed plan-mode subgraph (node={current_node}); "
                "it cannot be resumed — send a new message to continue from its history"
            )
        if snapshot.graph.version != 1:
            warnings.append(f"snapshot graph version is {snapshot.graph.version}; current graph version is 1")
        missing_tools = self._missing_pending_tools()
        if missing_tools:
            warnings.append(f"pending tool call(s) reference unavailable tool(s): {', '.join(missing_tools)}")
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
    if snapshot.state.get("done"):
        return "done"
    if is_waiting_for_human(runtime.run.state):
        return "waiting"
    return "incomplete"
