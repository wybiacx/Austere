from __future__ import annotations

import asyncio
from types import SimpleNamespace

from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter


def test_supports_background_wake_requires_running_controller():
    frontend = TerminalAdapter(PolicySet())
    assert frontend.supports_background_wake is False

    frontend._controller = SimpleNamespace(running=False)
    assert frontend.supports_background_wake is False
    frontend._controller = SimpleNamespace(running=True)
    assert frontend.supports_background_wake is True


def test_wake_turn_display_pairs_turn_boundary_and_clears_stale_esc(recording_console):
    frontend = TerminalAdapter(PolicySet())
    stop_event = asyncio.Event()
    stop_event.set()  # stale Esc pressed while idle
    frontend._controller = SimpleNamespace(
        running=True, stop_event=stop_event, invalidate=lambda: None
    )

    frontend.begin_wake_turn_display()

    assert frontend._turn_active is True
    # The stale idle Esc must not insta-stop the wake turn.
    assert not stop_event.is_set()

    frontend.end_wake_turn_display()
    assert frontend._turn_active is False


def test_background_task_notified_event_renders_wake_bubble(recording_console):
    from austere.core.runtime.event import Event, EventKind

    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        Event(
            run_id="run-1",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload={"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]},
        )
    )

    printed = recording_console.export_text()
    assert printed.startswith("●")
    assert "abc" in printed
    assert "sleep 5" in printed
    assert "exit 0" in printed
