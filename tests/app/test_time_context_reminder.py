from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from austere.app.config import resolve_time_reminder
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.steer import SteerInbox
from austere.app.runtime.time_context import local_now, render_time_context
from austere.app.settings_file import ContextSettings, Settings
from austere.app.turn_outcome import visible_message
from austere.core.context import NoticeSource, PendingReminders, RuntimeReminder
from austere.core.context.history_store import HistoryItemKind
from austere.core.instructions import InstructionBundle
from austere.core.llm.messages import llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeResult
from austere.core.prompts.catalog import PLAN_STATE_HEADER
from austere.core.tools.flow.executor import ToolExecutor
from tests.helpers.sdk_api import _write_settings

_FIXED = datetime(2026, 11, 2, 14, 3, 27, tzinfo=timezone(timedelta(hours=8)))
_FIXED_TEXT = "Current local time: 2026-11-02T14:03+08:00 (Monday)"


def _runtime(tmp_path, *, enabled: bool = True) -> AgentRuntimeV2:
    from austere.core.tools.providers.local import LocalToolProvider

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
        time_reminder=enabled,
    )
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    runtime.reminders.clock = lambda: _FIXED
    return runtime


def _messages(runtime):
    return list(runtime.history.items(kind=HistoryItemKind.MESSAGE))


def _time_items(items):
    return [item for item in items if item.metadata.runtime_reminder and "Current local time:" in _text(item)]


def _text(item) -> str:
    return llm_message_text(item.content)


# ── rendering ────────────────────────────────────────────────────────────────


def test_render_uses_minutes_offset_and_english_weekday():
    assert render_time_context(_FIXED) == _FIXED_TEXT


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 7, 1, 9, 0, tzinfo=timezone(timedelta(hours=-4))), "2026-07-01T09:00-04:00 (Wednesday)"),
        (datetime(2026, 12, 1, 9, 0, tzinfo=timezone(timedelta(hours=-5))), "2026-12-01T09:00-05:00 (Tuesday)"),
        (datetime(2026, 11, 8, 23, 59, tzinfo=UTC), "2026-11-08T23:59+00:00 (Sunday)"),
    ],
)
def test_render_passes_offset_and_weekday_through(now, expected):
    # The offset (DST included) comes from the aware datetime itself; rendering
    # only formats it, so fixed offsets cover it without an IANA database.
    assert render_time_context(now) == f"Current local time: {expected}"


def test_local_now_is_timezone_aware():
    now = local_now()
    assert now.tzinfo is not None
    assert now.utcoffset() is not None


def test_render_rejects_naive_datetime():
    with pytest.raises(ValueError, match="timezone-aware"):
        render_time_context(datetime(2026, 11, 2, 14, 3))


# ── turn opening ─────────────────────────────────────────────────────────────


def test_begin_turn_appends_time_right_after_user_message(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("hello")

    items = _messages(runtime)
    user_index = next(i for i, item in enumerate(items) if _text(item) == "hello")
    reminder = items[user_index + 1]
    assert reminder.metadata.runtime_reminder is True
    assert reminder.metadata.runtime_reminder_no_carry is True
    assert _FIXED_TEXT in _text(reminder)
    assert not visible_message(reminder)


def test_time_precedes_regenerable_plan_state(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("plan something")

    [item] = _time_items(_messages(runtime))
    text = _text(item)
    assert PLAN_STATE_HEADER in text
    assert text.index(_FIXED_TEXT) < text.index(PLAN_STATE_HEADER)


def test_each_user_turn_gets_a_fresh_time(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("first")
    runtime.reminders.clock = lambda: _FIXED + timedelta(minutes=5)
    runtime.begin_turn("second")

    texts = [_text(item) for item in _time_items(_messages(runtime))]
    assert len(texts) == 2
    assert "14:03+08:00" in texts[0]
    assert "14:08+08:00" in texts[1]


def test_disabled_runtime_injects_no_time(tmp_path):
    runtime = _runtime(tmp_path, enabled=False)
    runtime.begin_turn("hello")
    runtime.reminders.clock = lambda: pytest.fail("clock must not be read when disabled")

    runtime.begin_turn("again")
    assert _time_items(_messages(runtime)) == []


# ── idle wake ────────────────────────────────────────────────────────────────


def test_wake_turn_carries_time_but_time_alone_never_wakes(tmp_path):
    runtime = _runtime(tmp_path)
    pending: list[str] = []

    def peek() -> PendingReminders:
        if not pending:
            return PendingReminders()
        return PendingReminders((RuntimeReminder(name="test_wake", content=pending[0]),), (pending.clear,))

    runtime.reminders.register_notice_source(NoticeSource("test_wake", peek, has_pending=lambda: bool(pending)))

    before = len(runtime.history)
    assert runtime.begin_wake_turn() is None
    assert len(runtime.history) == before

    pending.append("background done")
    assert runtime.begin_wake_turn() is not None
    items = _messages(runtime)
    notice_index = next(i for i, item in enumerate(items) if "background done" in _text(item))
    [time_item] = _time_items(items)
    assert items.index(time_item) > notice_index


# ── steer ────────────────────────────────────────────────────────────────────


def test_steer_batch_is_followed_by_one_time_reminder(tmp_path):
    runtime = _runtime(tmp_path)
    run = runtime.run
    inbox = SteerInbox()
    inbox.open()
    inbox.accept("one")
    inbox.accept("two")

    assert inbox.boundary(runtime.reminders, run, "before_model") is True

    items = _messages(runtime)
    assert [_text(item) for item in items[:2]] == ["one", "two"]
    assert all(item.metadata.steer for item in items[:2])
    [time_item] = items[2:]
    assert _time_items([time_item]) == [time_item]


def test_steer_with_time_disabled_injects_only_steer(tmp_path):
    runtime = _runtime(tmp_path, enabled=False)
    inbox = SteerInbox()
    inbox.open()
    inbox.accept("only")

    assert inbox.boundary(runtime.reminders, runtime.run, "before_model") is True
    assert [_text(item) for item in _messages(runtime)] == ["only"]


# ── compaction ───────────────────────────────────────────────────────────────


def _land_summary(runtime, summary: str) -> None:
    GraphEngine(
        tool_reminder_provider=runtime.collect_tool_reminders,
        summary_reminder_provider=runtime.collect_summary_reminders,
    )._persist_result(NodeResult(summary=summary), runtime.run, "compact", "step", emit=lambda kind, payload: None)


def test_compaction_regenerates_exactly_one_fresh_time(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("hello")

    for minutes, summary in ((10, "first summary"), (20, "second summary")):
        runtime.reminders.clock = lambda minutes=minutes: _FIXED + timedelta(minutes=minutes)
        _land_summary(runtime, summary)
        latest = runtime.history.latest_summary()
        visible = [item for item in runtime.history.items_after(latest.id) if item.kind == HistoryItemKind.MESSAGE]
        [time_item] = _time_items(visible)
        assert time_item.metadata.runtime_reminder_no_carry is True
        assert f"14:{3 + minutes:02d}+08:00" in _text(time_item)


# ── configuration ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("explicit", "file_value", "expected"),
    [
        (None, None, True),
        (None, False, False),
        (None, True, True),
        (True, False, True),
        (False, True, False),
    ],
)
def test_resolve_time_reminder_precedence(explicit, file_value, expected):
    settings = Settings(context=ContextSettings(time_reminder=file_value))
    assert resolve_time_reminder(explicit, settings) is expected


def test_resolve_time_reminder_defaults_on_without_settings():
    assert resolve_time_reminder(None, None) is True
    assert resolve_time_reminder(None, Settings()) is True


def test_headless_runtime_resolves_time_reminder(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    base = {"provider": "deepseek", "workspace": tmp_path, "run_store": "memory"}
    settings_off = _write_settings(tmp_path, {"context": {"time_reminder": False}})

    assert build_headless_runtime(HeadlessRuntimeConfig(**base, read_settings=False)).time_reminder is True
    assert build_headless_runtime(HeadlessRuntimeConfig(**base, settings_file=settings_off)).time_reminder is False
    explicit = HeadlessRuntimeConfig(**base, settings_file=settings_off, time_reminder=True)
    assert build_headless_runtime(explicit).time_reminder is True
