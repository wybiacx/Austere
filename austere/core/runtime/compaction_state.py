"""RunState flags that steer the context gate toward or away from compaction."""

from __future__ import annotations

from typing import Any

# Set by the engine when a summary actually lands in history; popped by the
# next gate pass. INVARIANT: the flag is only meaningful within one
# uninterrupted graph pass. Recording completion (not the gate's routing
# intent) keeps it truthful when the compact never runs (max_auto_steps, a
# user stop, a failed summarize call leave no flag), and new user input clears
# it — fresh input adds compactable material, so "the last compaction could
# not shrink the context" no longer follows (a manual compaction graph has no
# gate to consume it, so it would otherwise always leak into the next turn).
# The flag persists in RunState.data, so a crash between the summary and the
# gate resumes with the correct meaning.
COMPACT_COMPLETED_KEY = "compact_completed"
FORCE_COMPACT_KEY = "force_compact"


def mark_compact_completed(state: Any) -> None:
    state.data[COMPACT_COMPLETED_KEY] = True


def take_compact_completed(state: Any) -> bool:
    return bool(state.data.pop(COMPACT_COMPLETED_KEY, None))


def clear_compact_completed(state: Any) -> None:
    state.data.pop(COMPACT_COMPLETED_KEY, None)


def request_force_compact(state: Any) -> None:
    state.data[FORCE_COMPACT_KEY] = True


def is_force_compact_requested(state: Any) -> bool:
    return bool(state.data.get(FORCE_COMPACT_KEY))


def clear_force_compact(state: Any) -> None:
    state.data[FORCE_COMPACT_KEY] = False
