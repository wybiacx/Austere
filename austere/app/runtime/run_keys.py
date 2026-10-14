"""RunState.data keys owned by the app layer, and the only code that writes them.

Core-defined keys go through the core helpers (austere.core.runtime.*); these
are the app's own: which graph a resume continues in, and the rollback
abandon audit that must survive a snapshot until it can be delivered.
"""

from __future__ import annotations

from typing import Any

from austere.core.context import PendingReminders, RuntimeReminder, inject_reminders
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.runtime.run import Run

RESUME_GRAPH_KEY = "resume_graph"
_LEGACY_ACTIVE_GRAPH_KEY = "active_graph"
MANUAL_COMPACT_GRAPH = "manual_compact"
ABANDON_NOTICES_KEY = "_rollback_abandon_notices"


def is_resume_graph(state: Any, graph_name: str) -> bool:
    data = state.data
    return data.get(RESUME_GRAPH_KEY) == graph_name or data.get(_LEGACY_ACTIVE_GRAPH_KEY) == graph_name


def set_resume_graph(state: Any, graph_name: str) -> None:
    state.data[RESUME_GRAPH_KEY] = graph_name


def clear_resume_graph(state: Any, graph_name: str | None = None) -> None:
    if graph_name is None or is_resume_graph(state, graph_name):
        state.data.pop(RESUME_GRAPH_KEY, None)
        state.data.pop(_LEGACY_ACTIVE_GRAPH_KEY, None)


def stash_abandon_notice(state: Any, text: str) -> None:
    state.data.setdefault(ABANDON_NOTICES_KEY, []).append(text)


def flush_abandon_notices(run: Run, *, tool_batch_complete: bool = False) -> None:
    """Append the durable audit only once the assistant/tool batch is closed.

    The mailbox lives in run state (it must survive the snapshot), so this
    works on a Run, not the runtime; one message per notice.
    """
    notices = run.state.data.get(ABANDON_NOTICES_KEY, ())
    batch_open = bool(run.state.pending_tool_calls) and not tool_batch_complete
    for text in notices:
        if not inject_reminders(
            run.history,
            PendingReminders((RuntimeReminder("rollback_recovery", text),)),
            run_id=run.id,
            batch_open=batch_open,
            extra=HistoryMetadata(source="rollback_recovery", reason="abandoned"),
        ):
            return
    run.state.data.pop(ABANDON_NOTICES_KEY, None)
