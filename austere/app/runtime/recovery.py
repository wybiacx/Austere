"""Journal 崩溃恢复簇：load 后核对 tool journal 并重放 batch/graph 控制。

入口只有两个：:func:`build_tool_journal`（装配期）与
:func:`reconcile_tool_journal_after_load`（``load_run`` 的固定步骤之一，
顺序契约见 core.py 的编排注释）。其余均为模块私有 helper。写入
``rt._recovery_notice`` 信箱由 reminders 簇消费；B′ 合成观察 helper
（``rt._pending_tool_node_id`` / ``rt._pending_tool_metadata``）留在
runtime 实例上，经属性查找调用。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from austere.app.runtime.reminders import plan_approval_reminder_content, task_reminders
from austere.app.runtime.shared import _approved_file_from_result
from austere.core.artifacts import Artifact
from austere.core.context import (
    RuntimeReminder,
    append_split_reminders,
    runtime_reminder_message,
)
from austere.core.context.history_metadata import HistoryMetadata, plan_internal_metadata
from austere.core.context.history_store import HistoryItemKind
from austere.core.orchestration.engine import store_observation_artifacts
from austere.core.persistence import SQLiteRunStore, SQLiteToolInvocationJournal
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.plan import (
    activate_plan_mode,
    deactivate_plan_mode,
    mark_plan_entry_used,
)
from austere.core.runtime.tool_recovery import RECOVERED_TOOL_STOP_AFTER_BATCH_KEY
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

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2


def build_tool_journal(rt: AgentRuntimeV2) -> ToolInvocationJournal:
    if isinstance(rt.run_store, SQLiteRunStore):
        return SQLiteToolInvocationJournal(rt.run_store)
    return NullToolInvocationJournal()


def reconcile_tool_journal_after_load(rt: AgentRuntimeV2) -> None:
    journal = rt.tool_journal or NullToolInvocationJournal()
    unknown_records = journal.mark_unknown_after_crash(rt.run.id)
    terminal_records = [
        record
        for record in journal.records_for_run(rt.run.id)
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
    recovered_records = [record for record in terminal_records if _append_journal_observation_if_missing(rt, record)]
    current_pending_records = _current_pending_recovered_records(rt, recovered_records)
    skipped_call_ids, stop_graph = _apply_recovered_batch_controls(rt, current_pending_records)
    terminal_call_ids = {record.tool_call_id for record in current_pending_records} | skipped_call_ids
    if terminal_call_ids:
        rt.run.state.pending_tool_calls = [
            call for call in rt.run.state.pending_tool_calls if call.id not in terminal_call_ids
        ]
    if stop_graph:
        rt.run.state.pending_tool_calls = []
        rt.run.state.current_node = None
        rt.run.state.done = True
    for record in unknown_records:
        _record_unknown_tool_event(rt, record)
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
        if rt.run.state.pending_tool_calls:
            # Remaining same-batch calls execute on a direct resume and
            # their observations must chain to the assistant tool_calls
            # message — a user-role reminder cannot legally sit in
            # between. Stash it instead: the engine's tool-reminder
            # channel appends it after that batch lands
            # (recovery_tool_reminders), or begin_turn drains it if the
            # user redirects with a new message first.
            rt._recovery_notice = notice
        else:
            # Batch closed: append now so a direct resume (which never
            # passes through begin_turn) still puts the warning in front
            # of the next LLM call.
            rt.run.history.append_message(
                runtime_reminder_message([RuntimeReminder(name="crash_recovery", content=notice)]),
                metadata=HistoryMetadata(run_id=rt.run.id, runtime_reminder=True),
            )


def _append_journal_observation_if_missing(rt: AgentRuntimeV2, record: ToolInvocationRecord) -> bool:
    if record.result is None or _has_tool_observation_for_record(rt, record):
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
    # Same artifact landing as the engine's node boundary: without the put +
    # ref swap, a recovered image observation would project an ImageBlock
    # whose artifact resolves to nothing, and every following LLM request
    # would degrade it. Journal artifacts carry no exempt-source bytes, so
    # rehydrate them ONCE here before the put — never leave a content-less
    # store copy behind for send-time local_path re-reads.
    observation = _rehydrate_recovered_artifacts(observation)
    observation = store_observation_artifacts(observation, rt.run, node_id=record.node_id, step_id=record.step_id)
    rt.run.history.append_tool_observation(observation, metadata=metadata)
    return True


def _rehydrate_recovered_artifacts(observation: ToolObservation) -> ToolObservation:
    """Read journal-omitted artifact bytes back from ``local_path``, once.

    The journal deliberately stores no copy of exempt-source bytes (codec's
    ``_CONTENT_EXEMPT_ARTIFACT_SOURCES``); without this step the store would
    keep a content-less artifact forever and every LLM request would re-read
    the CURRENT file — silently shipping new pixels under an observation whose
    text still describes the original read. Verify against the recorded size:
    a matching file rehydrates the store copy; a changed, missing, or
    unreadable file drops the ``local_path`` fallback instead, so send-time
    materialization degrades that image to an honest ``[image unavailable]``
    marker rather than a mismatched payload.
    """
    artifacts = observation.result.artifacts
    if not any(_needs_rehydration(artifact) for artifact in artifacts):
        return observation
    rehydrated = [_rehydrate_artifact(artifact) if _needs_rehydration(artifact) else artifact for artifact in artifacts]
    return replace(observation, result=replace(observation.result, artifacts=rehydrated))


def _needs_rehydration(artifact) -> bool:
    return (
        isinstance(artifact, Artifact)
        and artifact.content is None
        and isinstance(artifact.metadata.get("local_path"), str)
    )


def _rehydrate_artifact(artifact: Artifact) -> Artifact:
    expected = artifact.metadata.get("size_bytes")
    if isinstance(expected, int):
        path = Path(artifact.metadata["local_path"]).expanduser()
        try:
            # Stat before read: a size mismatch must not cost reading an
            # arbitrarily large replacement file into memory.
            if path.stat().st_size == expected:
                content = path.read_bytes()
                if len(content) == expected:
                    return replace(artifact, content=content)
        except OSError:
            pass
    metadata = {key: value for key, value in artifact.metadata.items() if key != "local_path"}
    return replace(artifact, metadata=metadata)


def _current_pending_recovered_records(
    rt: AgentRuntimeV2,
    recovered_records: list[ToolInvocationRecord],
) -> list[ToolInvocationRecord]:
    persisted_step_ids = {step.id for step in rt.run.state.steps}
    pending_node_id = rt._pending_tool_node_id()
    pending = list(rt.run.state.pending_tool_calls)
    return [
        record
        for record in recovered_records
        if record.step_id not in persisted_step_ids
        and record.node_id == pending_node_id
        and any(_record_matches_pending_tool_call(record, call) for call in pending)
    ]


def _record_matches_pending_tool_call(record: ToolInvocationRecord, call: ToolCall) -> bool:
    return (
        record.tool_call_id == call.id
        and record.tool_name == call.name
        and record.arguments == _tool_call_arguments(call)
    )


def _tool_call_arguments(call: ToolCall) -> dict:
    try:
        return json.loads(call.arguments or "{}")
    except json.JSONDecodeError:
        return {"_raw": call.arguments}


def _apply_recovered_batch_controls(
    rt: AgentRuntimeV2, terminal_records: list[ToolInvocationRecord]
) -> tuple[set[str], bool]:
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
    pending = list(rt.run.state.pending_tool_calls)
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
                    if isinstance(task, str) and task.strip():
                        activate_plan_mode(rt.run.state, task.strip(), entered_by="agent")
                        mark_plan_entry_used(rt.run.state)
                elif record.tool_name == EXIT_PLAN_MODE_TOOL:
                    deactivate_plan_mode(rt.run.state)
            remaining = _pending_calls_after_record(pending, record)
            for call in remaining:
                if call.id in terminal_call_ids or call.id in skipped_call_ids:
                    continue
                _record_batch_stopped_call(rt, call, record.node_id, f"'{record.tool_name}' stopped the tool batch")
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
                append_split_reminders(
                    rt.run.history,
                    [
                        *plan_approval_reminder_content(_approved_file_from_result(record.result)),
                        *task_reminders(rt),
                    ],
                    HistoryMetadata(run_id=rt.run.id, node_id=record.node_id),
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
                _record_batch_stopped_call(rt, call, record.node_id, reason)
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
                _record_skipped_after_denial_call(rt, call, record.node_id)
                skipped_call_ids.add(call.id)
            if not continue_graph:
                stop_graph = True
            break
        if not continue_graph:
            if remaining_to_run:
                _mark_recovered_stop_after_batch(rt, record.node_id)
            else:
                stop_graph = True
    return skipped_call_ids, stop_graph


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


def _record_skipped_after_denial_call(rt: AgentRuntimeV2, call: ToolCall, node_id: str) -> None:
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
    rt.run.history.append_tool_observation(
        observation,
        metadata=rt._pending_tool_metadata(node_id).merge(HistoryMetadata(recovered_from_journal=True)),
    )


def _record_batch_stopped_call(rt: AgentRuntimeV2, call: ToolCall, node_id: str, reason: str) -> None:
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
    rt.run.history.append_tool_observation(
        observation,
        metadata=rt._pending_tool_metadata(node_id).merge(HistoryMetadata(recovered_from_journal=True)),
    )


def _mark_recovered_stop_after_batch(rt: AgentRuntimeV2, node_id: str) -> None:
    node_ids = rt.run.state.data.get(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY)
    if not isinstance(node_ids, list):
        node_ids = []
    if node_id not in node_ids:
        node_ids.append(node_id)
    rt.run.state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = node_ids


def _has_tool_observation_for_record(rt: AgentRuntimeV2, record: ToolInvocationRecord) -> bool:
    for item in rt.run.history.items(kind=HistoryItemKind.TOOL_RESULT):
        metadata = item.metadata
        if metadata.invocation_id == record.invocation_id:
            return True
        if metadata.tool_call_id != record.tool_call_id:
            continue
        if metadata.step_id == record.step_id and metadata.node_id == record.node_id:
            return True
    return False


def _record_unknown_tool_event(rt: AgentRuntimeV2, record: ToolInvocationRecord) -> None:
    event = Event(
        run_id=rt.run.id,
        step_id="",
        node_id=record.node_id,
        kind=EventKind.TOOL_INVOCATION_UNKNOWN,
        payload={
            "name": record.tool_name,
            "tool_call_id": record.tool_call_id,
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
    rt.run.events.append(event)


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
            "executed, so verify the actual state (e.g. git_status, "
            "read_file) before retrying them or building on their results."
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
