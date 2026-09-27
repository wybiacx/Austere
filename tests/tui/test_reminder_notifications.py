from __future__ import annotations

import pytest

from austere.app.views import ReplayEvent, build_replay_view
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.tui import display
from austere.tui.stream import on_event_v2
from austere.tui.stream.replay import print_run_replay


def _event(kind, *, step_id="", payload=None):
    return Event(
        run_id="run-1",
        step_id=step_id,
        node_id="tools" if step_id else "",
        kind=kind,
        payload=payload
        if payload is not None
        else {
            "reminders": [
                {
                    "id": "abc123",
                    "message": "Check deploy [pending]",
                    "notifications_delivered": 1,
                    "max_notifications": 3,
                    "reason": "restart",
                }
            ],
        },
    )


@pytest.mark.parametrize("kind", [EventKind.REMINDER_DUE, EventKind.REMINDER_INVALIDATED])
def test_reminder_notice_renders_literal_content_and_counts(recording_console, kind):
    display.get_display().note_transcript_text()
    on_event_v2(_event(kind))
    out = recording_console.export_text()
    assert out.splitlines()[0].strip() == ""
    assert "abc123" in out
    assert "1/3" in out
    assert "Check deploy [pending]" in out
    assert ("no longer active" in out) == (kind == EventKind.REMINDER_INVALIDATED)


@pytest.mark.parametrize("kind", [EventKind.REMINDER_DUE, EventKind.REMINDER_INVALIDATED])
@pytest.mark.parametrize("step_id", ["", "step-1"])
def test_reminder_only_replay_keeps_semantic_events(recording_console, kind, step_id):
    run = Run(id="run-1", history=HistoryStore())
    event = _event(kind, step_id=step_id)
    run.events.append(event)
    view = build_replay_view(run)
    assert view.event_backed
    assert [entry.event for entry in view.entries if isinstance(entry, ReplayEvent)] == [event]
    print_run_replay(view)
    assert "Check deploy [pending]" in recording_console.export_text()


def test_new_due_fields_are_preserved_without_changing_replay_layout(recording_console):
    event = _event(EventKind.REMINDER_DUE)
    row = event.payload["reminders"][0]
    row.update(
        scheduled_due_at="2026-09-27T15:30:00+08:00",
        delivered_at="2026-09-27T15:35:00+08:00",
        is_final=False,
    )
    run = Run(id="run-1", history=HistoryStore())
    run.events.append(event)
    view = build_replay_view(run)
    replayed = next(entry.event for entry in view.entries if isinstance(entry, ReplayEvent))
    assert replayed.payload["reminders"][0] == row
    print_run_replay(view)
    out = recording_console.export_text()
    assert "Reminder abc123 (1/3): Check deploy [pending]" in out
    assert "2026-09-27" not in out


@pytest.mark.parametrize(
    "payload",
    [{}, {"reminders": "bad"}, {"reminders": [None, {}, {"message": "bad", "max_notifications": []}]}],
)
def test_malformed_reminder_payload_does_not_crash(recording_console, payload):
    on_event_v2(_event(EventKind.REMINDER_DUE, payload=payload))
    assert "Reminder" not in recording_console.export_text()
