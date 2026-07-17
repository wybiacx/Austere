from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from austere.core.context.history_store import HistoryItem, HistoryItemKind
from austere.core.llm.messages import LLMMessage, TextBlock

logger = logging.getLogger(__name__)

SYSTEM_REMINDER_OPEN = "<system-reminder>"
SYSTEM_REMINDER_CLOSE = "</system-reminder>"


@dataclass(frozen=True)
class SystemReminder:
    """One runtime-injected reminder.

    ``name`` identifies the providing source (for audit and tests); ``content``
    is the raw text without the ``<system-reminder>`` tags.
    """

    name: str
    content: str


# Providers run once per user turn (in ``begin_turn``, after the user message
# is appended to history). They must be cheap, synchronous, and side-effect
# free; returned reminders become ordinary history messages, so their position
# in the conversation never moves (prompt-cache friendly).
SystemReminderProvider = Callable[[], Sequence[SystemReminder]]


def collect_system_reminders(providers: Sequence[SystemReminderProvider]) -> tuple[SystemReminder, ...]:
    """Run providers fail-safe and drop empty-content reminders.

    Reminders are advisory: a throwing provider is logged and skipped so it
    can never break turn setup.
    """
    collected: list[SystemReminder] = []
    for provider in providers:
        try:
            reminders = provider()
        except Exception:
            logger.exception("system reminder provider failed; skipping")
            continue
        collected.extend(reminder for reminder in reminders if reminder.content.strip())
    return tuple(collected)


def render_system_reminders(reminders: Sequence[SystemReminder]) -> str:
    return "\n\n".join(f"{SYSTEM_REMINDER_OPEN}\n{reminder.content}\n{SYSTEM_REMINDER_CLOSE}" for reminder in reminders)


def system_reminder_message(reminders: Sequence[SystemReminder]) -> LLMMessage:
    return LLMMessage(role="user", content=[TextBlock(render_system_reminders(reminders))])


def carried_reminder_messages(items: Iterable[HistoryItem]) -> tuple[LLMMessage, ...]:
    """Reminder messages that belong to the still-open turn.

    Compaction replaces everything before the new summary with a paraphrase
    that deliberately excludes reminders, and projection reads only items
    after the latest summary — without a carry, the current turn's reminders
    would silently vanish mid-turn. The engine re-appends these after the
    summary it writes.

    A real (non-reminder) user message closes the previous turn, and a
    summary marks that any earlier current reminders were already carried
    past it — both reset the collection, so repeated same-turn compactions
    never accumulate duplicate copies.
    """
    carried: list[LLMMessage] = []
    for item in items:
        if item.kind == HistoryItemKind.SUMMARY:
            carried.clear()
            continue
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        if item.metadata.system_reminder:
            carried.append(item.content)
        elif item.content.role == "user":
            carried.clear()
    return tuple(carried)
