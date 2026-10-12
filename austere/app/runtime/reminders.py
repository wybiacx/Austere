"""Runtime reminder 簇：内建 provider/builder、注入与展示事件发射。

所有函数以 runtime 实例 ``rt`` 为首参，字段（含三个 one-shot notice
信箱）仍在 ``AgentRuntimeV2`` 上——``rt.run`` / ``rt.history`` 一律在调用
时取值，load/rollback/clear 换 run 后不会拿到过期引用。注册顺序即注入
顺序，由 :func:`register_builtin_providers` 独家负责。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING

from austere.app.runtime.rollback import lost_subagent_notice_text
from austere.app.runtime.scheduled_reminders import has_pending_scheduled_reminders, scheduled_notices
from austere.app.runtime.shared import _approved_file_from_result
from austere.app.runtime.task_control import UserKillNotice
from austere.core.context import (
    NoticeSource,
    PendingReminders,
    ReminderDisplayEvent,
    RuntimeReminder,
    collect_notices,
    collect_runtime_reminders,
    collect_tool_reminders,
    defuse_reminder_tags,
    inject_reminders,
    sanitize_reminder_value,
)
from austere.core.context.history_store import HistoryItemKind
from austere.core.context.runtime_reminders import RUNTIME_REMINDER_CLOSE, RUNTIME_REMINDER_OPEN
from austere.core.llm.messages import llm_message_text
from austere.core.persistence import plan_uri, subagent_uri
from austere.core.prompts.catalog import PLAN_MODE_BEHAVIOR_PROMPT, PLAN_MODE_INACTIVE_PROMPT, PLAN_STATE_HEADER
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.plan import PlanStateKey, get_plan_file, get_plan_task, is_plan_active
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.subagent import (
    SubagentTaskCompletion,
    outcome_cost_metadata,
    outcome_to_text,
)
from austere.core.tools.implementations.tasks.provider import TASK_STATE_KEY

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2

logger = logging.getLogger(__name__)

# Only ever produced by task_reminders; the dedup scan uses it to identify
# which reminder message carries the most recent task snapshot.
_TASK_SNAPSHOT_HEADER = "Current task list (background state, not a user request):"

# Subagent completion reminder shaping: answers at or under the inline cap
# ride the reminder whole; longer ones ship a head preview plus the
# austere://subagent/ URI.
_SUBAGENT_INLINE_MAX_CHARS = 2048
_SUBAGENT_SUMMARY_LINES = 15


def notice_sources_slot(observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
    """Placeholder in the tool provider list: the registered notice sources
    are peeked here, once per batch (at its first observation), so their
    position relative to the observation providers stays fixed."""
    return ()


def register_builtin_providers(rt: AgentRuntimeV2) -> None:
    """内建 provider 与通知来源的唯一注册点；同一 carry 分组内保持注册顺序。"""
    # One-shot notice sources, peeked by every channel (begin_turn, idle
    # wake, closed tool batch) and marked only after the notice is in
    # history. Order: recovery and interruptions first; background
    # completions go before the standing task snapshot — "why the world
    # changed" reads before "what remains to do". Sources with has_pending
    # can open an idle wake turn.
    rt.register_notice_source(NoticeSource("crash_recovery", partial(recovery_notices, rt)))
    rt.register_notice_source(NoticeSource("subagent_lost", partial(lost_subagent_notices, rt)))
    # Set only by the begin_turn/wake cancel step, which drains it at once.
    rt.register_notice_source(NoticeSource("turn_interrupted", partial(interrupt_notices, rt), tool_channel=False))
    rt.register_notice_source(
        NoticeSource(
            "background_task_completed",
            partial(background_completion_notices, rt),
            has_pending=lambda: bool(shell_background.pending_exit_notifications(rt.run.id)),
        )
    )
    rt.register_notice_source(
        NoticeSource(
            "subagent_task_completed",
            partial(subagent_completion_notices, rt),
            has_pending=partial(_subagent_completions_pending, rt),
        )
    )
    # A stashed user-kill notice wakes unconditionally: the kill suppressed
    # a completion notification the agent may be idle-waiting on.
    rt.register_notice_source(
        NoticeSource(
            "background_task_user_killed",
            partial(user_kill_notices, rt),
            has_pending=lambda: bool(rt._user_kill_notices),
        )
    )
    rt.register_notice_source(
        NoticeSource(
            "scheduled_reminders",
            partial(scheduled_notices, rt),
            has_pending=partial(has_pending_scheduled_reminders, rt),
        )
    )
    # Built-in plan-approval reminder: fires right after an approved
    # exit_plan_mode lands in history, then nothing further is tracked.
    rt.register_tool_reminder_provider(partial(plan_approval_reminders, rt))
    # Mid-turn notices (recovery for direct resumes, background completions,
    # kills, due reminders) surface right after the batch that was running.
    rt.register_tool_reminder_provider(notice_sources_slot)
    # Task snapshot refresh behind an approved plan exit (no-op via dedup
    # unless a compaction dropped the previous snapshot).
    rt.register_tool_reminder_provider(partial(plan_exit_task_reminders, rt))
    rt.register_tool_reminder_provider(partial(plan_state_tool_reminders, rt))
    # begin_turn collects the notice sources first; regenerable plan state
    # and task snapshots follow, and append_split_reminders preserves order
    # within each carry group.
    rt.register_runtime_reminder_provider(partial(plan_state_reminders, rt))
    rt.register_runtime_reminder_provider(partial(task_reminders, rt))
    # The task snapshot is a regenerable projection (carry=False):
    # compaction drops the stale copy and this regenerates a fresh one
    # behind the summary — or nothing, when every task completed mid-turn.
    rt.register_summary_reminder_provider(partial(task_reminders, rt))
    rt.register_summary_reminder_provider(partial(plan_state_reminders, rt))


def latest_visible_plan_state_text(rt: AgentRuntimeV2) -> str | None:
    """Read the latest complete state reminder in the projected history window."""
    summary = rt.history.latest_summary()
    window = rt.history.items_after(summary.id) if summary is not None else rt.history.items()
    latest = None
    for item in window:
        if item.kind != HistoryItemKind.MESSAGE or not item.metadata.runtime_reminder:
            continue
        text = llm_message_text(item.content)
        for segment in text.split(RUNTIME_REMINDER_OPEN)[1:]:
            body, closed, _ = segment.partition(RUNTIME_REMINDER_CLOSE)
            if closed and body.startswith("\n" + PLAN_STATE_HEADER + "\n"):
                latest = body.removeprefix("\n").removesuffix("\n")
    return latest


def plan_state_reminders(rt: AgentRuntimeV2) -> tuple[RuntimeReminder, ...]:
    """Project authoritative plan state without an injection flag or history mutation."""
    if rt.prompt_profile == "explorer":
        return ()
    latest = latest_visible_plan_state_text(rt)
    active = is_plan_active(rt.run.state)
    if not active and PlanStateKey.PLAN.value not in rt.run.state.data and latest is None:
        return ()
    if active:
        task = sanitize_reminder_value(get_plan_task(rt.run.state))
        name = get_plan_file(rt.run.state)
        file = sanitize_reminder_value(plan_uri(name)) if name else "(not written yet)"
        content = f"{PLAN_STATE_HEADER}\nMode: planning\nTask: {task}\nPlan file: {file}\n{PLAN_MODE_BEHAVIOR_PROMPT}"
    else:
        content = f"{PLAN_STATE_HEADER}\nMode: inactive\n{PLAN_MODE_INACTIVE_PROMPT}"
    if content == latest:
        return ()
    return (RuntimeReminder(name="plan_state", content=content, carry=False),)


def plan_state_tool_reminders(rt: AgentRuntimeV2, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
    # The engine collects every observation's providers before appending any
    # reminder. Only the final observation may project state, or a pure
    # provider would repeat the same missing reminder once per batch member.
    last = next(reversed(list(rt.history.items(kind=HistoryItemKind.TOOL_RESULT))), None)
    if last is None or last.metadata.tool_call_id != observation.tool_call_id:
        return ()
    return plan_state_reminders(rt)


def ensure_plan_state_reminder(rt: AgentRuntimeV2) -> None:
    """Repair a closed batch at an execution boundary, including direct resume.

    An open batch defers in the entry point. Its final observation calls the
    same state provider, so no deferred mailbox is needed.
    """
    inject_runtime_reminders(rt, PendingReminders(plan_state_reminders(rt)))


def plan_approval_reminders(rt: AgentRuntimeV2, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
    """Same-turn execution nudge after an approved exit_plan_mode.

    The exit result's execute-now directive is a tool-role message. This
    user-role reminder reinforces it after the full tool batch. Regenerable
    state follows the carried directive and defers to any applicable approval.
    Actor-neutral wording on purpose: in `auto` mode no human reviewed the plan.
    """
    if observation.tool_name != EXIT_PLAN_MODE_TOOL or observation.result.status != "ok":
        return ()
    return plan_approval_reminder_content(_approved_file_from_result(observation.result))


def plan_approval_reminder_content(name: str) -> tuple[RuntimeReminder, ...]:
    uri = plan_uri(name) if name else "austere://plans/"
    return (
        RuntimeReminder(
            name="plan_approved",
            content=(
                f"The plan at {uri} was just approved under the current approval "
                "policy; plan mode is off. "
                "Begin executing that plan now with tool calls: do not stop at an "
                "acknowledgement, do not ask for another confirmation, and do not "
                "re-plan unless the user asks. If the task tools are available, "
                "first convert the plan's steps into tasks with task_create and "
                "work through them in order. Re-read the plan with read_file if "
                "it is no longer in context."
            ),
        ),
    )


def plan_exit_task_reminders(rt: AgentRuntimeV2, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
    """Refresh task visibility before acting on an approved plan, if needed."""
    if observation.tool_name != EXIT_PLAN_MODE_TOOL or observation.result.status != "ok":
        return ()
    return task_reminders(rt)


def _clear_mailbox(rt: AgentRuntimeV2, field_name: str) -> Callable[[], None]:
    def clear() -> None:
        setattr(rt, field_name, None)

    return clear


def recovery_notices(rt: AgentRuntimeV2) -> PendingReminders:
    """Peek the crash-recovery notice.

    The synthesized unknown-outcome observations only say the tool "may
    have executed"; the notice adds the actionable half — verify real
    state before retrying. A load with a closed batch injects it directly;
    the stash only holds the open-batch case, delivered by whichever comes
    first: the first post-resume closed tool batch (the legal position the
    load-time injection could not take) or the next begin_turn.
    """
    notice = rt._recovery_notice
    if not notice:
        return PendingReminders()
    return PendingReminders(
        (RuntimeReminder(name="crash_recovery", content=notice),),
        (_clear_mailbox(rt, "_recovery_notice"),),
    )


def interrupt_notices(rt: AgentRuntimeV2) -> PendingReminders:
    """Peek the one-shot explanation of a user stop before the new turn's work.

    Without it the model reads the synthesized denied observations as
    tool failures and tends to re-run them; a mid-text stop leaves no
    trace at all.
    """
    notice = rt._interrupt_notice
    if notice is None:
        return PendingReminders()
    return PendingReminders(_interrupt_reminder(notice), (_clear_mailbox(rt, "_interrupt_notice"),))


def _interrupt_reminder(notice: tuple[str, int]) -> tuple[RuntimeReminder, ...]:
    reason, canceled_count = notice
    parts = [
        f"The previous turn was stopped before it finished: {reason}. "
        "Treat this as a deliberate interruption, not an error."
    ]
    if canceled_count:
        calls = "call was" if canceled_count == 1 else "calls were"
        parts.append(
            f"{canceled_count} pending tool {calls} canceled before execution — "
            "the calls did not fail. Do not automatically re-run them; "
            "respond to the user's latest message first and re-issue a "
            "canceled call only if the new request needs it."
        )
    else:
        parts.append("Respond to the user's latest message first.")
    return (RuntimeReminder(name="turn_interrupted", content=" ".join(parts)),)


def background_completion_notices(rt: AgentRuntimeV2) -> PendingReminders:
    """Peek background tasks that exited unseen.

    Single source for every channel (begin_turn, idle wake, closed tool
    batch), so a task's exit reaches the model exactly once (bash_output
    reading an exited status marks the task notified too). The mark runs
    only after the notice is in history, so a failed wake checkpoint
    leaves the exit pending.
    """
    pending = shell_background.pending_exit_notifications(rt.run.id)
    if not pending:
        return PendingReminders()
    task_ids = [entry.task_id for entry in pending]
    return PendingReminders(
        build_background_completion_reminder(pending),
        # Looked up at call time so the module function stays patchable.
        (lambda: shell_background.mark_exit_notified(task_ids),),
    )


def build_background_completion_reminder(
    pending: Sequence[shell_background.BackgroundTaskExit],
) -> tuple[RuntimeReminder, ...]:
    output_tool = "shell_output" if os.name == "nt" else "bash_output"
    lines = [
        f"- task '{entry.task_id}' (pid {entry.pid}, command: "
        f"{sanitize_reminder_value(entry.command)}) exited with code {entry.exit_code}"
        for entry in pending
    ]
    content = (
        "Background task(s) finished:\n"
        + "\n".join(lines)
        + f"\nRead any remaining output with {output_tool}(task_id=...). "
        "If work was waiting on this task, continue it. If other pending "
        "tasks feed the same conclusion, collect them first (a single "
        f"{output_tool} wait per task) and deliver one consolidated answer "
        "when everything is in. Otherwise briefly report the exit to the "
        "user and stop. If the user has sent a new message, address that "
        "first."
    )
    return (
        RuntimeReminder(
            name="background_task_completed",
            content=content,
            display_event=ReminderDisplayEvent(
                kind=EventKind.BACKGROUND_TASK_NOTIFIED.value,
                payload={
                    "tasks": [
                        {
                            "task_id": entry.task_id,
                            "command": entry.command,
                            # UI-only, same rule as the kill bubble: the
                            # notice line prefers it and falls back to the
                            # command when absent.
                            "explanation": entry.explanation,
                            "exit_code": entry.exit_code,
                        }
                        for entry in pending
                    ]
                },
            ),
        ),
    )


def _subagent_completions_pending(rt: AgentRuntimeV2) -> bool:
    registry = rt.subagent_registry
    return registry is not None and bool(registry.pending_completion_notifications(rt.run.id))


def subagent_completion_notices(rt: AgentRuntimeV2) -> PendingReminders:
    """Peek background subagent tasks that completed unseen.

    Same discipline as the bash source above (peek → append → mark). Every
    channel delivers during planning so completed background work can
    inform the plan.
    """
    registry = rt.subagent_registry
    if registry is None:
        return PendingReminders()
    pending = registry.pending_completion_notifications(rt.run.id)
    if not pending:
        return PendingReminders()
    task_ids = [entry.task_id for entry in pending]
    return PendingReminders(
        build_subagent_completion_reminder(rt, pending),
        (lambda: registry.mark_notified(task_ids),),
    )


def build_subagent_completion_reminder(
    rt: AgentRuntimeV2, pending: Sequence[SubagentTaskCompletion]
) -> tuple[RuntimeReminder, ...]:
    """Completion notice carrying each answer inline or by reference.

    Short answers ride the reminder whole (the same context cost the sync
    tool result would have had); long ones ship a head preview — bounded
    by lines AND characters, so a single-line blob cannot blow past the
    inline budget — plus the austere://subagent/ URI for read_file. A
    missing answer file (persistence failed on the completion path)
    degrades to full inline so the content is never lost. The per-task
    header line is a stable marker the resume-time lost-subagent scan
    matches — wording changes must keep `subagent task '<id>' … finished`
    intact.
    """
    headers: list[str] = []
    sections: list[str] = []
    display_tasks: list[dict] = []
    for entry in pending:
        text = outcome_to_text(entry.outcome).strip()
        uri = subagent_uri(entry.task_id)
        persisted = rt.subagent_output_store.exists(rt.run.id, f"{entry.task_id}.md")
        headers.append(
            f"- subagent task '{entry.task_id}' ({sanitize_reminder_value(entry.task_brief)}) "
            f"finished: status={entry.outcome.status}"
        )
        if len(text) <= _SUBAGENT_INLINE_MAX_CHARS or not persisted:
            body = defuse_reminder_tags(text) or "(empty answer)"
            where = f" (also saved at {uri})" if persisted else ""
            sections.append(f"[task {entry.task_id} answer{where}]\n{body}")
        else:
            head = "\n".join(text.splitlines()[:_SUBAGENT_SUMMARY_LINES])[:_SUBAGENT_INLINE_MAX_CHARS]
            body = defuse_reminder_tags(head)
            sections.append(f"[task {entry.task_id} preview (truncated; read the full answer at {uri})]\n{body}")
        display_tasks.append(
            {
                "task_id": entry.task_id,
                "status": entry.outcome.status,
                "uri": uri,
                "task": entry.task_brief,
                "summary": body,
                "summary_truncated": persisted and len(text) > _SUBAGENT_INLINE_MAX_CHARS,
                "answer_persisted": persisted,
                "cost": outcome_cost_metadata(entry.outcome),
            }
        )
    content = (
        "Background subagent task(s) finished:\n"
        + "\n".join(headers)
        + "\n\n"
        + "\n\n".join(sections)
        + "\n\nIf work was waiting on these results, continue it now. If "
        "other pending tasks feed the same conclusion, hold the conclusion "
        "until their results arrive: deliver one consolidated answer when "
        "everything is in, not per-task supplements. Otherwise report the "
        "findings briefly to the user and stop. If the user has sent a new "
        "message, address that first."
    )
    return (
        RuntimeReminder(
            name="subagent_task_completed",
            content=content,
            display_event=ReminderDisplayEvent(
                kind=EventKind.SUBAGENT_TASK_NOTIFIED.value,
                payload={"tasks": display_tasks},
            ),
        ),
    )


def user_kill_notices(rt: AgentRuntimeV2) -> PendingReminders:
    """Peek the notices for background tasks the USER killed.

    The kill path already suppressed the normal completion notification
    (the task can never notify), so this mailbox is the model's only
    account of the exit. Deliver it during both planning and execution so
    a session waiting on the killed task can resolve that wait.
    """
    mailbox = rt._user_kill_notices
    if not mailbox:
        return PendingReminders()
    keys = tuple(mailbox)

    def mark() -> None:
        for key in keys:
            mailbox.pop(key, None)

    return PendingReminders(build_user_kill_reminder(tuple(mailbox.values())), (mark,))


def build_user_kill_reminder(notices: Sequence[UserKillNotice]) -> tuple[RuntimeReminder, ...]:
    lines: list[str] = []
    display_tasks: list[dict] = []
    for notice in notices:
        if notice.kind == "shell":
            line = (
                f"- background bash task '{notice.task_id}' (command: "
                f"{sanitize_reminder_value(notice.label)}) was killed by the user."
            )
            if notice.uri:
                line += (
                    f" Its output up to termination is preserved at {notice.uri} — "
                    "read it with read_file only if you need it."
                )
            elif notice.inline_tail:
                line += f" Tail of its output:\n{defuse_reminder_tags(notice.inline_tail)}"
            else:
                line += " It produced no output."
        else:
            # `[killed subagent task '<id>']` is the resume-time lost-subagent
            # scan's existing resolution marker (rollback._SUBAGENT_RESOLVED_RES);
            # wording changes must keep it intact or a restart misreports the
            # task as lost.
            brief = f" ({sanitize_reminder_value(notice.label)})" if notice.label else ""
            line = (
                f"- [killed subagent task '{notice.task_id}']{brief}: killed by the "
                "user before completion; no completion notification will arrive"
            )
            if notice.uri:
                # Settling kill: the executor had not honored the cancel when
                # the kill returned. If the run completes anyway its answer
                # file still lands — an absolute "nothing was preserved"
                # would then be false.
                line += (
                    f". Its teardown had not settled — if the run still completed, "
                    f"its answer is saved at {notice.uri}; check with read_file "
                    "before assuming nothing was preserved."
                )
            else:
                line += " and partial findings were not preserved."
        lines.append(line)
        display_tasks.append(
            {
                "kind": notice.kind,
                "task_id": notice.task_id,
                "label": notice.label,
                # UI-only: the kill bubble prefers it over the raw command,
                # and falls back to `label` when absent (subagents, tasks
                # started before the field existed).
                "explanation": notice.explanation,
                "uri": notice.uri,
                "exit_code": notice.exit_code,
                "settling": notice.settling,
            }
        )
    content = (
        "The user manually killed background task(s):\n"
        + "\n".join(lines)
        + "\nThis was a deliberate user action, not a failure. Do not wait for "
        "these tasks, do not treat the kills as errors, and do not restart or "
        "re-spawn the work unless the user asks. If work was waiting on one "
        "of these tasks, continue without it or conclude from what you "
        "already have; otherwise briefly acknowledge the kill and stop. If "
        "the user has sent a new message, address that first."
    )
    return (
        RuntimeReminder(
            name="background_task_user_killed",
            content=content,
            display_event=ReminderDisplayEvent(
                kind=EventKind.BACKGROUND_TASK_KILLED.value,
                payload={"tasks": display_tasks},
            ),
        ),
    )


def lost_subagent_notices(rt: AgentRuntimeV2) -> PendingReminders:
    """Peek the resume-time lost-subagent notice.

    The spawn promise ("you will be notified") outlives the registry:
    after a restart no notification can ever arrive, and without this
    notice the model idles on it indefinitely. Peeked before any mark of
    the same injection, so the user-kill mailbox it consults is intact.
    A notice whose text resolves empty is still cleared.
    """
    notice = rt._lost_subagent_notice
    if not notice:
        return PendingReminders()
    text = lost_subagent_notice_text(rt, notice)
    reminders = (RuntimeReminder(name="subagent_lost", content=text),) if text else ()
    return PendingReminders(reminders, (_clear_mailbox(rt, "_lost_subagent_notice"),))


def task_reminders(rt: AgentRuntimeV2) -> tuple[RuntimeReminder, ...]:
    """Task-list snapshot while unfinished tasks exist.

    The task state feeds only the TUI panel; after a compaction the model
    loses every task-tool result and forgets the list. It remains visible
    during planning so the agent can account for existing work.

    Snapshots are persistent history messages, so growth control matters:
    only unfinished tasks are listed (completed ones fold into a count,
    blockedBy keeps only still-unfinished dependencies), and an unchanged
    snapshot is not re-injected while an identical one is still visible
    after the latest summary — compaction drops old snapshots from the
    window, which makes the visibility check false and re-injects.
    """
    container = rt.run.state.data.get(TASK_STATE_KEY)
    items = container.get("items") if isinstance(container, dict) else None
    tasks = [task for task in items.values() if isinstance(task, dict)] if isinstance(items, dict) else []
    unfinished = [task for task in tasks if task.get("status") in ("pending", "in_progress")]
    latest_snapshot = latest_visible_task_snapshot_text(rt)
    if not unfinished:
        # Nothing left to work on. If an older snapshot still claims
        # unfinished work, supersede it with a tombstone (the contract
        # makes the model trust the latest reminder); with no snapshot in
        # the window there is nothing to correct.
        if latest_snapshot is None:
            return ()
        content = (
            _TASK_SNAPSHOT_HEADER + "\nNo unfinished tasks remain — every previously listed "
            "task is completed or removed. Disregard older task "
            "snapshots."
        )
        if content in latest_snapshot:
            return ()
        return (RuntimeReminder(name="task_list", content=content, carry=False),)
    status_by_id = {str(task.get("id")): task.get("status") for task in tasks}
    lines = []
    for task in unfinished:
        # subject/owner/blockedBy are model tool arguments, often derived
        # from user or external content — defuse reminder tags so the
        # data cannot break out of the reminder envelope.
        subject = sanitize_reminder_value(str(task.get("subject")))
        owner = str(task.get("owner") or "")
        owner_part = f" owner={sanitize_reminder_value(owner)}" if owner else ""
        open_deps = [
            sanitize_reminder_value(str(dep))
            for dep in (task.get("blockedBy") or [])
            if status_by_id.get(str(dep)) in ("pending", "in_progress")
        ]
        blocked = f" blockedBy={open_deps}" if open_deps else ""
        lines.append(f"[{task.get('id')}] ({task.get('status')}) {subject}{owner_part}{blocked}")
    completed_count = sum(1 for task in tasks if task.get("status") == "completed")
    completed_line = f"\n({completed_count} completed task(s) not shown)" if completed_count else ""
    content = (
        _TASK_SNAPSHOT_HEADER
        + "\n"
        + "\n".join(lines)
        + completed_line
        + "\nAddress the user's latest message first and follow the current "
        "planning state when working through unfinished tasks, updating each with task_update as "
        "you go. Clean up tasks that are no longer relevant."
    )
    if latest_snapshot is not None and content in latest_snapshot:
        return ()
    return (RuntimeReminder(name="task_list", content=content, carry=False),)


def latest_visible_task_snapshot_text(rt: AgentRuntimeV2) -> str | None:
    """Message text of the most recent task snapshot after the latest summary.

    Dedup compares against the MOST RECENT snapshot only, never any older
    one: after a state revert (pending -> in_progress -> pending) an
    any-match test would find the older twin, suppress the injection,
    and leave the stale snapshot as the model's latest — which the
    reminder contract tells the model to trust. Window-based, not
    bookkeeping-based, on purpose: a remembered fingerprint would keep
    skipping after a compaction dropped the old snapshot from the
    window — the exact forgetting this provider fixes.
    """
    summary = rt.history.latest_summary()
    window = rt.history.items_after(summary.id) if summary is not None else rt.history.items()
    latest_text: str | None = None
    for item in window:
        if item.kind != HistoryItemKind.MESSAGE or not item.metadata.runtime_reminder:
            continue
        text = llm_message_text(item.content)
        if _TASK_SNAPSHOT_HEADER in text:
            latest_text = text
    return latest_text


def inject_runtime_reminders(
    rt: AgentRuntimeV2,
    pending: PendingReminders,
    *,
    on_event: Callable[[Event], None] | None = None,
) -> bool:
    """App-side wrapper of the user_injection entry point (run scope).

    Returns False when the current run's tool batch is still open: nothing
    was written or marked, and the caller keeps its notice pending.
    """
    return inject_reminders(
        rt.history,
        pending,
        run_id=rt.run.id,
        batch_open=bool(rt.run.state.pending_tool_calls),
        display=run_scope_display(rt, on_event),
    )


def inject_turn_reminders(
    rt: AgentRuntimeV2,
    *,
    on_event: Callable[[Event], None] | None = None,
    wake: bool = False,
) -> None:
    """The turn-opening pass shared by begin_turn and the idle wake.

    Reminders are ordinary history messages appended right after the user
    message (or as the wake's opening), so their position never moves
    across LLM calls (prompt-cache friendly). Notice sources come first,
    then the regenerable state projections. ``wake=True`` lets a failing
    wake-capable source raise before anything is injected.
    """
    pending = collect_notices(rt.notice_sources, raise_wake_failures=wake) + PendingReminders(
        collect_runtime_reminders(rt.runtime_reminder_providers)
    )
    inject_runtime_reminders(rt, pending, on_event=on_event)


def collect_tool_batch_reminders(rt: AgentRuntimeV2, observations: Sequence[ToolObservation]) -> PendingReminders:
    """Batch-closing collector: observation providers per observation, the
    notice sources once, at the slot position of the first observation."""
    pending = PendingReminders()
    for index, observation in enumerate(observations):
        for provider in rt.tool_reminder_providers:
            if provider is notice_sources_slot:
                if index == 0:
                    pending += collect_notices(rt.notice_sources, tool_channel=True)
                continue
            pending += PendingReminders(collect_tool_reminders([provider], observation))
    return pending


def run_scope_display(
    rt: AgentRuntimeV2,
    on_event: Callable[[Event], None] | None,
) -> Callable[[ReminderDisplayEvent], None]:
    """Display adapter for the begin_turn/wake/boundary channels (run scope).

    The entry point calls it strictly after the append and marks. The event
    lands in ``run.events`` before the UI callback runs, so it stays
    replayable even when the callback breaks; ``ts`` is taken here, after
    the reminder messages, so replay ordering lands the event behind them.
    """

    def display(event: ReminderDisplayEvent) -> None:
        built = Event(
            run_id=rt.run.id,
            step_id="",
            node_id="",
            kind=EventKind(event.kind),
            payload=dict(event.payload),
        )
        rt.run.events.append(built)
        if on_event is not None:
            on_event(built)

    return display
