"""Turn service: opening turns (user input, idle wake, plan entry, manual compaction).

Every turn opening closes the previous turn's open tool batch, checkpoints,
then injects; the checkpoint precedes every injection so its failure
consumes no notification.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from austere.app.attachments import AttachmentInput, ingest_user_attachments
from austere.app.runtime.notices import TurnNotices
from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.persistence import PersistenceService, input_checkpoint_summary
from austere.app.runtime.reminders import ReminderService
from austere.app.runtime.rollback import RollbackService
from austere.app.runtime.run_keys import MANUAL_COMPACT_GRAPH, clear_resume_graph, is_resume_graph, set_resume_graph
from austere.app.runtime.shared import REMOVED_PLAN_NODES, pending_tool_metadata, pending_tool_node_id
from austere.app.runtime.state import RunSlot
from austere.app.runtime.steer import SteerInbox
from austere.core.context import inject_user_message
from austere.core.context.history_metadata import HostContext
from austere.core.persistence.rollback_operation import RollbackPendingError
from austere.core.runtime.compaction_state import clear_compact_completed, request_force_compact
from austere.core.runtime.event import Event
from austere.core.runtime.human import is_awaiting_human, is_waiting_for_human
from austere.core.runtime.interrupts import clear_user_stop, take_cancel_reason
from austere.core.runtime.plan import activate_plan_mode, clear_plan_entry_used, deactivate_plan_mode, is_plan_active
from austere.core.runtime.run import Run
from austere.core.runtime.tool_recovery import clear_recovered_stop_after_batch
from austere.core.runtime.turn_state import drop_pending_tool_calls, enter_manual_compact, reopen_for_input
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult, ToolTermination, ToolTerminationKind

_DEFAULT_CANCEL_REASON = "interrupted before execution"


class TurnService:
    def __init__(
        self,
        options: RuntimeOptions,
        slot: RunSlot,
        notices: TurnNotices,
        persistence: PersistenceService,
        reminders: ReminderService,
        rollbacks: RollbackService,
    ) -> None:
        self._options = options
        self._slot = slot
        self._notices = notices
        self._persistence = persistence
        self._reminders = reminders
        self._rollbacks = rollbacks
        # One-shot request to compact at the next turn opening.
        self.force_compact = options.force_compact
        # Monotonic count of user messages that entered history. Lives on the
        # runtime (not the run) so load/clear never move it backwards;
        # frontends compare it across a submit to decide whether bound
        # attachments were consumed. History length cannot answer that:
        # opening a turn may append canceled tool observations before the
        # message's ingest fails.
        self.landed_user_inputs = 0
        # In-process steer input for the running react turn; opened and drained
        # by AgentSession around each turn, never persisted.
        self.steer_inbox = SteerInbox()

    def begin(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
        context: Sequence[HostContext] = (),
    ) -> Run:
        self._rollbacks.require_resolved()
        # Plan mode is persistent: ordinary user input does NOT cancel it, so
        # a clarification exchange during planning stays in plan mode. Exit is
        # an approved exit_plan_mode call or an explicit user command.
        slot = self._slot

        def inject() -> None:
            user_message = ingest_user_attachments(user_input, attachments, slot.run.artifacts, context=context)
            inject_user_message(slot.history, user_message, run_id=slot.run.id, host_context=context)
            self.landed_user_inputs += 1
            self._reminders.inject_turn_reminders(on_event=on_event)

        self._open(checkpoint_summary=input_checkpoint_summary(user_input), inject=inject)
        if self.force_compact:
            request_force_compact(slot.run.state)
            self.force_compact = False
        return slot.run

    def begin_wake(self, *, on_event: Callable[[Event], None] | None = None) -> Run | None:
        """Start a turn with no user message, opened by pending notices.

        The wake mechanism only creates an injection opportunity: it asks the
        notice-source registry whether any wake-capable source has something
        pending, then runs the same turn-opening pass as :meth:`begin`. Returns
        None — leaving run state untouched — when nothing is pending (already
        delivered elsewhere), so a stale doorbell never produces an empty turn
        whose history would end without a user-role message. For the same
        reason a wake-capable source whose peek fails raises out of here
        instead of being skipped: the turn would otherwise run the model on
        no new message, and the still-pending notice would re-wake into
        another empty turn.

        Peek → checkpoint → append → mark: the checkpoint write can fail (real
        store I/O, no internal catch) before anything is injected, and marks
        run only once the notice is in history, so a failure keeps every
        notification deliverable by a later channel. The whole sequence is
        synchronous (no await), and nothing else injects while no turn is
        active, so peek/mark cannot race.
        """
        self._rollbacks.require_resolved()
        if not self._reminders.has_pending_wake():
            return None
        self._open(
            checkpoint_summary="[background completion wake]",
            inject=lambda: self._reminders.inject_turn_reminders(on_event=on_event, wake=True),
        )
        return self._slot.run

    def _open(self, *, checkpoint_summary: str, inject: Callable[[], None]) -> None:
        state = self._slot.run.state
        self.cancel_pending_before_input()
        # The gate's no-progress flag is scoped to one uninterrupted pass:
        # new input adds fresh compactable material, so "the last
        # compaction could not shrink the context" no longer follows.
        clear_compact_completed(state)
        awaiting_human = is_awaiting_human(state)
        clear_resume_graph(state)
        self._persistence.create_run_checkpoint(kind="turn_start", summary=checkpoint_summary)
        inject()
        reopen_for_input(state, awaiting_human=awaiting_human)

    def begin_plan(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
        context: Sequence[HostContext] = (),
    ) -> Run:
        """User-initiated plan-mode entry: flip the flag, then an ordinary turn.

        The user message is plain history; the normal begin-turn reminder
        projects the plan state without replacing the resident prompt.
        """
        if self._options.prompt_profile == "explorer":
            raise ValueError("explorer runtimes cannot enter plan mode")
        activate_plan_mode(self._slot.run.state, user_input, entered_by="user")
        return self.begin(user_input, attachments=attachments, on_event=on_event, context=context)

    def exit_plan(self) -> bool:
        """Explicit user exit (bare plan command). Returns False when not active."""
        state = self._slot.run.state
        if not is_plan_active(state):
            return False
        deactivate_plan_mode(state)
        self._reminders.ensure_plan_state_reminder()
        return True

    def begin_manual_compact(self) -> Run:
        self._rollbacks.require_resolved()
        self.manual_compact_input_boundary()
        state = self._slot.run.state
        enter_manual_compact(state)
        set_resume_graph(state, MANUAL_COMPACT_GRAPH)
        return self._slot.run

    def manual_compact_input_boundary(self) -> None:
        # Manual compaction is also a user input boundary: pending tool calls
        # must not survive the summary and then run on resume.
        self.cancel_pending_before_input("manual /compact requested before pending tool execution completed")
        clear_compact_completed(self._slot.run.state)
        self.force_compact = False

    def cancel_pending_before_input(self, default_reason: str = _DEFAULT_CANCEL_REASON) -> str | None:
        # If a previous turn left unmatched tool_calls in pending state (e.g.
        # max_auto_steps hit while current_node="tools", or the user pressed Ctrl+C
        # right after the LLM emitted tool_calls), the assistant message with
        # tool_calls is already in history but has no matching tool result.
        # OpenAI-shaped chat APIs reject that. Synthesize a denied
        # ToolObservation for each unmatched call with the real reason so the
        # history stays legal and the model can see why its plan was cut off.
        run = self._slot.run
        pending = list(run.state.pending_tool_calls)
        clear_user_stop(run.state)
        # New user input resets the per-turn agent plan-entry limit.
        clear_plan_entry_used(run.state)
        reason = take_cancel_reason(run.state)
        if reason or pending:
            # Delivered by the interrupt notice source at the next turn
            # opening. A recorded reason without pending calls is a stop
            # mid-text; it still deserves the explanation.
            self._notices.stash_interrupt(reason or default_reason, len(pending))
        if pending:
            self._record_canceled_tool_calls(pending, reason or default_reason, pending_tool_node_id(run))
            drop_pending_tool_calls(run.state)
            clear_recovered_stop_after_batch(run.state)
        return reason

    def _record_canceled_tool_calls(self, calls: list[ToolCall], reason: str, node_id: str) -> None:
        run = self._slot.run
        for call in calls:
            try:
                arguments = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {"_raw": call.arguments}
            observation = ToolObservation(
                tool_call_id=call.id,
                tool_name=call.name,
                arguments=arguments,
                result=ToolResult(
                    status="denied",
                    text=f"Tool execution was canceled: {reason}",
                    termination=ToolTermination(
                        kind=ToolTerminationKind.CANCELED,
                        reason=reason,
                        canceled_by="runtime",
                    ),
                ),
            )
            run.history.append_tool_observation(observation, metadata=pending_tool_metadata(run, node_id))

    def can_resume(self) -> bool:
        try:
            self._rollbacks.require_resolved()
        except RollbackPendingError:
            return False
        state = self._slot.run.state
        return (
            not state.done
            and state.current_node is not None
            and state.current_node not in REMOVED_PLAN_NODES
            and not is_waiting_for_human(state)
        )

    def is_resume_graph(self, graph_name: str) -> bool:
        return is_resume_graph(self._slot.run.state, graph_name)

    def clear_resume_graph(self, graph_name: str | None = None) -> None:
        clear_resume_graph(self._slot.run.state, graph_name)
