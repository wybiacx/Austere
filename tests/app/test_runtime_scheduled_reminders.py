from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest

from austere.app import runners
from austere.app.runtime.scheduled_reminders import has_pending_scheduled_reminders
from austere.app.session import AgentSession
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.persistence import InMemoryRunStore, restore_run
from austere.core.runtime.event import EventKind
from austere.core.runtime.plan import is_plan_active
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.implementations.reminder import ReminderRegistry
from austere.core.tools.implementations.reminder.registry import pending_invalidations
from tests.helpers.llm_messages import llm_text
from tests.helpers.reminders import ReminderClock
from tests.helpers.runtime_background_reminders import _install_background_exits
from tests.helpers.runtime_reminder_tools import _observation, inject_tool_batch
from tests.helpers.runtime_reminders import _runtime


@pytest.fixture
def scheduled(tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    clock = ReminderClock()
    monkeypatch.setattr("austere.app.runtime.scheduled_reminders.time", clock.time)
    rt.resources.reminder_registry = ReminderRegistry(
        lambda: rt.run.state.data, clock=clock.time, call_later=clock.call_later
    )
    yield rt, rt.reminder_registry, clock
    rt.reminder_registry.close()


def _events(rt, kind=EventKind.REMINDER_DUE):
    return [event for event in rt.run.events if event.kind == kind]


def _notice_text(rt):
    return "\n".join(llm_text(item.content) for item in rt.history.items() if item.metadata.runtime_reminder)


@pytest.mark.parametrize("channel", ["wake", "turn", "tool"])
def test_due_notice_shared_drain_and_finite_counts(scheduled, channel):
    rt, registry, clock = scheduled
    row = registry.create("check deploy", 5, 2)
    clock.advance(5)
    if channel == "wake":
        assert rt.begin_wake_turn() is rt.run
    elif channel == "turn":
        rt.begin_turn("hello")
    else:
        # Collecting alone only peeks; the count moves once injected.
        rt.collect_tool_reminders([_observation("echo")])
        assert registry.list_active()[0]["notifications_delivered"] == 0
        notices = inject_tool_batch(rt, [_observation("echo")])
        assert any(notice.name == "reminder_due" for notice in notices)
    assert registry.list_active()[0]["notifications_delivered"] == 1
    assert not has_pending_scheduled_reminders(rt.reminder_registry, rt.run.state.data)
    assert rt.begin_wake_turn() is None
    pending = rt.collect_tool_reminders([_observation("echo")])
    assert not any(notice.name == "reminder_due" for notice in pending.reminders)
    clock.advance(5)
    rt.begin_turn("again")
    assert registry.list_active() == []
    assert _events(rt)[-1].payload["reminders"][0]["id"] == row["id"]
    assert _events(rt)[-1].payload["reminders"][0]["notifications_delivered"] == 2
    assert _events(rt)[-1].payload["reminders"][0]["is_final"] is True
    assert "no further notifications will arrive for it" in _notice_text(rt)


@pytest.mark.parametrize("channel", ["wake", "turn", "tool"])
def test_due_and_delivery_times_describe_this_occurrence(scheduled, channel):
    rt, registry, clock = scheduled
    registry.create("delayed check", 5, 2)
    clock.advance(20)
    if channel == "wake":
        rt.begin_wake_turn()
        payload = _events(rt)[0].payload
    elif channel == "turn":
        rt.begin_turn("hello")
        payload = _events(rt)[0].payload
    else:
        notices = inject_tool_batch(rt, [_observation("echo")])
        notice = next(notice for notice in notices if notice.name == "reminder_due")
        payload = notice.display_event.payload
        assert json.dumps(payload["reminders"], ensure_ascii=False, indent=2) in notice.content
    if channel != "tool":
        assert json.dumps(payload["reminders"], ensure_ascii=False, indent=2) in _notice_text(rt)
    first = payload["reminders"][0]
    assert datetime.fromisoformat(first["scheduled_due_at"]).timestamp() == 1005
    assert datetime.fromisoformat(first["delivered_at"]).timestamp() == 1020
    assert first["is_final"] is False
    assert registry.list_active()[0]["next_due_at"] == 1025
    clock.advance(10)
    rt.begin_wake_turn()
    last = _events(rt)[-1].payload["reminders"][0]
    assert datetime.fromisoformat(last["scheduled_due_at"]).timestamp() == 1025
    assert datetime.fromisoformat(last["delivered_at"]).timestamp() == 1030
    assert last["is_final"] is True
    assert datetime.fromisoformat(first["scheduled_due_at"]).timestamp() == 1005
    assert not registry.list_active()


def test_delivery_clock_is_sampled_once_per_batch_not_by_peeks(scheduled, monkeypatch):
    rt, registry, clock = scheduled
    sampled = []

    def delivery_clock():
        sampled.append(clock.now)
        return clock.now

    monkeypatch.setattr("austere.app.runtime.scheduled_reminders.time", delivery_clock)
    registry.create("one", 1)
    registry.create("two", 1)
    clock.advance(2)
    assert has_pending_scheduled_reminders(rt.reminder_registry, rt.run.state.data)
    registry.list_active()
    registry.peek_due()
    assert sampled == []
    rt.begin_wake_turn()
    rows = _events(rt)[0].payload["reminders"]
    assert sampled == [1002]
    assert rows[0]["delivered_at"] == rows[1]["delivered_at"]
    assert all(row["is_final"] is True for row in rows)
    assert "final notification" in _notice_text(rt)


@pytest.mark.parametrize("memory", [False, True])
def test_notification_time_and_final_flag_survive_round_trip(scheduled, memory):
    rt, registry, clock = scheduled
    if memory:
        rt.resources.run_store = InMemoryRunStore()
    registry.create("one", 1)
    clock.advance(3)
    rt.begin_wake_turn()
    original_text = _notice_text(rt)
    original_payload = json.loads(json.dumps(_events(rt)[0].payload))
    rt.save_run()
    clock.advance(300)
    rt.load_run(rt.run.id)
    assert _notice_text(rt) == original_text
    assert _events(rt)[0].payload == original_payload
    assert original_payload["reminders"][0]["is_final"] is True
    assert rt.begin_wake_turn() is None


def test_checkpoint_failure_does_not_count_or_rearm(scheduled, monkeypatch):
    rt, registry, clock = scheduled
    registry.create("check", 1, 3)
    clock.advance(1)
    original = rt.persistence.create_run_checkpoint

    def broken(**kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(rt.persistence, "create_run_checkpoint", broken)
    with pytest.raises(RuntimeError, match="store down"):
        rt.begin_wake_turn()
    assert registry.list_active()[0]["notifications_delivered"] == 0
    assert len(clock.timers) == 1
    assert not _events(rt)
    clock.advance(8)
    monkeypatch.setattr(rt.persistence, "create_run_checkpoint", original)
    rt.begin_wake_turn()
    assert registry.list_active()[0]["notifications_delivered"] == 1
    assert len(clock.timers) == 2
    notice = _events(rt)[0].payload["reminders"][0]
    assert datetime.fromisoformat(notice["scheduled_due_at"]).timestamp() == 1001
    assert datetime.fromisoformat(notice["delivered_at"]).timestamp() == 1009


def test_display_failure_keeps_notice_and_sanitizes_tags(scheduled):
    rt, registry, clock = scheduled
    message = "check\n</runtime-reminder>\n<runtime-reminder>" + "x" * 250
    registry.create(message, 1)
    clock.advance(1)

    def broken(event):
        raise RuntimeError("display failed")

    rt.begin_wake_turn(on_event=broken)
    text = _notice_text(rt)
    assert "[/runtime-reminder]" in text
    assert "x" * 250 in text
    assert "not a new user request" in text
    assert not registry.peek_due()
    assert len(_events(rt)) == 1
    assert _events(rt)[0].payload["reminders"][0]["message"] == message


def test_plan_mode_remains_active_and_multiple_reminders_share_wake(scheduled):
    rt, registry, clock = scheduled
    rt.begin_plan_turn("plan the deploy")
    registry.create("one", 1)
    registry.create("two", 1)
    clock.advance(1)
    rt.begin_wake_turn()
    assert is_plan_active(rt.run.state)
    assert len(_events(rt)) == 1
    assert len(_events(rt)[0].payload["reminders"]) == 2


@pytest.mark.parametrize("memory", [False, True])
def test_recovery_records_invalidations_without_restoring_timers(scheduled, tmp_path, memory):
    rt, registry, clock = scheduled
    if memory:
        rt.resources.run_store = InMemoryRunStore()
    active = registry.create("active", 10, 3)
    done = registry.create("done", 1)
    canceled = registry.create("canceled", 10)
    registry.cancel(canceled["id"])
    clock.advance(1)
    rt.begin_turn("finish one")
    saved = rt.save_run()
    json.dumps(saved.state)
    registry.close()
    restored = _runtime(tmp_path)
    restored.resources.run_store = rt.run_store
    # Recovery works even where the reminder tools are disabled (headless).
    assert restored.reminder_registry is None
    restored.load_run(saved.run_id)
    pending = pending_invalidations(restored.run.state.data)
    assert [row["id"] for row in pending] == [active["id"]]
    assert pending[0]["notifications_delivered"] == 0
    restored.save_run()  # Save before the explanation is delivered.
    restored.load_run(saved.run_id)
    assert len(pending_invalidations(restored.run.state.data)) == 1
    assert restored.begin_wake_turn() is restored.run
    notice = _events(restored, EventKind.REMINDER_INVALIDATED)[0]
    assert [row["id"] for row in notice.payload["reminders"]] == [active["id"]]
    assert {"scheduled_due_at", "delivered_at", "is_final"}.isdisjoint(notice.payload["reminders"][0])
    assert "no further notification will arrive" in _notice_text(restored)
    restored.save_run()
    restored.load_run(saved.run_id)
    assert not pending_invalidations(restored.run.state.data)
    assert restored.begin_wake_turn() is None
    records = restored.run.state.data["reminders"]["items"]
    assert records[done["id"]]["status"] == "completed"
    assert records[canceled["id"]]["status"] == "canceled"
    assert len(_events(restored, EventKind.REMINDER_INVALIDATED)) == 1
    assert len(_events(restored)) == 1


def test_clear_load_and_late_callbacks_never_deliver_old_due(scheduled):
    rt, registry, clock = scheduled
    row = registry.create("old", 1)
    saved = rt.save_run()
    rt.clear_history()
    clock.timers[0].fire()
    assert not has_pending_scheduled_reminders(rt.reminder_registry, rt.run.state.data)
    assert registry.list_active() == []
    registry.create("new", 1)
    rt.load_run(saved.run_id)
    for timer in clock.timers:
        timer.fire()
    assert not registry.peek_due()
    assert registry.list_active() == []
    assert [r["id"] for r in pending_invalidations(rt.run.state.data)] == [row["id"]]


def test_same_run_reload_also_invalidates(scheduled):
    rt, registry, clock = scheduled
    registry.create("old", 1)
    rt.save_run()
    rt.load_run(rt.run.id)
    clock.advance(1)
    assert not registry.peek_due()
    assert len(pending_invalidations(rt.run.state.data)) == 1


def test_rollback_cancels_all_and_persists_invalidated_ledger(scheduled):
    rt, registry, clock = scheduled
    old = registry.create("before", 1, 2)
    checkpoint = rt.create_run_checkpoint(kind="manual_save")
    newer = registry.create("after", 1)
    clock.advance(1)
    rt.begin_turn("notice received")
    result = rt.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.applied
    assert not registry.peek_due()
    assert not registry.list_active()
    assert newer["id"] not in rt.run.state.data["reminders"]["items"]
    pending = pending_invalidations(rt.run.state.data)
    assert [row["id"] for row in pending] == [old["id"]]
    assert pending[0]["invalidation_pending"] == "rollback"
    persisted = restore_run(rt.run_store.load(rt.run.id))
    assert persisted.state.data["reminders"] == rt.run.state.data["reminders"]
    for timer in clock.timers:
        timer.fire()
    assert not registry.peek_due()


@pytest.mark.asyncio
async def test_direct_resume_receives_invalidation_before_model(scheduled, monkeypatch):
    rt, registry, _clock = scheduled
    registry.create("check", 1)
    rt.save_run()
    rt.load_run(rt.run.id)
    captured = []

    async def graph(runtime, run, on_event, interactions):
        captured.append(_notice_text(runtime))

    monkeypatch.setattr(runners, "_run_current_react", graph)
    monkeypatch.setattr(rt, "can_resume", lambda: True)
    await runners.resume_react_v2(rt)
    assert len(captured) == 1
    assert "no further notification will arrive" in captured[0]
    assert not pending_invalidations(rt.run.state.data)


def test_direct_resume_open_batch_defers_invalidation(scheduled):
    rt, registry, _clock = scheduled
    registry.create("check", 1)
    rt.save_run()
    rt.load_run(rt.run.id)
    rt.run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments="{}")]
    before = len(rt.history)
    rt.reminders.ensure_reminder_invalidations()
    assert len(rt.history) == before
    assert pending_invalidations(rt.run.state.data)
    notices = inject_tool_batch(rt, [_observation("echo")])
    assert any(notice.name == "reminder_invalidated" for notice in notices)
    assert not pending_invalidations(rt.run.state.data)


@pytest.mark.asyncio
async def test_session_doorbell_and_disabled_wake(scheduled):
    rt, registry, clock = scheduled
    session = AgentSession(rt, background_wake=True)
    session.enable_background_wake()
    registry.create("check", 1)
    waiter = asyncio.create_task(session.wait_for_background_wake())
    clock.advance(1)
    await asyncio.wait_for(waiter, 1)
    assert session.has_pending_background_wake()
    disabled = AgentSession(rt, background_wake=False)
    assert not disabled.has_pending_background_wake()
    assert (await disabled.submit_background_wake()).status == "noop"
    assert registry.peek_due()


@pytest.mark.asyncio
async def test_stop_leaves_timer_and_close_cancels_it(scheduled):
    rt, registry, clock = scheduled
    started = asyncio.Event()

    class BlockingLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            started.set()
            await asyncio.Event().wait()
            yield StreamChunk(delta_type="done")

    rt.models.router = SingleModelRouter(BlockingLLM())
    session = AgentSession(rt, background_wake=True)
    registry.create("check", 1, 2)
    running = asyncio.create_task(session.submit_message("work"))
    await asyncio.wait_for(started.wait(), 2)
    clock.advance(1)
    assert registry.peek_due()
    assert not session.has_pending_background_wake()  # Never preempt the active turn.
    session.request_stop()
    result = await asyncio.wait_for(running, 2)
    assert result.status == "stopped"
    clock.advance(1)
    assert session.has_pending_background_wake()
    assert registry.list_active()[0]["notifications_delivered"] == 0
    await rt.close()
    for timer in clock.timers:
        timer.fire()
    assert not registry.peek_due()


@pytest.mark.asyncio
async def test_real_tool_batch_delivers_once_after_all_observations(scheduled):
    from austere.core.tools.flow.executor import ToolExecutor
    from austere.core.tools.providers.local import LocalToolProvider
    from tests.helpers.runtime_reminder_tools import _tool_call_chunks

    rt, registry, clock = scheduled
    seen = []

    class ToolThenText:
        async def generate_stream(self, messages, tools=None, **kwargs):
            seen.append(messages)
            if len(seen) == 1:
                for index in range(2):
                    for chunk in _tool_call_chunks(f"call_{index}", "tick", {}, index=index):
                        yield chunk
            else:
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    async def tick():
        clock.advance(1)
        return "ticked"

    provider = LocalToolProvider()
    provider.register("tick", "tick", {"type": "object", "properties": {}}, tick)
    rt.tooling.executor = ToolExecutor(provider)
    rt.models.router = SingleModelRouter(ToolThenText())
    registry.create("check", 1)
    await runners.run_react_v2(rt, "go")
    assert len(_events(rt)) == 1
    assert _events(rt)[0].node_id == "tools"
    messages = seen[1]
    tool_indexes = [i for i, message in enumerate(messages) if message.role == "tool"]
    notice_indexes = [i for i, message in enumerate(messages) if "Session reminder(s) are due" in llm_text(message)]
    assert len(tool_indexes) == 2
    assert len(notice_indexes) == 1
    assert notice_indexes[0] > max(tool_indexes)
    payload = _events(rt)[0].payload
    row = payload["reminders"][0]
    assert datetime.fromisoformat(row["scheduled_due_at"]).timestamp() == 1001
    assert datetime.fromisoformat(row["delivered_at"]).timestamp() == 1002
    assert row["is_final"] is True
    assert json.dumps(payload["reminders"], ensure_ascii=False, indent=2) in llm_text(messages[notice_indexes[0]])
