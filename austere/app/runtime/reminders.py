"""Runtime reminder 服务：内建 provider/builder、通知来源、注入与展示事件发射。

当前 run 一律经 RunSlot 在调用时取值，load/rollback/clear 换 run 后不会拿到
过期引用；一次性通知的信箱在 TurnNotices。注册顺序即注入顺序，由
:meth:`ReminderService.register_builtin_providers` 独家负责。丢失子代理的
扫描与通知正文也在这里，与完成通知的措辞标记放在一起。
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Literal

from austere.app.runtime.notices import LostSubagentNotice, TurnNotices, UserKillNotice
from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.run_keys import flush_abandon_notices
from austere.app.runtime.scheduled_reminders import (
    has_pending_scheduled_reminders,
    invalidation_notices,
    scheduled_notices,
)
from austere.app.runtime.shared import _approved_file_from_result
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.app.runtime.time_context import TIME_CONTEXT_REMINDER_NAME, local_now, render_time_context
from austere.core.context import (
    RUNTIME_REMINDER_CLOSE,
    RUNTIME_REMINDER_OPEN,
    HistoryItemKind,
    HistoryStore,
    NoticeSource,
    PendingReminders,
    ReminderDisplayEvent,
    RuntimeReminder,
    RuntimeReminderProvider,
    ToolReminderProvider,
    collect_notices,
    collect_runtime_reminders,
    collect_tool_reminders,
    defuse_reminder_tags,
    inject_reminders,
    sanitize_reminder_value,
)
from austere.core.context import has_pending_wake as notices_have_pending_wake
from austere.core.llm import llm_message_text
from austere.core.persistence import plan_uri, subagent_uri
from austere.core.prompts import PLAN_MODE_BEHAVIOR_PROMPT, PLAN_MODE_INACTIVE_PROMPT, PLAN_STATE_HEADER
from austere.core.runtime import Event, EventKind, PlanStateKey, get_plan_file, get_plan_task, is_plan_active
from austere.core.tools.contracts import ToolObservation
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.subagent import (
    SUBAGENT_KILL_TOOL_NAME,
    SUBAGENT_TOOL_NAME,
    SubagentTaskCompletion,
    outcome_cost_metadata,
    outcome_to_text,
)
from austere.core.tools.implementations.tasks import TASK_STATE_KEY

logger = logging.getLogger(__name__)

# Only ever produced by task_reminders; the dedup scan uses it to identify
# which reminder message carries the most recent task snapshot.
_TASK_SNAPSHOT_HEADER = "Current task list (background state, not a user request):"

# Subagent completion reminder shaping: answers at or under the inline cap
# ride the reminder whole; longer ones ship a head preview plus the
# austere://subagent/ URI.
_SUBAGENT_INLINE_MAX_CHARS = 2048
_SUBAGENT_SUMMARY_LINES = 15


# Resolution markers for the resume-time lost-subagent scan: completion
# reminders, kill results, and the lost notice itself each carry one stable
# text marker; wording is contract, locked by tests (the reminder wording
# lives in reminders.py — keep both sides in sync). Spawns are NOT text —
# they are identified structurally via ``ToolResult.data["subagent_background"]``
# (persisted by the codec), because a sync explore's answer body is arbitrary
# subagent prose that may quote the spawn line verbatim.
_SUBAGENT_RESOLVED_RES = (
    re.compile(r"subagent task '([0-9a-f]{12})'[^\n]*finished"),
    re.compile(r"\[killed subagent task '([0-9a-f]{12})'\]"),
    re.compile(r"subagent task '([0-9a-f]{12})' was lost"),
)


def history_spawned_subagent_ids(history: HistoryStore) -> set[str]:
    """Task ids of the real background spawns in the current history.

    来源隔离:只认 spawn 结果里持久化的结构化 data["subagent_background"]
    ——同步 explore 的答案正文是子代理的任意散文(引用本仓库测试源码就会
    带上 spawn 行原文)、read_file/rg 读到含标记的文件、用户粘贴,都伪造
    不了结构化字段。spawn 标记在工具结果里(TOOL_RESULT,content 是
    ToolObservation),只扫 MESSAGE 会漏掉全部 spawn。
    """
    started: set[str] = set()
    for item in history.items():
        if item.kind != HistoryItemKind.TOOL_RESULT:
            continue
        observation = item.content
        if getattr(observation, "tool_name", "") != SUBAGENT_TOOL_NAME:
            continue
        result = getattr(observation, "result", None)
        data = getattr(result, "data", None) if result is not None else None
        spawn = data.get("subagent_background") if isinstance(data, dict) else None
        task_id = str(spawn.get("task_id") or "") if isinstance(spawn, dict) else ""
        if task_id:
            started.add(task_id)
    return started


def notice_sources_slot(observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
    """Placeholder in the tool provider list: the registered notice sources
    are peeked here, once per batch (at its first observation), so their
    position relative to the observation providers stays fixed."""
    return ()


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


class ReminderService:
    def __init__(
        self, options: RuntimeOptions, slot: RunSlot, resources: RuntimeResources, notices: TurnNotices
    ) -> None:
        self._options = options
        self._slot = slot
        self._resources = resources
        self._notices = notices
        # notice_sources are the one-shot notifications every channel peeks and
        # marks after injecting; those with has_pending can open an idle wake.
        # runtime_reminder_providers are pure projections run at turn opening;
        # tool_reminder_providers run per tool observation after the batch lands
        # in history (wired into GraphEngine by the runners).
        self.notice_sources: list[NoticeSource] = []
        self.runtime_reminder_providers: list[RuntimeReminderProvider] = []
        self.tool_reminder_providers: list[ToolReminderProvider] = []
        # summary_reminder_providers regenerate no-carry state projections right
        # after every summary the engine writes (wired via GraphEngine's
        # summary_reminder_provider by the runners).
        self.summary_reminder_providers: list[RuntimeReminderProvider] = []
        # Wall clock for the time-context reminder; tests replace it.
        self.clock: Callable[[], datetime] = local_now

    def register_notice_source(self, source: NoticeSource) -> None:
        self.notice_sources.append(source)

    def register_runtime_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.runtime_reminder_providers.append(provider)

    def register_tool_reminder_provider(self, provider: ToolReminderProvider) -> None:
        self.tool_reminder_providers.append(provider)

    def register_summary_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.summary_reminder_providers.append(provider)

    def register_builtin_providers(self) -> None:
        """内建 provider 与通知来源的唯一注册点；同一 carry 分组内保持注册顺序。"""
        # One-shot notice sources, peeked by every channel (begin_turn, idle
        # wake, closed tool batch) and marked only after the notice is in
        # history. Order: recovery and interruptions first; background
        # completions go before the standing task snapshot — "why the world
        # changed" reads before "what remains to do". Sources with has_pending
        # can open an idle wake turn.
        self.register_notice_source(NoticeSource("crash_recovery", self.recovery_notices))
        self.register_notice_source(NoticeSource("subagent_lost", self.lost_subagent_notices))
        # Set only by the begin_turn/wake cancel step, which drains it at once.
        self.register_notice_source(NoticeSource("turn_interrupted", self.interrupt_notices, tool_channel=False))
        self.register_notice_source(
            NoticeSource(
                "background_task_completed",
                self.background_completion_notices,
                has_pending=lambda: bool(shell_background.pending_exit_notifications(self._slot.run.id)),
            )
        )
        self.register_notice_source(
            NoticeSource(
                "subagent_task_completed",
                self.subagent_completion_notices,
                has_pending=self._subagent_completions_pending,
            )
        )
        # A stashed user-kill notice wakes unconditionally: the kill suppressed
        # a completion notification the agent may be idle-waiting on.
        self.register_notice_source(
            NoticeSource(
                "background_task_user_killed",
                self.user_kill_notices,
                has_pending=lambda: bool(self._notices.user_kills),
            )
        )
        self.register_notice_source(
            NoticeSource(
                "scheduled_reminders",
                lambda: scheduled_notices(self._resources.reminder_registry, self._slot.run.state.data),
                has_pending=lambda: has_pending_scheduled_reminders(
                    self._resources.reminder_registry, self._slot.run.state.data
                ),
            )
        )
        # Built-in plan-approval reminder: fires right after an approved
        # exit_plan_mode lands in history, then nothing further is tracked.
        self.register_tool_reminder_provider(self.plan_approval_reminders)
        # Mid-turn notices (recovery for direct resumes, background completions,
        # kills, due reminders) surface right after the batch that was running.
        self.register_tool_reminder_provider(notice_sources_slot)
        # Task snapshot refresh behind an approved plan exit (no-op via dedup
        # unless a compaction dropped the previous snapshot).
        self.register_tool_reminder_provider(self.plan_exit_task_reminders)
        self.register_tool_reminder_provider(self.plan_state_tool_reminders)
        # begin_turn collects the notice sources first; the current time, then
        # regenerable plan state and task snapshots follow, and
        # append_split_reminders preserves order within each carry group.
        self.register_runtime_reminder_provider(self.time_context_reminders)
        self.register_runtime_reminder_provider(self.plan_state_reminders)
        self.register_runtime_reminder_provider(self.task_reminders)
        # The task snapshot is a regenerable projection (carry=False):
        # compaction drops the stale copy and this regenerates a fresh one
        # behind the summary — or nothing, when every task completed mid-turn.
        # The current time is regenerable too: a summary drops the stale copy
        # and a fresh one lands behind it.
        self.register_summary_reminder_provider(self.time_context_reminders)
        self.register_summary_reminder_provider(self.task_reminders)
        self.register_summary_reminder_provider(self.plan_state_reminders)

    def time_context_reminders(self) -> tuple[RuntimeReminder, ...]:
        """Current local time (no-carry projection); empty when disabled.

        Runs at turn opening (user message and idle wake), behind injected
        steer, and behind every summary. It never opens a wake turn by itself:
        it is a provider, not a wake-capable notice source.
        """
        if not self._options.time_reminder:
            return ()
        return (
            RuntimeReminder(
                name=TIME_CONTEXT_REMINDER_NAME,
                content=render_time_context(self.clock()),
                carry=False,
            ),
        )

    def latest_visible_plan_state_text(self) -> str | None:
        """Read the latest complete state reminder in the projected history window."""
        summary = self._slot.history.latest_summary()
        window = self._slot.history.items_after(summary.id) if summary is not None else self._slot.history.items()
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

    def plan_state_reminders(self) -> tuple[RuntimeReminder, ...]:
        """Project authoritative plan state without an injection flag or history mutation."""
        if self._options.prompt_profile == "explorer":
            return ()
        latest = self.latest_visible_plan_state_text()
        active = is_plan_active(self._slot.run.state)
        if not active and PlanStateKey.PLAN.value not in self._slot.run.state.data and latest is None:
            return ()
        if active:
            task = sanitize_reminder_value(get_plan_task(self._slot.run.state))
            name = get_plan_file(self._slot.run.state)
            file = sanitize_reminder_value(plan_uri(name)) if name else "(not written yet)"
            content = (
                f"{PLAN_STATE_HEADER}\nMode: planning\nTask: {task}\nPlan file: {file}\n{PLAN_MODE_BEHAVIOR_PROMPT}"
            )
        else:
            content = f"{PLAN_STATE_HEADER}\nMode: inactive\n{PLAN_MODE_INACTIVE_PROMPT}"
        if content == latest:
            return ()
        return (RuntimeReminder(name="plan_state", content=content, carry=False),)

    def plan_state_tool_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        # The engine collects every observation's providers before appending any
        # reminder. Only the final observation may project state, or a pure
        # provider would repeat the same missing reminder once per batch member.
        last = next(reversed(list(self._slot.history.items(kind=HistoryItemKind.TOOL_RESULT))), None)
        if last is None or last.metadata.tool_call_id != observation.tool_call_id:
            return ()
        return self.plan_state_reminders()

    def ensure_plan_state_reminder(self) -> None:
        """Repair a closed batch at an execution boundary, including direct resume.

        An open batch defers in the entry point. Its final observation calls the
        same state provider, so no deferred mailbox is needed.
        """
        self.inject_runtime_reminders(PendingReminders(self.plan_state_reminders()))

    def plan_approval_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Same-turn execution nudge after an approved exit_plan_mode.

        The exit result's execute-now directive is a tool-role message. This
        user-role reminder reinforces it after the full tool batch. Regenerable
        state follows the carried directive and defers to any applicable approval.
        Actor-neutral wording on purpose: in `auto` mode no human reviewed the plan.
        """
        if observation.tool_name != EXIT_PLAN_MODE_TOOL or observation.result.status != "ok":
            return ()
        return plan_approval_reminder_content(_approved_file_from_result(observation.result))

    def plan_exit_task_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Refresh task visibility before acting on an approved plan, if needed."""
        if observation.tool_name != EXIT_PLAN_MODE_TOOL or observation.result.status != "ok":
            return ()
        return self.task_reminders()

    def recovery_notices(self) -> PendingReminders:
        """Peek the crash-recovery notice.

        The synthesized unknown-outcome observations only say the tool "may
        have executed"; the notice adds the actionable half — verify real
        state before retrying. A load with a closed batch injects it directly;
        the stash only holds the open-batch case, delivered by whichever comes
        first: the first post-resume closed tool batch (the legal position the
        load-time injection could not take) or the next begin_turn.
        """
        notice = self._notices.recovery
        if not notice:
            return PendingReminders()
        return PendingReminders(
            (RuntimeReminder(name="crash_recovery", content=notice),),
            (self._notices.clear_recovery,),
        )

    def interrupt_notices(self) -> PendingReminders:
        """Peek the one-shot explanation of a user stop before the new turn's work.

        Without it the model reads the synthesized denied observations as
        tool failures and tends to re-run them; a mid-text stop leaves no
        trace at all.
        """
        notice = self._notices.interrupt
        if notice is None:
            return PendingReminders()
        return PendingReminders(_interrupt_reminder(notice), (self._notices.clear_interrupt,))

    def background_completion_notices(self) -> PendingReminders:
        """Peek background tasks that exited unseen.

        Single source for every channel (begin_turn, idle wake, closed tool
        batch), so a task's exit reaches the model exactly once (bash_output
        reading an exited status marks the task notified too). The mark runs
        only after the notice is in history, so a failed wake checkpoint
        leaves the exit pending.
        """
        pending = shell_background.pending_exit_notifications(self._slot.run.id)
        if not pending:
            return PendingReminders()
        task_ids = [entry.task_id for entry in pending]
        return PendingReminders(
            build_background_completion_reminder(pending),
            # Looked up at call time so the module function stays patchable.
            (lambda: shell_background.mark_exit_notified(task_ids),),
        )

    def _subagent_completions_pending(self) -> bool:
        registry = self._resources.subagent_registry
        return registry is not None and bool(registry.pending_completion_notifications(self._slot.run.id))

    def subagent_completion_notices(self) -> PendingReminders:
        """Peek background subagent tasks that completed unseen.

        Same discipline as the bash source above (peek → append → mark). Every
        channel delivers during planning so completed background work can
        inform the plan.
        """
        registry = self._resources.subagent_registry
        if registry is None:
            return PendingReminders()
        pending = registry.pending_completion_notifications(self._slot.run.id)
        if not pending:
            return PendingReminders()
        task_ids = [entry.task_id for entry in pending]
        return PendingReminders(
            self.build_subagent_completion_reminder(pending),
            (lambda: registry.mark_notified(task_ids),),
        )

    def build_subagent_completion_reminder(
        self, pending: Sequence[SubagentTaskCompletion]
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
            persisted = self._resources.subagent_output_store.exists(self._slot.run.id, f"{entry.task_id}.md")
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

    def user_kill_notices(self) -> PendingReminders:
        """Peek the notices for background tasks the USER killed.

        The kill path already suppressed the normal completion notification
        (the task can never notify), so this mailbox is the model's only
        account of the exit. Deliver it during both planning and execution so
        a session waiting on the killed task can resolve that wait.
        """
        mailbox = self._notices.user_kills
        if not mailbox:
            return PendingReminders()
        keys = tuple(mailbox)

        def mark() -> None:
            self._notices.drop_user_kills(keys)

        return PendingReminders(build_user_kill_reminder(tuple(mailbox.values())), (mark,))

    def lost_subagent_notices(self) -> PendingReminders:
        """Peek the resume-time lost-subagent notice.

        The spawn promise ("you will be notified") outlives the registry:
        after a restart no notification can ever arrive, and without this
        notice the model idles on it indefinitely. Peeked before any mark of
        the same injection, so the user-kill mailbox it consults is intact.
        A notice whose text resolves empty is still cleared.
        """
        notice = self._notices.lost_subagent
        if not notice:
            return PendingReminders()
        text = self.lost_subagent_notice_text(notice)
        reminders = (RuntimeReminder(name="subagent_lost", content=text),) if text else ()
        return PendingReminders(reminders, (self._notices.clear_lost_subagent,))

    def task_reminders(self) -> tuple[RuntimeReminder, ...]:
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
        container = self._slot.run.state.data.get(TASK_STATE_KEY)
        items = container.get("items") if isinstance(container, dict) else None
        tasks = [task for task in items.values() if isinstance(task, dict)] if isinstance(items, dict) else []
        unfinished = [task for task in tasks if task.get("status") in ("pending", "in_progress")]
        latest_snapshot = self.latest_visible_task_snapshot_text()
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

    def latest_visible_task_snapshot_text(self) -> str | None:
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
        summary = self._slot.history.latest_summary()
        window = self._slot.history.items_after(summary.id) if summary is not None else self._slot.history.items()
        latest_text: str | None = None
        for item in window:
            if item.kind != HistoryItemKind.MESSAGE or not item.metadata.runtime_reminder:
                continue
            text = llm_message_text(item.content)
            if _TASK_SNAPSHOT_HEADER in text:
                latest_text = text
        return latest_text

    def inject_runtime_reminders(
        self,
        pending: PendingReminders,
        *,
        on_event: Callable[[Event], None] | None = None,
    ) -> bool:
        """App-side wrapper of the user_injection entry point (run scope).

        Returns False when the current run's tool batch is still open: nothing
        was written or marked, and the caller keeps its notice pending.
        """
        return inject_reminders(
            self._slot.history,
            pending,
            run_id=self._slot.run.id,
            batch_open=bool(self._slot.run.state.pending_tool_calls),
            display=self.run_scope_display(on_event),
        )

    def inject_turn_reminders(
        self,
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
        pending = collect_notices(self.notice_sources, raise_wake_failures=wake) + PendingReminders(
            collect_runtime_reminders(self.runtime_reminder_providers)
        )
        self.inject_runtime_reminders(pending, on_event=on_event)

    def collect_tool_batch_reminders(self, observations: Sequence[ToolObservation]) -> PendingReminders:
        """Batch-closing collector: observation providers per observation, the
        notice sources once, at the slot position of the first observation."""
        pending = PendingReminders()
        for index, observation in enumerate(observations):
            for provider in self.tool_reminder_providers:
                if provider is notice_sources_slot:
                    if index == 0:
                        pending += collect_notices(self.notice_sources, tool_channel=True)
                    continue
                pending += PendingReminders(collect_tool_reminders([provider], observation))
        return pending

    def run_scope_display(
        self,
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
                run_id=self._slot.run.id,
                step_id="",
                node_id="",
                kind=EventKind(event.kind),
                payload=dict(event.payload),
            )
            self._slot.run.events.append(built)
            if on_event is not None:
                on_event(built)

        return display

    def stash_lost_subagent_notice(self, *, cause: Literal["restart", "rollback"] = "restart") -> None:
        """The spawn promise ("you will be notified") can outlive the delivery.

        After a restart the registry is gone; after a rollback the registry may
        have already delivered a notification the rollback erased from history
        (``mark_notified`` shed the body — it cannot be re-delivered). Either
        way the model would idle on the promise forever. Scan the restored
        history's stable markers (started − resolved = orphans) and stash a
        one-shot notice; answers that reached disk are pointed to instead of
        declared lost.
        """
        started = history_spawned_subagent_ids(self._slot.history)
        # 仍会正常送达的活任务(运行中/已完成未 drain)不算丢失。
        if self._resources.subagent_registry is not None:
            started -= self._resources.subagent_registry.deliverable_task_ids(self._slot.run.id)
        if not started:
            return
        # resolved 保持宽松(所有消息 + subagent 工具结果的正文标记),与
        # started 的结构化来源不对称:过匹配只可能压掉一条通知,且 id 必须
        # 先命中真实 started 才有意义,方向安全。完成/lost 标记在 reminder
        # 消息里(MESSAGE),kill 确认在 subagent_kill 的工具结果正文里。
        resolved_texts: list[str] = []
        for item in self._slot.history.items():
            if item.kind == HistoryItemKind.MESSAGE:
                resolved_texts.append(llm_message_text(item.content))
            elif item.kind == HistoryItemKind.TOOL_RESULT:
                observation = item.content
                if getattr(observation, "tool_name", "") not in (SUBAGENT_TOOL_NAME, SUBAGENT_KILL_TOOL_NAME):
                    continue
                result = getattr(observation, "result", None)
                text = getattr(result, "text", "") if result is not None else ""
                if text:
                    resolved_texts.append(text)
        joined = "\n".join(resolved_texts)
        resolved: set[str] = set()
        for pattern in _SUBAGENT_RESOLVED_RES:
            resolved.update(match.group(1) for match in pattern.finditer(joined))
        orphans = sorted(started - resolved)
        self._notices.stash_lost_subagent(LostSubagentNotice(cause, tuple(orphans)) if orphans else None)

    def lost_subagent_notice_text(self, notice: LostSubagentNotice) -> str:
        # A user kill can settle before rollback/load but reach its mailbox
        # afterward. Its authoritative receipt must replace the stale lost
        # candidate, while unrelated orphan notices still need delivery.
        task_ids = tuple(
            task_id for task_id in notice.task_ids if ("subagent", task_id) not in self._notices.user_kills
        )
        if not task_ids:
            return ""
        # 措辞约束:行内 "was lost" 前缀是 _SUBAGENT_RESOLVED_RES 的稳定
        # resolution 标记,两种 cause 的措辞都必须保留它。
        if notice.cause == "rollback":
            # 覆盖两种被回滚掉的解决路径:完成通知被回滚(不会重投)与
            # kill 确认被回滚(任务早已终止),措辞不预设是哪一种。
            preamble = (
                "Background subagent task(s) were already settled when the conversation "
                "was rolled back — no completion notification will arrive for them:"
            )
            lost_by = "was lost by the rollback"
        else:
            preamble = (
                "Background subagent task(s) did not survive the session restart — no "
                "completion notification will arrive for them:"
            )
            lost_by = "was lost by a restart"
        lines = []
        for task_id in task_ids:
            if self._resources.subagent_output_store.exists(self._slot.run.id, f"{task_id}.md"):
                lines.append(
                    f"- subagent task '{task_id}' {lost_by}, but its completed "
                    f"answer survived: read it at {subagent_uri(task_id)} instead of waiting."
                )
            else:
                lines.append(
                    f"- subagent task '{task_id}' {lost_by} before completing; "
                    "re-spawn the exploration if it is still needed."
                )
        return preamble + "\n" + "\n".join(lines)

    def ensure_reminder_invalidations(self, *, on_event: Callable[[Event], None] | None = None) -> None:
        # Direct resume may skip begin_turn. An open batch defers in the entry
        # point; the tool channel delivers the same invalidations after it closes.
        self.inject_runtime_reminders(invalidation_notices(self._slot.run.state.data), on_event=on_event)

    def collect_closed_batch(self, observations: Sequence[ToolObservation]) -> PendingReminders:
        """Fail-safe batch collector the runners wire into GraphEngine.

        Peeks only; GraphEngine injects the result and the marks run after the
        append. GraphEngine calls this only after all observations of a closed
        batch landed, before updating pending_tool_calls. This boundary also
        exists when autosave (and the checkpoint callback) is off, so it is where
        pending rollback-abandon audits reach history.
        """
        flush_abandon_notices(self._slot.run, tool_batch_complete=True)
        return self.collect_tool_batch_reminders(observations)

    def collect_summary_reminders(self) -> tuple[RuntimeReminder, ...]:
        """Fail-safe collector the runners wire into GraphEngine."""
        return collect_runtime_reminders(self.summary_reminder_providers)

    def has_pending_wake(self) -> bool:
        """True when a wake-capable notice source has something pending."""
        return notices_have_pending_wake(self.notice_sources)
