from __future__ import annotations

import contextvars
import json
import time
from datetime import UTC, datetime

import pytest

from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.assembly.instructions import first_party_tool_instruction_sources
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.implementations.reminder import REMINDER_TOOL_NAMES, ReminderRegistry, build_reminder_provider
from austere.core.tools.implementations.reminder.registry import (
    MAX_ACTIVE_REMINDERS,
    format_reminder_time,
    invalidate_reminders,
    mark_invalidations_notified,
    pending_invalidations,
)
from tests.helpers.reminders import ReminderClock


@pytest.fixture
def reminders():
    state = {}
    clock = ReminderClock()
    registry = ReminderRegistry(lambda: state, clock=clock.time, call_later=clock.call_later)
    return registry, state, clock


def test_once_peek_mark_and_no_mutable_aliases(reminders):
    registry, state, clock = reminders
    calls = []
    registry.set_listener(lambda: calls.append("wake"))
    record = registry.create("check deploy", 10)
    record["message"] = "not persisted"
    assert registry.peek_due() == ()
    clock.advance(9)
    assert calls == []
    clock.advance(1)
    assert calls == ["wake"]
    first = registry.peek_due()
    assert first[0]["message"] == "check deploy"
    assert registry.list_active()[0]["pending"] is True
    assert registry.peek_due() == first
    assert state["reminders"]["items"][record["id"]]["notifications_delivered"] == 0
    registry.mark_notified([record["id"]])
    registry.mark_notified([record["id"]])
    assert registry.list_active() == []
    assert registry.peek_due() == ()
    assert registry.cancel(record["id"])["status"] == "completed"
    assert len(clock.timers) == 1
    json.dumps(state)


def test_finite_repetition_starts_on_delivery_without_backlog(reminders):
    registry, state, clock = reminders
    record = registry.create("check CI", 10, 3)
    clock.advance(100)
    assert len(registry.peek_due()) == 1
    assert len(clock.timers) == 1
    registry.mark_notified([record["id"]])
    assert registry.list_active()[0]["next_due_at"] == 1110
    assert registry.list_active()[0]["remaining_notifications"] == 2
    clock.advance(9)
    assert not registry.peek_due()
    clock.advance(1)
    registry.mark_notified([record["id"]])
    clock.advance(10)
    registry.mark_notified([record["id"]])
    assert registry.list_active() == []
    assert state["reminders"]["items"][record["id"]]["notifications_delivered"] == 3
    clock.advance(100)
    assert not registry.peek_due()


@pytest.mark.parametrize("after_due", [False, True])
def test_cancel_suppresses_pending_and_late_callback(reminders, after_due):
    registry, _state, clock = reminders
    record = registry.create("check", 1, 3)
    timer = clock.timers[0]
    if after_due:
        clock.advance(1)
    assert registry.cancel(record["id"])["status"] == "canceled"
    timer.fire()
    assert registry.peek_due() == ()
    assert registry.cancel(record["id"])["status"] == "canceled"
    assert registry.list_active() == []


def test_stale_interval_callback_does_not_fire_new_interval(reminders):
    registry, _state, clock = reminders
    record = registry.create("check", 1, 2)
    old = clock.timers[0]
    clock.advance(1)
    registry.mark_notified([record["id"]])
    old.fire()
    assert registry.peek_due() == ()
    clock.advance(1)
    assert len(registry.peek_due()) == 1


def test_reset_close_and_registry_isolation(reminders):
    registry, _state, clock = reminders
    record = registry.create("check", 1)
    other_state = {}
    other = ReminderRegistry(lambda: other_state, clock=clock.time, call_later=clock.call_later)
    other.create("other", 1)
    registry.reset()
    clock.advance(1)
    assert not registry.peek_due()
    assert len(other.peek_due()) == 1
    registry.close()
    clock.timers[0].fire()
    assert not registry.peek_due()
    with pytest.raises(ValueError, match="closed"):
        registry.create("new", 1)
    with pytest.raises(ValueError, match="Unknown"):
        other.cancel(record["id"])


def test_clean_timer_context(reminders):
    registry, _state, clock = reminders
    source = contextvars.ContextVar("source", default=None)
    token = source.set("tool-context")
    try:
        seen = []
        registry.set_listener(lambda: seen.append(source.get()))
        registry.create("check", 1)
        clock.advance(1)
        assert seen == [None]
    finally:
        source.reset(token)


def test_limit_counts_only_active(reminders):
    registry, _state, _clock = reminders
    rows = [registry.create("check", 1) for _ in range(MAX_ACTIVE_REMINDERS)]
    with pytest.raises(ValueError, match="At most"):
        registry.create("overflow", 1)
    registry.cancel(rows[0]["id"])
    registry.create("replacement", 1)
    assert len(registry.list_active()) == MAX_ACTIVE_REMINDERS


def test_invalidation_is_serializable_and_one_shot(reminders):
    registry, state, _clock = reminders
    active = registry.create("active", 1, 2)
    canceled = registry.create("canceled", 1)
    registry.cancel(canceled["id"])
    registry.reset()
    invalidate_reminders(state, reason="restart")
    state = json.loads(json.dumps(state))
    pending = pending_invalidations(state)
    assert [row["id"] for row in pending] == [active["id"]]
    assert pending[0]["status"] == "invalidated"
    mark_invalidations_notified(state, [active["id"]])
    invalidate_reminders(state, reason="restart")
    assert not pending_invalidations(state)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    [
        {"message": "", "delay_seconds": 1},
        {"message": " ", "delay_seconds": 1},
        {"message": "x" * 2001, "delay_seconds": 1},
        {"message": "check", "delay_seconds": 0},
        {"message": "check", "delay_seconds": -1},
        {"message": "check", "delay_seconds": True},
        {"message": "check", "delay_seconds": 1.0},
        {"message": "check", "delay_seconds": "10"},
        {"message": "check", "delay_seconds": 1, "max_notifications": 0},
        {"message": "check", "delay_seconds": 1, "max_notifications": False},
    ],
)
async def test_invalid_arguments_do_not_mutate_state(reminders, arguments):
    registry, state, clock = reminders
    result = await build_reminder_provider(registry).invoke("reminder_create", arguments)
    assert result.status == "error"
    assert not state
    assert not clock.timers


@pytest.mark.asyncio
async def test_provider_uses_running_event_loop():
    state = {}
    registry = ReminderRegistry(lambda: state)
    provider = build_reminder_provider(registry)
    try:
        result = await provider.invoke("reminder_create", {"message": "check", "delay_seconds": 10})
        assert result.status == "ok"
        assert result.data["max_notifications"] == 1
        assert "only in this session" in result.text
        listed = await provider.invoke("reminder_list", {})
        assert listed.data[0]["id"] == result.data["id"]
        canceled = await provider.invoke("reminder_cancel", {"reminder_id": result.data["id"]})
        assert canceled.data["status"] == "canceled"
        assert (await provider.invoke("reminder_cancel", {"reminder_id": "unknown"})).status == "error"
    finally:
        registry.close()


@pytest.mark.asyncio
async def test_tool_times_are_iso_without_mutating_ledger(reminders):
    registry, state, clock = reminders
    clock.now = 1000.75
    provider = build_reminder_provider(registry)
    result = await provider.invoke("reminder_create", {"message": "check", "delay_seconds": 10})
    assert result.status == "ok"
    assert json.loads(result.text.split("\n", 1)[1]) == result.data
    for key, expected in (("created_at", 1000), ("next_due_at", 1010)):
        stamp = datetime.fromisoformat(result.data[key])
        assert stamp.utcoffset() is not None
        assert stamp.microsecond == 0
        assert stamp.timestamp() == expected
    record = state["reminders"]["items"][result.data["id"]]
    assert record["created_at"] == 1000.75
    assert record["next_due_at"] == 1010.75
    listed = await provider.invoke("reminder_list", {})
    assert json.loads(listed.text) == listed.data
    assert listed.data[0]["next_due_at"] == result.data["next_due_at"]
    canceled = await provider.invoke("reminder_cancel", {"reminder_id": result.data["id"]})
    assert json.loads(canceled.text) == canceled.data
    assert canceled.data["next_due_at"] is None
    assert canceled.data["created_at"] == result.data["created_at"]
    assert format_reminder_time(None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", [10**20, 10**400])
async def test_unrepresentable_time_has_no_side_effects(reminders, delay):
    registry, state, clock = reminders
    result = await build_reminder_provider(registry).invoke(
        "reminder_create", {"message": "check", "delay_seconds": delay}
    )
    assert result.status == "error"
    assert "ISO 8601 datetime range" in result.text
    assert state == {}
    assert clock.timers == []


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="Explicit local timezone changes require tzset")
@pytest.mark.parametrize(
    "zone,expected_before,expected_after",
    [
        ("UTC0", "2026-03-08T06:30:00+00:00", "2026-03-08T07:30:00+00:00"),
        ("UTC-8", "2026-03-08T14:30:00+08:00", "2026-03-08T15:30:00+08:00"),
        ("EST5EDT,M3.2.0/2,M11.1.0/2", "2026-03-08T01:30:00-05:00", "2026-03-08T03:30:00-04:00"),
    ],
)
def test_time_format_uses_target_instant_local_offset(monkeypatch, zone, expected_before, expected_after):
    before = datetime(2026, 3, 8, 6, 30, tzinfo=UTC).timestamp()
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", zone)
            time.tzset()
            assert format_reminder_time(before) == expected_before
            assert format_reminder_time(before + 3600) == expected_after
    finally:
        time.tzset()


def test_registration_and_instruction_gating(reminders, tmp_path):
    registry, _state, _clock = reminders
    without = build_first_party_provider(FirstPartyToolConfig(workspace=[str(tmp_path)]))
    assert not REMINDER_TOOL_NAMES.intersection(tool.name for tool in without.list())
    provider = build_first_party_provider(FirstPartyToolConfig(workspace=[str(tmp_path)], reminder_registry=registry))
    tools = [tool for tool in provider.list() if tool.name in REMINDER_TOOL_NAMES]
    assert len(tools) == 3
    assert all(tool.risk == RiskLevel.SAFE and tool.category == ToolCategory.BUILTIN for tool in tools)
    assert first_party_tool_instruction_sources([]) == ()
    guidance = first_party_tool_instruction_sources(["reminder_list"])
    assert len(guidance) == 1
    assert "reminder_list are available" in guidance[0].content
    assert "reminder_cancel" not in guidance[0].content
