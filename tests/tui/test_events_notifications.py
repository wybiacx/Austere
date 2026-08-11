from __future__ import annotations

from austere.core.runtime.event import Event, EventKind
from austere.tui import display as v2_display
from austere.tui.events import on_event_v2
from tests.helpers.tui_events import _bullet_triplet, _event


def _background_notified_event(payload) -> Event:
    return Event(
        run_id="run-1",
        step_id="",
        node_id="",
        kind=EventKind.BACKGROUND_TASK_NOTIFIED,
        payload=payload,
    )


def test_background_task_notified_renders_wake_bubble(recording_console):
    on_event_v2(_background_notified_event({"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]}))
    out = recording_console.export_text()
    assert out.startswith("●")
    assert "Background task 'abc'" in out
    assert "sleep 5" in out
    assert "exit 0" in out


def test_background_task_notified_supplies_leading_gap_after_text_tail(recording_console):
    v2_display.get_display().note_transcript_text()
    on_event_v2(_background_notified_event({"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]}))
    # One separating blank between the blank-less text tail and the bubble;
    # with an empty tail (previous test) the bubble starts at column one.
    lines = recording_console.export_text().splitlines()
    assert lines[0].strip() == ""
    assert lines[1].startswith("●")


def test_background_task_notified_tolerates_malformed_payload(recording_console):
    # Old or foreign payloads degrade gracefully, never a crash: missing or
    # non-list tasks hit the no-task fallback line; non-dict entries are
    # skipped and bad field types fall back to defaults.
    on_event_v2(_background_notified_event({}))
    on_event_v2(_background_notified_event({"tasks": "nope"}))
    out = recording_console.export_text()
    assert out.count("background task finished") == 2

    on_event_v2(_background_notified_event({"tasks": [None, {"exit_code": "boom"}]}))
    assert "exit 0" in recording_console.export_text()


def test_subagent_task_notified_renders_completion_blocks(recording_console):
    from austere.tui.theme import PALETTE

    on_event_v2(
        _event(
            EventKind.SUBAGENT_TASK_NOTIFIED,
            node_id="",
            tasks=[
                {
                    "task_id": "ab12cd34ef56",
                    "status": "completed",
                    "uri": "austere://subagent/ab12cd34ef56.md",
                    "task": "摸清路径处理",
                    "summary": "paths.py:88 _resolve() is the single funnel",
                    "cost": {"model": "mini", "steps": 9, "tool_calls": 3, "duration_ms": 41000},
                },
            ],
        )
    )

    assert _bullet_triplet(recording_console).hex == PALETTE["success"]
    out = recording_console.export_text()
    lines = [line for line in out.splitlines() if line.strip()]
    # The label rides the head, in the same slot and order as the sync merged
    # block — `task` here is the registry's brief (the model's task_summary),
    # never the delegated task text.
    assert "Explore · 摸清路径处理 · task ab12cd34ef56 · mini · 9 steps · 3 tools · 41s" in lines[0]
    assert "⎿ paths.py:88" in out
    assert "austere://subagent/ab12cd34ef56.md" in out


def test_subagent_task_notified_failure_is_loud_and_malformed_entries_skip(recording_console):
    from austere.tui.theme import PALETTE

    on_event_v2(
        _event(
            EventKind.SUBAGENT_TASK_NOTIFIED,
            node_id="",
            tasks=[
                "garbage-entry",
                {
                    "task_id": "ab12cd34ef56",
                    "status": "timeout",
                    "uri": "austere://subagent/ab12cd34ef56.md",
                    "task": "big survey",
                    "summary": "[subagent timed out: wall-clock limit 600s]",
                    "cost": {},
                },
            ],
        )
    )

    assert _bullet_triplet(recording_console).hex == PALETTE["danger"]
    out = recording_console.export_text()
    assert "timeout" in out
    assert "[subagent timed out" in out
