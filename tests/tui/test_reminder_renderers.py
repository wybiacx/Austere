from __future__ import annotations

import json

import pytest

from austere.app.replay import build_replay_view
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.tui.stream import flush_event_stream_v2, on_event_v2
from austere.tui.stream.replay import print_run_replay
from austere.tui.tools import ToolRenderContext, get_renderer
from tests.helpers.tui_events import _event
from tests.helpers.tui_tool_renderers import _render_to_text


def _record(**changes):
    return {
        "id": "abc123",
        "message": "检查部署 [pending]\nConfirm health",
        "delay_seconds": 60,
        "max_notifications": 3,
        "notifications_delivered": 1,
        "status": "active",
        "next_due_at": "2026-09-27T16:02:00+08:00",
        **changes,
    }


def _result(name, value, *, prefix=""):
    return ToolRenderContext(name=name, status="ok", result_text=prefix + json.dumps(value, ensure_ascii=False))


@pytest.mark.parametrize("name", ["reminder_create", "reminder_list", "reminder_cancel"])
def test_reminder_renderers_registered(name):
    renderer = get_renderer(name)
    assert renderer.name == name
    assert renderer.result_supersedes_call


@pytest.mark.parametrize("prefix", ["", "Model-facing instructions.\n"])
def test_create_shows_structured_record_not_model_instructions(recording_console, prefix):
    ctx = _result("reminder_create", _record(), prefix=prefix)
    out = _render_to_text(recording_console, get_renderer(ctx.name).render_result(ctx))
    for value in ("abc123", "created", "1/3 delivered", "Next due:", "2026-09-27T16:02:00+08:00", "[pending]"):
        assert value in out
    assert "this session only" in out
    assert "Model-facing" not in out
    assert "notifications_delivered" not in out


@pytest.mark.parametrize("size", [0, 1, 5, 6, 50])
def test_list_caps_records_with_exact_omitted_count(recording_console, size):
    records = [_record(id=f"rem-{n}", pending=n == 0) for n in range(size)]
    ctx = _result("reminder_list", records)
    out = _render_to_text(recording_console, get_renderer(ctx.name).render_result(ctx))
    assert f"{size} reminder" in out
    for n in range(min(size, 5)):
        assert f"rem-{n}" in out
    assert "rem-5" not in out
    if size > 5:
        assert f"{size - 5} more reminder" in out
    else:
        assert "more reminder" not in out
    if size:
        assert "due, awaiting delivery" in out
    else:
        assert "No active reminders." in out


@pytest.mark.parametrize("status", ["canceled", "completed", "invalidated"])
def test_cancel_reports_actual_record_state(recording_console, status):
    ctx = _result("reminder_cancel", _record(status=status, next_due_at=None))
    out = _render_to_text(recording_console, get_renderer(ctx.name).render_result(ctx))
    assert ("no longer active" if status == "invalidated" else status) in out
    if status != "canceled":
        assert "canceled" not in out
    assert "abc123" in out
    assert "Next due:" not in out
    assert "null" not in out


@pytest.mark.parametrize("name", ["reminder_create", "reminder_list", "reminder_cancel"])
def test_errors_remain_visible(recording_console, name):
    ctx = ToolRenderContext(
        name=name, status="error", result_text="Unknown reminder.", arguments={"reminder_id": "bad-id"}
    )
    renderer = get_renderer(name)
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert "error" in out and "Unknown reminder." in out and "bad-id" in out
    assert renderer.result_bullet_style(ctx) == "danger"


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        [],
        {"id": "bad"},
        _record(delay_seconds=True),
        _record(pending=[]),
        _record(status=[]),
        _record(next_due_at=123),
    ],
)
def test_malformed_records_fall_back_without_crashing(recording_console, value):
    ctx = _result("reminder_cancel", value)
    out = _render_to_text(recording_console, get_renderer(ctx.name).render_result(ctx))
    assert "ReminderCancel" in out
    assert json.dumps(value, ensure_ascii=False)[:10] in out


@pytest.mark.parametrize("name", ["reminder_create", "reminder_list", "reminder_cancel"])
@pytest.mark.parametrize("text", ["", " ", "not JSON", "instructions\ninvalid JSON"])
def test_unrecognized_or_empty_result_remains_visible(recording_console, name, text):
    ctx = ToolRenderContext(name=name, status="ok", result_text=text)
    out = _render_to_text(recording_console, get_renderer(name).render_result(ctx))
    assert "Reminder" in out
    assert "created" not in out
    assert ("Result details unavailable." if not text.strip() else text.splitlines()[-1]) in out


def test_invalid_list_row_does_not_disappear(recording_console):
    ctx = _result("reminder_list", [{"id": "broken-row"}])
    out = _render_to_text(recording_console, get_renderer(ctx.name).render_result(ctx))
    assert "broken-row" in out


@pytest.mark.parametrize("width", [40, 80, 120])
@pytest.mark.parametrize("name", ["reminder_create", "reminder_list"])
def test_long_message_cannot_hide_metadata(recording_console, width, name):
    recording_console.width = width
    record = _record(message="很长的提醒内容" * 180 + "END-OF-MESSAGE")
    ctx = _result(name, [record] if name == "reminder_list" else record)
    out = _render_to_text(recording_console, get_renderer(name).render_result(ctx))
    assert "abc123" in out and "1/3 delivered" in out and "Next due:" in out
    # Metadata may wrap, but unlike the message it must not be cropped.
    joined = "".join(out.split())
    assert "2026-09-27T16:02:00+08:00" in joined
    assert "END-OF-MESSAGE" not in out
    assert "…" in out


@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize("name", ["reminder_create", "reminder_list", "reminder_cancel"])
def test_completed_tool_is_one_block_live_and_replay(recording_console, replay, name):
    record = _record(status="canceled", next_due_at=None) if name == "reminder_cancel" else _record()
    ctx = _result(name, [record] if name == "reminder_list" else record)
    payload = {"tool_call_id": "call-1", "name": name, "arguments": {"message": "preview", "reminder_id": "abc123"}}
    events = [
        _event(EventKind.TOOL_CALL_STARTED, **payload),
        _event(EventKind.POLICY_DECIDED, **payload, decision="allow"),
        _event(EventKind.TOOL_CALL_COMPLETED, **payload, status="ok", text=ctx.result_text),
    ]
    if replay:
        run = Run(id="run-1", history=HistoryStore())
        run.events.extend(events)
        print_run_replay(build_replay_view(run))
    else:
        for event in events:
            on_event_v2(event)
        flush_event_stream_v2()
    out = recording_console.export_text()
    label = {"reminder_create": "ReminderCreate", "reminder_list": "ReminderList", "reminder_cancel": "ReminderCancel"}[
        name
    ]
    assert out.count(label) == 1
    assert "preview" not in out


@pytest.mark.parametrize("outcome", ["interrupted", "denied"])
def test_incomplete_calls_still_have_a_visible_trace(recording_console, outcome):
    payload = {"tool_call_id": "call-1", "name": "reminder_cancel", "arguments": {"reminder_id": "abc123"}}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, **payload))
    on_event_v2(_event(EventKind.POLICY_DECIDED, **payload, decision="allow"))
    if outcome == "denied":
        on_event_v2(_event(EventKind.TOOL_DENIED, **payload, reason="not permitted"))
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert "ReminderCancel" in out and "abc123" in out
    assert outcome in out
