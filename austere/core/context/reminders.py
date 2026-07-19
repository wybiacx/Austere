from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItem, HistoryItemKind, HistoryStore
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.tools.contracts.observation import ToolObservation

logger = logging.getLogger(__name__)

SYSTEM_REMINDER_OPEN = "<system-reminder>"
SYSTEM_REMINDER_CLOSE = "</system-reminder>"


@dataclass(frozen=True)
class SystemReminder:
    """One runtime-injected reminder.

    ``name`` identifies the providing source (for audit and tests); ``content``
    is the raw text without the ``<system-reminder>`` tags. ``carry=False``
    marks a regenerable state projection (e.g. the task snapshot): compaction
    drops it instead of carrying a stale copy past the summary — the engine
    regenerates a fresh one there.
    """

    name: str
    content: str
    carry: bool = True


# Providers run once per user turn (in ``begin_turn``, after the user message
# is appended to history). They must be cheap and synchronous; idempotent
# clearing of a provider's own one-shot state is fine, anything beyond that is
# not. Returned reminders become ordinary history messages, so their position
# in the conversation never moves (prompt-cache friendly).
SystemReminderProvider = Callable[[], Sequence[SystemReminder]]

# Providers run once per tool observation, after the whole batch of
# observations lands in history (the reminder message must never sit between
# two tool results of the same batch — OpenAI-shaped APIs reject that). Same
# cheap/synchronous contract as SystemReminderProvider.
ToolReminderProvider = Callable[[ToolObservation], Sequence[SystemReminder]]


# Appended by the engine right after every summary it writes. The summary is
# a paraphrase; without this notice the model tends to cite pre-compaction
# code and command output from memory of the paraphrase alone.
COMPACTION_NOTICE = SystemReminder(
    name="compaction",
    content=(
        "The conversation before this point was compacted into the summary "
        "above. The summary is a paraphrase, not a transcript. Before citing "
        "specific code, file contents, or command output from before the "
        "compaction, re-read the file or re-run the check instead of relying "
        "on the paraphrase."
    ),
    carry=False,
)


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


def collect_tool_reminders(
    providers: Sequence[ToolReminderProvider],
    observation: ToolObservation,
) -> tuple[SystemReminder, ...]:
    """Run observation-triggered providers with the same fail-safe contract."""
    return collect_system_reminders([lambda provider=provider: provider(observation) for provider in providers])


# Display cap for a single dynamic field inside a reminder; the underlying
# data is untouched, only the rendering is bounded.
_REMINDER_VALUE_MAX_CHARS = 160

_CONTROL_CHARS = {code: " " for code in range(0x20)} | {0x7F: " "}


def sanitize_reminder_value(text: str) -> str:
    """Bound dynamic data embedded in reminder content.

    Reminder bodies embed data that ultimately derives from user or tool
    content (task subjects, owners, dependency ids). Left verbatim, a value
    could break the reminder's structure: ``</system-reminder>`` escapes the
    envelope, and a newline puts the rest of the value on its own line at the
    same textual level as the runtime's instruction lines. Tag delimiters are
    defused, control characters flatten to spaces (keeping the one-line-per-
    item format's boundary intact), and overlong values are truncated for
    display. Providers must run every dynamic field through this before
    composing reminder content.
    """
    sanitized = (
        text.replace(SYSTEM_REMINDER_OPEN, "[system-reminder]")
        .replace(SYSTEM_REMINDER_CLOSE, "[/system-reminder]")
        .translate(_CONTROL_CHARS)
    )
    if len(sanitized) > _REMINDER_VALUE_MAX_CHARS:
        sanitized = sanitized[: _REMINDER_VALUE_MAX_CHARS - 1] + "…"
    return sanitized


def render_system_reminders(reminders: Sequence[SystemReminder]) -> str:
    return "\n\n".join(f"{SYSTEM_REMINDER_OPEN}\n{reminder.content}\n{SYSTEM_REMINDER_CLOSE}" for reminder in reminders)


def system_reminder_message(reminders: Sequence[SystemReminder]) -> LLMMessage:
    return LLMMessage(role="user", content=[TextBlock(render_system_reminders(reminders))])


def append_split_reminders(
    history: HistoryStore,
    reminders: Sequence[SystemReminder],
    metadata: HistoryMetadata,
) -> None:
    """Append reminders as history messages, split by carry class.

    The no-carry flag is per-message metadata, so turn-scoped directives
    (``carry=True``) and regenerable projections (``carry=False``) must land
    in separate messages — compaction carries only the former. This is the
    single implementation for every injection point (begin_turn, the
    engine's tool-batch hook, crash replay), so the split semantics cannot
    silently diverge between them.
    """
    carried = [reminder for reminder in reminders if reminder.carry]
    regenerable = [reminder for reminder in reminders if not reminder.carry]
    if carried:
        history.append_message(
            system_reminder_message(carried),
            metadata=replace(metadata, system_reminder=True, system_reminder_no_carry=False),
        )
    if regenerable:
        history.append_message(
            system_reminder_message(regenerable),
            metadata=replace(metadata, system_reminder=True, system_reminder_no_carry=True),
        )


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
    never accumulate duplicate copies. Messages flagged
    ``system_reminder_no_carry`` (regenerable state projections: the
    compaction notice, the task snapshot) are never carried — a stale copy is
    worse than none, and the engine regenerates fresh ones behind the
    summary.
    """
    carried: list[LLMMessage] = []
    for item in items:
        if item.kind == HistoryItemKind.SUMMARY:
            carried.clear()
            continue
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        if item.metadata.system_reminder:
            if not item.metadata.system_reminder_no_carry:
                carried.append(item.content)
        elif item.content.role == "user":
            carried.clear()
    return tuple(carried)
