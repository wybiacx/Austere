from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItem, HistoryItemKind, HistoryStore
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.tools.contracts.observation import ToolObservation

logger = logging.getLogger(__name__)

RUNTIME_REMINDER_OPEN = "<runtime-reminder>"
RUNTIME_REMINDER_CLOSE = "</runtime-reminder>"


@dataclass(frozen=True)
class ReminderDisplayEvent:
    """UI event the injection point should emit once this reminder lands in
    history.

    ``kind`` holds the ``EventKind`` string value, not the enum —
    ``core.context`` must not grow a reverse dependency on ``core.runtime``;
    the emitting side restores it with ``EventKind(kind)``. Emission happens
    strictly after the reminder is appended (the model-side notice is already
    established), and an emission failure must never affect the injection.
    """

    kind: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class RuntimeReminder:
    """One runtime-injected reminder.

    ``name`` identifies the providing source (for audit and tests); ``content``
    is the raw text without the ``<runtime-reminder>`` tags. ``carry=False``
    marks a regenerable state projection (e.g. the task snapshot): compaction
    drops it instead of carrying a stale copy past the summary — the engine
    regenerates a fresh one there. ``display_event`` optionally names a UI
    event the injection point emits after appending the reminder; the
    collect/append/carry helpers never read it.
    """

    name: str
    content: str
    carry: bool = True
    display_event: ReminderDisplayEvent | None = None


# Providers run once per user turn (in ``begin_turn``, after the user message
# is appended to history). They must be cheap and synchronous; idempotent
# clearing of a provider's own one-shot state is fine, anything beyond that is
# not. Returned reminders become ordinary history messages, so their position
# in the conversation never moves (prompt-cache friendly).
RuntimeReminderProvider = Callable[[], Sequence[RuntimeReminder]]

# Providers run once per tool observation, after the whole batch of
# observations lands in history (the reminder message must never sit between
# two tool results of the same batch — OpenAI-shaped APIs reject that). Same
# cheap/synchronous contract as RuntimeReminderProvider.
ToolReminderProvider = Callable[[ToolObservation], Sequence[RuntimeReminder]]


# Appended by the engine right after every summary it writes. The summary is
# a paraphrase; without this notice the model tends to cite pre-compaction
# code and command output from memory of the paraphrase alone.
COMPACTION_NOTICE = RuntimeReminder(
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


def collect_runtime_reminders(providers: Sequence[RuntimeReminderProvider]) -> tuple[RuntimeReminder, ...]:
    """Run providers fail-safe and drop empty-content reminders.

    Reminders are advisory: a throwing provider is logged and skipped so it
    can never break turn setup.
    """
    collected: list[RuntimeReminder] = []
    for provider in providers:
        try:
            reminders = provider()
        except Exception:
            logger.exception("runtime reminder provider failed; skipping")
            continue
        collected.extend(reminder for reminder in reminders if reminder.content.strip())
    return tuple(collected)


def collect_tool_reminders(
    providers: Sequence[ToolReminderProvider],
    observation: ToolObservation,
) -> tuple[RuntimeReminder, ...]:
    """Run observation-triggered providers with the same fail-safe contract."""
    return collect_runtime_reminders([lambda provider=provider: provider(observation) for provider in providers])


# Display cap for a single dynamic field inside a reminder; the underlying
# data is untouched, only the rendering is bounded.
_REMINDER_VALUE_MAX_CHARS = 160

_CONTROL_CHARS = {code: " " for code in range(0x20)} | {0x7F: " "}


def sanitize_reminder_value(text: str) -> str:
    """Bound dynamic data embedded in reminder content.

    Reminder bodies embed data that ultimately derives from user or tool
    content (task subjects, owners, dependency ids). Left verbatim, a value
    could break the reminder's structure: ``</runtime-reminder>`` escapes the
    envelope, and a newline puts the rest of the value on its own line at the
    same textual level as the runtime's instruction lines. Tag delimiters are
    defused, control characters flatten to spaces (keeping the one-line-per-
    item format's boundary intact), and overlong values are truncated for
    display. Providers must run every dynamic field through this before
    composing reminder content.
    """
    sanitized = (
        text.replace(RUNTIME_REMINDER_OPEN, "[runtime-reminder]")
        .replace(RUNTIME_REMINDER_CLOSE, "[/runtime-reminder]")
        .translate(_CONTROL_CHARS)
    )
    if len(sanitized) > _REMINDER_VALUE_MAX_CHARS:
        sanitized = sanitized[: _REMINDER_VALUE_MAX_CHARS - 1] + "…"
    return sanitized


def defuse_reminder_tags(text: str) -> str:
    """Neutralize envelope delimiters in a multi-line reminder body.

    For document-sized payloads (a subagent's full answer) where
    ``sanitize_reminder_value`` is wrong twice over: its display truncation
    would destroy the content, and flattening newlines would destroy the
    formatting. Only the envelope integrity is enforced here — the body is
    otherwise carried verbatim.
    """
    return text.replace(RUNTIME_REMINDER_OPEN, "[runtime-reminder]").replace(
        RUNTIME_REMINDER_CLOSE, "[/runtime-reminder]"
    )


def render_runtime_reminders(reminders: Sequence[RuntimeReminder]) -> str:
    return "\n\n".join(
        f"{RUNTIME_REMINDER_OPEN}\n{reminder.content}\n{RUNTIME_REMINDER_CLOSE}" for reminder in reminders
    )


def runtime_reminder_message(reminders: Sequence[RuntimeReminder]) -> LLMMessage:
    return LLMMessage(role="user", content=[TextBlock(render_runtime_reminders(reminders))])


def append_split_reminders(
    history: HistoryStore,
    reminders: Sequence[RuntimeReminder],
    metadata: HistoryMetadata,
) -> None:
    """Append reminders as history messages, split by carry class.

    The no-carry flag is per-message metadata, so turn-scoped directives
    (``carry=True``) and regenerable projections (``carry=False``) must land
    in separate messages — compaction carries only the former. Called only
    by the user_injection entry point (``inject_reminders``), so the split
    semantics cannot silently diverge between injection points.
    """
    carried = [reminder for reminder in reminders if reminder.carry]
    regenerable = [reminder for reminder in reminders if not reminder.carry]
    if carried:
        history.append_message(
            runtime_reminder_message(carried),
            metadata=replace(metadata, runtime_reminder=True, runtime_reminder_no_carry=False),
        )
    if regenerable:
        history.append_message(
            runtime_reminder_message(regenerable),
            metadata=replace(metadata, runtime_reminder=True, runtime_reminder_no_carry=True),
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
    never accumulate duplicate copies. A steer message is real user input
    added to the same turn, so it does not reset. Messages flagged
    ``runtime_reminder_no_carry`` (regenerable state projections: the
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
        if item.metadata.runtime_reminder:
            if not item.metadata.runtime_reminder_no_carry:
                carried.append(item.content)
        elif item.content.role == "user" and not item.metadata.steer:
            carried.clear()
    return tuple(carried)
