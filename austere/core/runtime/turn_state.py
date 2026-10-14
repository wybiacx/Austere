"""RunState transitions performed at run boundaries outside the graph engine."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from austere.core.runtime.human import clear_human_state, mark_human_input_ready


def reopen_for_input(state: Any, *, awaiting_human: bool) -> None:
    """Make the run runnable again after new input landed in history.

    `awaiting_human` must be read before the input is injected: a run paused at
    the human node resumes there with the input marked ready; any other run
    restarts from the graph entry.
    """
    state.done = False
    if awaiting_human:
        mark_human_input_ready(state)
        state.current_node = "human"
    else:
        clear_human_state(state)
        state.current_node = None


def enter_manual_compact(state: Any) -> None:
    state.done = False
    clear_human_state(state)
    state.current_node = "compact"


def drop_pending_tool_calls(state: Any, call_ids: Collection[str] | None = None) -> None:
    """Forget pending tool calls: all of them, or only those in `call_ids`."""
    if call_ids is None:
        state.pending_tool_calls = []
    else:
        state.pending_tool_calls = [call for call in state.pending_tool_calls if call.id not in call_ids]


def stop_after_recovery(state: Any) -> None:
    """End the run where crash recovery decided the graph must not continue."""
    state.pending_tool_calls = []
    state.current_node = None
    state.done = True
