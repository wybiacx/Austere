"""Journal 崩溃恢复服务：load 后核对 tool journal 并重放 batch/graph 控制。

入口只有 :func:`build_tool_journal`（装配期）与
:meth:`JournalRecovery.reconcile_after_load`（加载运行的固定步骤之一，
顺序契约见 lifecycle.py）。恢复建议写入 TurnNotices 的恢复信箱，由提醒服务的
通知来源消费；合成观察的元数据来自 shared.pending_tool_metadata。
"""

from __future__ import annotations

import json

from austere.app.runtime.notices import TurnNotices
from austere.app.runtime.reminders import ReminderService, plan_approval_reminder_content
from austere.app.runtime.shared import _approved_file_from_result, pending_tool_metadata, pending_tool_node_id
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.core.context import PendingReminders, RuntimeReminder, inject_reminders
from austere.core.context.history_metadata import HistoryMetadata, plan_internal_metadata
from austere.core.context.history_store import HistoryItemKind
from austere.core.orchestration.engine import store_observation_artifacts
from austere.core.persistence import RunStore, SQLiteRunStore, SQLiteToolInvocationJournal
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.plan import (
    activate_plan_mode,
    deactivate_plan_mode,
    mark_plan_entry_used,
)
from austere.core.runtime.tool_recovery import mark_recovered_stop_after_batch
from austere.core.runtime.turn_state import drop_pending_tool_calls, stop_after_recovery
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation, ToolRecovery
from austere.core.tools.contracts.result import ToolResult, ToolTermination, ToolTerminationKind
from austere.core.tools.flow.journal import (
    NullToolInvocationJournal,
    ToolInvocationJournal,
    ToolInvocationRecord,
    ToolInvocationStatus,
)
from austere.core.tools.flow.policy import PolicyDecision
from austere.core.tools.implementations.plan_mode import ENTER_PLAN_MODE_TOOL, EXIT_PLAN_MODE_TOOL
from austere.core.tools.providers import RiskLevel


def build_tool_journal(run_store: RunStore) -> ToolInvocationJournal:
    if isinstance(run_store, SQLiteRunStore):
        return SQLiteToolInvocationJournal(run_store)
    return NullToolInvocationJournal()


def _record_matches_pending_tool_call(record: ToolInvocationRecord, call: ToolCall) -> bool:
    return (
        record.tool_call_id == call.id
        and record.tool_name == call.name
        and record.arguments == _tool_call_arguments(call)
    )


def _tool_call_arguments(call: ToolCall) -> object:
    try:
        return json.loads(call.arguments or "{}")
    except json.JSONDecodeError:
        return {"_raw": call.arguments}


def _recovered_denial_controls(record: ToolInvocationRecord) -> tuple[bool, bool]:
    if record.continue_batch is not None and record.continue_graph is not None:
        return record.continue_batch, record.continue_graph
    if record.approval is not None and not record.approval.approved:
        return record.approval.continue_batch, record.approval.continue_graph
    if record.policy is not None and record.policy.decision == PolicyDecision.DENY:
        return record.policy.continue_batch, record.policy.continue_graph
    if record.risk == RiskLevel.USER_INPUT and record.result is not None and record.result.status == "denied":
        return False, False
    return False, True


def _pending_calls_after_record(pending: list[ToolCall], record: ToolInvocationRecord) -> list[ToolCall]:
    for index, call in enumerate(pending):
        if call.id == record.tool_call_id:
            return pending[index + 1 :]
    return [call for index, call in enumerate(pending) if index > record.batch_index]


def _recovery_notice_content(
    unknown_records: list[ToolInvocationRecord],
    restored_records: list[ToolInvocationRecord],
) -> str:
    parts = ["This run was restored after an unexpected shutdown."]
    if unknown_records:
        names = ", ".join(sorted({record.tool_name for record in unknown_records}))
        count = len(unknown_records)
        calls = "call has an unknown outcome" if count == 1 else "calls have unknown outcomes"
        parts.append(
            f"{count} tool {calls} ({names}): each may or may not have "
            "executed, so verify the affected state using the available inspection "
            "capabilities before retrying them or building on their results."
        )
    if restored_records:
        count = len(restored_records)
        results = "result was" if count == 1 else "results were"
        parts.append(f"{count} tool {results} restored from the invocation journal and can be trusted.")
    return " ".join(parts)


def _unknown_event_arguments(arguments: dict) -> dict:
    """Minimal identifying args for the durable unknown-after-crash event.

    Returns only the target file or a normalized/truncated command — never the
    large payloads (write ``content``, ``old_string``/``new_string``) that
    already live in the invocation journal. Keeps the persisted event small.
    """
    file_path = arguments.get("file_path")
    if isinstance(file_path, str) and file_path:
        return {"file_path": file_path}
    command = arguments.get("command")
    if isinstance(command, str) and command.strip():
        return {"command": " ".join(command.split())[:80]}
    return {}


class JournalRecovery:
    def __init__(
        self, slot: RunSlot, resources: RuntimeResources, notices: TurnNotices, reminders: ReminderService
    ) -> None:
        self._slot = slot
        self._resources = resources
        self._notices = notices
        self._reminders = reminders

    def reconcile_after_load(self) -> None:
        journal = self._resources.tool_journal or NullToolInvocationJournal()
        unknown_records = journal.mark_unknown_after_crash(self._slot.run.id)
        terminal_records = [
            record
            for record in journal.records_for_run(self._slot.run.id)
            if record.status
            in {
                ToolInvocationStatus.COMPLETED,
                ToolInvocationStatus.FAILED,
                ToolInvocationStatus.DENIED,
                ToolInvocationStatus.CANCELED,
                ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
            }
            and record.result is not None
        ]
        recovered_records = [
            record for record in terminal_records if self._append_journal_observation_if_missing(record)
        ]
        current_pending_records = self._current_pending_recovered_records(recovered_records)
        skipped_call_ids, stop_graph = self._apply_recovered_batch_controls(current_pending_records)
        terminal_call_ids = {record.tool_call_id for record in current_pending_records} | skipped_call_ids
        if terminal_call_ids:
            drop_pending_tool_calls(self._slot.run.state, terminal_call_ids)
        if stop_graph:
            stop_after_recovery(self._slot.run.state)
        for record in unknown_records:
            self._record_unknown_tool_event(record)
        # A repeat load of the same stale snapshot (a crash before the first
        # post-load save, or simply load-quit-load without a turn) finds the
        # records already marked UNKNOWN_AFTER_CRASH: mark_ returns nothing
        # and they arrive through the restored path instead. They still carry
        # an unknown outcome and need the verify-before-retry notice, so fold
        # them back into the unknown set (deduped against the fresh marks).
        unknown_ids = {record.invocation_id for record in unknown_records}
        notice_unknown = list(unknown_records) + [
            record
            for record in recovered_records
            if record.status is ToolInvocationStatus.UNKNOWN_AFTER_CRASH and record.invocation_id not in unknown_ids
        ]
        restored_records = [
            record for record in recovered_records if record.status is not ToolInvocationStatus.UNKNOWN_AFTER_CRASH
        ]
        if notice_unknown or restored_records:
            notice = _recovery_notice_content(notice_unknown, restored_records)
            # Batch closed: inject now so a direct resume (which never passes
            # through begin_turn) still puts the warning in front of the next
            # LLM call. Batch open: remaining same-batch calls execute on a
            # direct resume and their observations must chain to the assistant
            # tool_calls message, so the entry point defers. Stash the notice
            # instead; the recovery notice source delivers it after that batch
            # lands, or at begin_turn if the user redirects first.
            reminder = RuntimeReminder(name="crash_recovery", content=notice)
            if not self._reminders.inject_runtime_reminders(PendingReminders((reminder,))):
                self._notices.stash_recovery(notice)

    def _append_journal_observation_if_missing(self, record: ToolInvocationRecord) -> bool:
        if record.result is None or self._has_tool_observation_for_record(record):
            return False
        observation = ToolObservation(
            tool_call_id=record.tool_call_id,
            tool_name=record.tool_name,
            arguments=record.arguments,
            result=record.result,
            invocation_id=record.invocation_id,
            recovery=ToolRecovery(source="journal", invocation_id=record.invocation_id),
        )
        if record.node_id == "plan_tools":
            metadata = plan_internal_metadata(record.run_id, record.node_id, record.step_id)
        else:
            metadata = HistoryMetadata(
                node_id=record.node_id,
                step_id=record.step_id,
                run_id=record.run_id,
            )
        metadata = metadata.merge(HistoryMetadata(recovered_from_journal=True))
        # Same artifact landing as the engine's node boundary: put + ref swap,
        # plus the landing path's own size-verified rehydration of journal-omitted
        # content-exempt bytes — a recovered image observation must never leave a
        # content-less store copy (or a dangling artifact ref) behind.
        observation = store_observation_artifacts(
            observation, self._slot.run, node_id=record.node_id, step_id=record.step_id
        )
        self._slot.run.history.append_tool_observation(observation, metadata=metadata)
        return True

    def _current_pending_recovered_records(
        self,
        recovered_records: list[ToolInvocationRecord],
    ) -> list[ToolInvocationRecord]:
        persisted_step_ids = {step.id for step in self._slot.run.state.steps}
        pending_node_id = pending_tool_node_id(self._slot.run)
        pending = list(self._slot.run.state.pending_tool_calls)
        failed_batch_step_ids = set()
        # A failed step may have been checkpointed without its observations. Only
        # the trailing failures belong to this pending batch; an intervening LLM
        # step starts a new batch even when it reuses call ids and arguments.
        for step in reversed(self._slot.run.state.steps):
            if step.node_id != pending_node_id or not step.output.error:
                break
            failed_batch_step_ids.add(step.id)
        return [
            record
            for record in recovered_records
            if (record.step_id not in persisted_step_ids or record.step_id in failed_batch_step_ids)
            and record.node_id == pending_node_id
            and any(_record_matches_pending_tool_call(record, call) for call in pending)
        ]

    def _apply_recovered_batch_controls(self, terminal_records: list[ToolInvocationRecord]) -> tuple[set[str], bool]:
        """Replay journal batch/graph controls for terminal records on resume.

        Covers the terminal shapes that stop a batch on the live path: denied
        results (policy/approval/user-question), non-denied results that
        recorded ``continue_batch=False`` (``ToolResult.stop_batch`` on an ok
        or error result, e.g. ``enter_plan_mode``), and canceled records
        (a user/runtime stop mid-batch, whose live path cancels the remaining
        calls without journaling them). Without these, a crash between the
        journal write and the node-boundary autosave would resume the
        remaining same-batch calls that the live path had promised to cancel.
        """

        skipped_call_ids: set[str] = set()
        stop_graph = False
        pending = list(self._slot.run.state.pending_tool_calls)
        pending_call_ids = {call.id for call in pending}
        terminal_call_ids = {record.tool_call_id for record in terminal_records}
        for record in sorted(terminal_records, key=lambda item: (item.node_id, item.batch_index, item.created_at)):
            if record.tool_call_id not in pending_call_ids:
                continue
            if (
                record.status in (ToolInvocationStatus.COMPLETED, ToolInvocationStatus.FAILED)
                and record.continue_batch is False
                and record.result is not None
                and record.result.status != "denied"
            ):
                if record.result.status == "ok":
                    # The enter/exit tools only mutate in-memory state; a crash
                    # between the journal write and the next node-boundary
                    # autosave loses the flag flip while journal and history
                    # keep the successful result. Replay it symmetrically so a
                    # resumed run agrees with what the model was told.
                    # write_plan/update_plan need no replay: their effect is
                    # the on-disk plan file, which survives the crash itself.
                    if record.tool_name == ENTER_PLAN_MODE_TOOL:
                        task = record.arguments.get("task")
                        data = record.result.data
                        # Old successful entries predate this flag. A current
                        # idempotent re-entry must never clear an existing file
                        # pointer or overwrite the original task and actor.
                        entered = data.get("entered", True) if isinstance(data, dict) else True
                        if entered is True and isinstance(task, str) and task.strip():
                            activate_plan_mode(self._slot.run.state, task.strip(), entered_by="agent")
                            mark_plan_entry_used(self._slot.run.state)
                    elif record.tool_name == EXIT_PLAN_MODE_TOOL:
                        deactivate_plan_mode(self._slot.run.state)
                remaining = _pending_calls_after_record(pending, record)
                for call in remaining:
                    if call.id in terminal_call_ids or call.id in skipped_call_ids:
                        continue
                    self._record_batch_stopped_call(
                        call, record.node_id, f"'{record.tool_name}' stopped the tool batch"
                    )
                    skipped_call_ids.add(call.id)
                if record.result.status == "ok" and record.tool_name == EXIT_PLAN_MODE_TOOL:
                    # The live path injects the execution reminder through the
                    # engine's tool-reminder hook; a crash that lost the batch
                    # loses the reminder with it. This branch only runs when
                    # the observation had to be restored from the journal, so
                    # re-injecting here never duplicates a live reminder. The
                    # approved file name travels on the exit result's data —
                    # the in-memory session pointer may not have survived a
                    # same-batch write_plan + exit crash window.
                    # Same reminders the live path produces through the
                    # engine's tool-reminder hook (plan_approval_reminders +
                    # plan_exit_task_reminders), packaged by the same carry
                    # split — plan mode was deactivated just above, so the
                    # task provider generates normally and its dedup makes
                    # the snapshot a no-op when one is still visible.
                    # batch_open=False is explicit: every remaining call was just
                    # closed with a synthesized result above, but the caller
                    # prunes pending_tool_calls only after this replay returns.
                    inject_reminders(
                        self._slot.run.history,
                        PendingReminders(
                            (
                                *plan_approval_reminder_content(_approved_file_from_result(record.result)),
                                *self._reminders.task_reminders(),
                            )
                        ),
                        run_id=self._slot.run.id,
                        batch_open=False,
                        extra=HistoryMetadata(node_id=record.node_id),
                    )
                if record.continue_graph is False:
                    stop_graph = True
                break
            if record.status is ToolInvocationStatus.CANCELED:
                # A canceled record is a user/runtime stop mid-batch: the live
                # path cancels the remaining calls (_cancel_remaining) without
                # journaling them, so replay that as a batch stop. Never
                # stop_graph — a user stop leaves the run resumable, not done.
                reason = ""
                if record.result is not None and record.result.termination is not None:
                    reason = record.result.termination.reason
                reason = reason or "the tool batch was stopped by a user stop"
                remaining = _pending_calls_after_record(pending, record)
                for call in remaining:
                    if call.id in terminal_call_ids or call.id in skipped_call_ids:
                        continue
                    self._record_batch_stopped_call(call, record.node_id, reason)
                    skipped_call_ids.add(call.id)
                break
            if record.status != ToolInvocationStatus.DENIED:
                continue
            if record.result is None or record.result.status != "denied":
                continue
            continue_batch, continue_graph = _recovered_denial_controls(record)
            remaining = _pending_calls_after_record(pending, record)
            remaining_to_run = [
                call for call in remaining if call.id not in terminal_call_ids and call.id not in skipped_call_ids
            ]
            if not continue_batch:
                for call in remaining_to_run:
                    self._record_skipped_after_denial_call(call, record.node_id)
                    skipped_call_ids.add(call.id)
                if not continue_graph:
                    stop_graph = True
                break
            if not continue_graph:
                if remaining_to_run:
                    mark_recovered_stop_after_batch(self._slot.run.state, record.node_id)
                else:
                    stop_graph = True
        return skipped_call_ids, stop_graph

    def _record_skipped_after_denial_call(self, call: ToolCall, node_id: str) -> None:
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
                text="Tool execution skipped because the current tool batch was stopped after denial.",
                termination=ToolTermination(kind=ToolTerminationKind.SKIPPED_AFTER_DENIAL),
            ),
        )
        self._slot.run.history.append_tool_observation(
            observation,
            metadata=pending_tool_metadata(self._slot.run, node_id).merge(HistoryMetadata(recovered_from_journal=True)),
        )

    def _record_batch_stopped_call(self, call: ToolCall, node_id: str, reason: str) -> None:
        """Mirror of ToolNode's live-path cancellation for a recovered batch stop."""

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
        self._slot.run.history.append_tool_observation(
            observation,
            metadata=pending_tool_metadata(self._slot.run, node_id).merge(HistoryMetadata(recovered_from_journal=True)),
        )

    def _has_tool_observation_for_record(self, record: ToolInvocationRecord) -> bool:
        for item in self._slot.run.history.items(kind=HistoryItemKind.TOOL_RESULT):
            metadata = item.metadata
            if metadata.invocation_id == record.invocation_id:
                return True
            if metadata.tool_call_id != record.tool_call_id:
                continue
            if metadata.step_id == record.step_id and metadata.node_id == record.node_id:
                return True
        return False

    def _record_unknown_tool_event(self, record: ToolInvocationRecord) -> None:
        event = Event(
            run_id=self._slot.run.id,
            step_id="",
            node_id=record.node_id,
            kind=EventKind.TOOL_INVOCATION_UNKNOWN,
            payload={
                "name": record.tool_name,
                "tool_call_id": record.tool_call_id,
                "invocation_id": record.invocation_id,
                # Only the minimal identifier (target file / command) — enough for
                # recovery to name which file may be partially written, the single
                # most important audit fact. This event is durable, and the full
                # arguments (write content, replacement strings) already live in
                # the invocation journal; copying them here would bloat the store.
                "arguments": _unknown_event_arguments(record.arguments),
                "risk": record.risk.value if record.risk is not None else "",
                "reason": "tool may have executed, but the result was not persisted before the crash",
            },
        )
        self._slot.run.events.append(event)
