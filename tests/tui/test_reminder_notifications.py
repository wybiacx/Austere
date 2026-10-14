from __future__ import annotations

import pytest

from austere.app.replay import ReplayEvent, build_replay_view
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


def test_due_fields_are_preserved_and_only_delivery_time_is_displayed(recording_console):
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
    assert "Reminder abc123" in out and "1/3 delivered" in out
    assert "Check deploy [pending]" in out
    assert "Delivered: 2026-09-27T15:35:00+08:00" in out
    assert "2026-09-27T15:30:00+08:00" not in out
    assert "final notification" not in out


@pytest.mark.parametrize(
    "payload",
    [{}, {"reminders": "bad"}, {"reminders": [None, {}, {"message": "bad", "max_notifications": []}]}],
)
def test_malformed_reminder_payload_does_not_crash(recording_console, payload):
    on_event_v2(_event(EventKind.REMINDER_DUE, payload=payload))
    assert "Reminder" not in recording_console.export_text()


@pytest.mark.parametrize(
    ("fields", "final"),
    [
        ({"notifications_delivered": 1, "max_notifications": 1, "is_final": True}, True),
        ({"notifications_delivered": 3, "max_notifications": 3, "is_final": True}, True),
        ({"notifications_delivered": 3, "max_notifications": 3}, True),
        ({"notifications_delivered": 1, "max_notifications": 3}, False),
        ({"notifications_delivered": 3, "max_notifications": 3, "is_final": False}, False),
        ({"notifications_delivered": 3, "max_notifications": 3, "is_final": "bad"}, False),
    ],
)
def test_final_notice_and_old_event_fallback(recording_console, fields, final):
    event = _event(EventKind.REMINDER_DUE)
    event.payload["reminders"][0].update(fields)
    on_event_v2(event)
    out = recording_console.export_text()
    assert ("final notification" in out) == final
    assert "Delivered:" not in out


@pytest.mark.parametrize("count", [True, 1.5, float("inf"), None, [], "bad", -1])
def test_invalid_counts_cannot_create_a_final_notice(recording_console, count):
    event = _event(EventKind.REMINDER_DUE)
    event.payload["reminders"][0].update(notifications_delivered=count, max_notifications=1)
    on_event_v2(event)
    assert "Reminder" not in recording_console.export_text()


def test_missing_counts_do_not_invent_a_final_notice(recording_console):
    on_event_v2(_event(EventKind.REMINDER_DUE, payload={"reminders": [{"id": "old", "message": "Still visible"}]}))
    out = recording_console.export_text()
    assert "Still visible" in out
    assert "final notification" not in out


@pytest.mark.parametrize(
    ("reason", "label"),
    [("restart", "Session restored"), ("rollback", "Session rolled back"), ("unknown", "No further notifications")],
)
def test_invalidated_has_reason_and_never_looks_like_final_delivery(recording_console, reason, label):
    event = _event(EventKind.REMINDER_INVALIDATED)
    event.payload["reminders"][0].update(reason=reason, is_final=True, delivered_at="SHOULD-NOT-SHOW")
    on_event_v2(event)
    out = recording_console.export_text()
    assert label in out
    assert "no longer active" in out
    assert "final notification" not in out
    assert "SHOULD-NOT-SHOW" not in out


@pytest.mark.parametrize("width", [40, 80, 120])
def test_notice_preserves_full_multiline_literal_body(recording_console, width):
    recording_console.width = width
    message = "检查 [pending] " * 100 + "\nEND-OF-MESSAGE"
    event = _event(EventKind.REMINDER_DUE)
    event.payload["reminders"][0]["message"] = message
    on_event_v2(event)
    out = recording_console.export_text()
    assert "END-OF-MESSAGE" in out and "[pending]" in out
    assert "…" not in out


@pytest.mark.parametrize("kind", [EventKind.REMINDER_DUE, EventKind.REMINDER_INVALIDATED])
def test_notice_uses_block_margin_marker_and_body_style(recording_console, kind):
    from austere.tui.theme import GLYPHS, PALETTE

    on_event_v2(_event(kind))
    out = recording_console.export_text(clear=False)
    head = next(line for line in out.splitlines() if "Reminder abc123" in line)
    assert GLYPHS["response_prefix"] in head
    assert head.index("Reminder") > 0
    body = [segment for segment in recording_console._record_buffer if "Check deploy" in segment.text]
    assert body and all(segment.style.color.name == "default" for segment in body)
    markers = [
        segment for segment in recording_console._record_buffer if segment.text.strip() == GLYPHS["response_prefix"]
    ]
    expected = "warning" if kind == EventKind.REMINDER_INVALIDATED else "success"
    assert any(segment.style.color.name == PALETTE[expected] for segment in markers)


@pytest.mark.parametrize("preceding", ["text", "tool", "read"])
def test_multiple_notices_separate_from_adjacent_content(recording_console, preceding):
    from rich.text import Text

    from austere.tui.stream import flush_event_stream_v2
    from austere.tui.stream.commit import print_tool_renderable
    from tests.helpers.tui_events import _event as tool_event

    if preceding == "text":
        recording_console.print("Before notification")
        display.get_display().note_transcript_text()
    elif preceding == "tool":
        print_tool_renderable(Text("Before notification"), bullet_style="success")
    else:
        payload = {"tool_call_id": "read-1", "name": "read_file", "arguments": {"file_path": "before.py"}}
        on_event_v2(tool_event(EventKind.TOOL_CALL_STARTED, **payload))
        on_event_v2(tool_event(EventKind.TOOL_CALL_COMPLETED, **payload, status="ok", text="body"))
    event = _event(EventKind.REMINDER_DUE)
    event.payload["reminders"].append({**event.payload["reminders"][0], "id": "second", "message": "Second body"})
    on_event_v2(event)
    print_tool_renderable(Text("After notification"), bullet_style="success")
    flush_event_stream_v2()
    lines = recording_console.export_text().splitlines()
    heads = [
        n
        for n, line in enumerate(lines)
        if "Reminder abc123" in line or "Reminder second" in line or "After notification" in line
    ]
    assert len(heads) == 3
    for n in heads:
        assert n > 1 and not lines[n - 1].strip()
        assert lines[n - 2].strip(), "blocks should have exactly one separating blank"
