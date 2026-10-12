"""Single entry point for user-role history writes.

Every path that appends a user-role message (real user input or runtime
reminders) goes through this module, so the shared rules live in one place:
the open-tool-batch deferral, carry splitting, history metadata, and the
append → mark → display order.

Deliberate exception: the engine's post-summary re-append (compaction notice,
carried reminders, regenerated projections) is context preservation, not a new
injection — it never marks, counts, or displays anything, so it stays in
``GraphEngine._persist_result``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from austere.core.context.history_metadata import HistoryMetadata, HostContext
from austere.core.context.history_store import HistoryStore
from austere.core.context.runtime_reminders import ReminderDisplayEvent, RuntimeReminder, append_split_reminders
from austere.core.llm.messages import LLMMessage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingReminders:
    """Reminders peeked for one injection, plus how to mark them consumed.

    ``marks`` run only after the reminders are in history: a failure before
    the append (a checkpoint write, an open tool batch) must leave every
    notification pending for a later channel. A source may contribute marks
    without reminders (a one-shot mailbox whose notice rendered empty) so its
    stash is still cleared at the same moment.
    """

    reminders: tuple[RuntimeReminder, ...] = ()
    marks: tuple[Callable[[], None], ...] = ()

    def __add__(self, other: PendingReminders) -> PendingReminders:
        return PendingReminders(self.reminders + other.reminders, self.marks + other.marks)


@dataclass(frozen=True)
class NoticeSource:
    """One registered source of one-shot notifications.

    ``peek`` must be side-effect free; the returned marks consume exactly what
    was peeked. ``has_pending`` is a cheap check (it must not build reminder
    content) and its presence makes the source able to open an idle wake turn.
    ``tool_channel=False`` keeps a source out of the tool-batch channel.
    """

    name: str
    peek: Callable[[], PendingReminders]
    has_pending: Callable[[], bool] | None = None
    tool_channel: bool = True


def collect_notices(
    sources: Iterable[NoticeSource],
    *,
    tool_channel: bool = False,
    raise_wake_failures: bool = False,
) -> PendingReminders:
    """Peek every source in registration order (fail-safe per source).

    ``raise_wake_failures`` is for the idle wake: there the wake-capable
    sources are the turn's only reason to exist, so skipping a failed one
    would open an empty turn — and, since nothing gets marked, re-wake into
    another one. Their failures propagate instead (nothing is written or
    marked); other sources stay fail-safe.
    """
    collected = PendingReminders()
    for source in sources:
        if tool_channel and not source.tool_channel:
            continue
        try:
            pending = source.peek()
        except Exception:
            if raise_wake_failures and source.has_pending is not None:
                raise
            logger.exception("notice source %s failed; skipping", source.name)
            continue
        reminders = tuple(reminder for reminder in pending.reminders if reminder.content.strip())
        collected += PendingReminders(reminders, pending.marks)
    return collected


def has_pending_wake(sources: Iterable[NoticeSource]) -> bool:
    """True when any wake-capable source has something pending (fail-safe)."""
    for source in sources:
        if source.has_pending is None:
            continue
        try:
            if source.has_pending():
                return True
        except Exception:
            logger.exception("notice source %s pending check failed; skipping", source.name)
    return False


def inject_user_message(
    history: HistoryStore,
    message: LLMMessage,
    *,
    run_id: str,
    steer: bool = False,
    host_context: Sequence[HostContext] = (),
    display_event: ReminderDisplayEvent | None = None,
    display: Callable[[ReminderDisplayEvent], None] | None = None,
) -> None:
    """Append real user input (attachments already ingested by the caller).

    ``steer=True`` marks input added to the still-running turn; such a
    message must only be injected at a closed tool batch (the caller's
    boundary guarantees it). ``host_context`` records the structured context
    the caller already rendered into ``message``. ``display_event`` is emitted
    after the append, fail-safe, under the same rule as reminder display events.
    """
    history.append_message(
        message, metadata=HistoryMetadata(run_id=run_id, steer=steer, host_context=tuple(host_context))
    )
    if display is not None and display_event is not None:
        try:
            display(display_event)
        except Exception:
            logger.exception("user message display event emission failed")


def inject_reminders(
    history: HistoryStore,
    pending: PendingReminders,
    *,
    run_id: str,
    batch_open: bool,
    extra: HistoryMetadata | None = None,
    display: Callable[[ReminderDisplayEvent], None] | None = None,
) -> bool:
    """Append reminders, then mark them consumed, then emit display events.

    Returns False — writing, marking and displaying nothing — while an
    assistant tool batch is still open: a user-role message between a
    ``tool_calls`` message and its results is rejected by OpenAI-shaped APIs.
    The caller keeps the notifications pending (its own mailbox or the source
    itself) for the batch-closing channel. ``batch_open`` is explicit because
    the engine injects before it updates ``pending_tool_calls``.

    Marks and display callbacks are fail-safe individually: once the notice
    is in history a broken bookkeeping or UI callback must not undo it or
    block the remaining ones.
    """
    if batch_open:
        return False
    if pending.reminders:
        append_split_reminders(history, pending.reminders, HistoryMetadata(run_id=run_id).merge(extra))
    for mark in pending.marks:
        try:
            mark()
        except Exception:
            logger.exception("reminder mark callback failed")
    if display is not None:
        _emit_display_events(pending.reminders, display)
    return True


def _emit_display_events(
    reminders: Sequence[RuntimeReminder],
    display: Callable[[ReminderDisplayEvent], None],
) -> None:
    for reminder in reminders:
        if reminder.display_event is None:
            continue
        try:
            display(reminder.display_event)
        except Exception:
            logger.exception("reminder display event emission failed")
