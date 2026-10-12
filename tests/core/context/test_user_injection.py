from __future__ import annotations

import pytest

from austere.core.context.history_metadata import HistoryMetadata, HostContext
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.runtime_reminders import ReminderDisplayEvent, RuntimeReminder
from austere.core.context.user_injection import (
    NoticeSource,
    PendingReminders,
    collect_notices,
    has_pending_wake,
    inject_reminders,
    inject_user_message,
)
from austere.core.llm.messages import LLMMessage, TextBlock
from tests.helpers.llm_messages import llm_text


def _display(name: str) -> ReminderDisplayEvent:
    return ReminderDisplayEvent(kind="background_task_notified", payload={"name": name})


def _messages(history: HistoryStore):
    return list(history.items(kind=HistoryItemKind.MESSAGE))


def test_open_batch_defers_without_writing_marking_or_displaying():
    history = HistoryStore()
    log: list[str] = []
    pending = PendingReminders(
        (RuntimeReminder("a", "note", display_event=_display("a")),),
        (lambda: log.append("mark"),),
    )

    injected = inject_reminders(history, pending, run_id="r", batch_open=True, display=lambda e: log.append("show"))

    assert injected is False
    assert len(history) == 0
    assert log == []


def test_append_then_mark_then_display():
    history = HistoryStore()
    log: list[tuple[str, int]] = []
    pending = PendingReminders(
        (RuntimeReminder("a", "note", display_event=_display("a")),),
        (lambda: log.append(("mark", len(history))),),
    )

    injected = inject_reminders(
        history, pending, run_id="r", batch_open=False, display=lambda e: log.append(("show", len(history)))
    )

    assert injected is True
    assert log == [("mark", 1), ("show", 1)]


def test_reminders_split_by_carry_and_metadata_is_generated():
    history = HistoryStore()
    pending = PendingReminders(
        (
            RuntimeReminder("a", "carried-1"),
            RuntimeReminder("b", "projection", carry=False),
            RuntimeReminder("c", "carried-2"),
        )
    )

    inject_reminders(history, pending, run_id="run-1", batch_open=False, extra=HistoryMetadata(node_id="tools"))

    carried, regenerable = _messages(history)
    assert "carried-1" in llm_text(carried.content) and "carried-2" in llm_text(carried.content)
    assert "projection" in llm_text(regenerable.content)
    for item in (carried, regenerable):
        assert item.content.role == "user"
        assert item.metadata.run_id == "run-1"
        assert item.metadata.node_id == "tools"
        assert item.metadata.runtime_reminder is True
    assert carried.metadata.runtime_reminder_no_carry is False
    assert regenerable.metadata.runtime_reminder_no_carry is True


def test_marks_without_reminders_still_run():
    history = HistoryStore()
    marked: list[str] = []

    assert inject_reminders(history, PendingReminders((), (lambda: marked.append("x"),)), run_id="r", batch_open=False)
    assert len(history) == 0
    assert marked == ["x"]


def test_failing_mark_or_display_does_not_block_the_rest():
    history = HistoryStore()
    marked: list[str] = []
    shown: list[str] = []

    def broken_mark():
        raise RuntimeError("mark down")

    def display(event: ReminderDisplayEvent):
        if event.payload["name"] == "a":
            raise RuntimeError("ui down")
        shown.append(event.payload["name"])

    pending = PendingReminders(
        (
            RuntimeReminder("a", "first", display_event=_display("a")),
            RuntimeReminder("b", "second", display_event=_display("b")),
        ),
        (broken_mark, lambda: marked.append("ok")),
    )

    assert inject_reminders(history, pending, run_id="r", batch_open=False, display=display)
    assert "second" in llm_text(_messages(history)[0].content)
    assert marked == ["ok"]
    assert shown == ["b"]


def test_collect_notices_keeps_order_skips_failures_and_tool_only_sources():
    def broken() -> PendingReminders:
        raise RuntimeError("boom")

    sources = [
        NoticeSource("one", lambda: PendingReminders((RuntimeReminder("one", "1"),), (lambda: None,))),
        NoticeSource("broken", broken),
        NoticeSource("turn_only", lambda: PendingReminders((RuntimeReminder("t", "t"),)), tool_channel=False),
        NoticeSource("empty", lambda: PendingReminders((RuntimeReminder("e", "  "),), (lambda: None,))),
        NoticeSource("two", lambda: PendingReminders((RuntimeReminder("two", "2"),))),
    ]

    turn = collect_notices(sources)
    tool = collect_notices(sources, tool_channel=True)

    assert [r.name for r in turn.reminders] == ["one", "t", "two"]
    assert len(turn.marks) == 2
    assert [r.name for r in tool.reminders] == ["one", "two"]


def test_collect_notices_can_raise_wake_source_failures():
    def broken() -> PendingReminders:
        raise OSError("disk hiccup")

    mailbox = NoticeSource("mailbox", broken)
    wake_source = NoticeSource("wake", broken, has_pending=lambda: True)

    # Non-wake sources stay fail-safe even on the wake path.
    assert collect_notices([mailbox], raise_wake_failures=True) == PendingReminders()
    assert collect_notices([wake_source]) == PendingReminders()
    with pytest.raises(OSError, match="disk hiccup"):
        collect_notices([mailbox, wake_source], raise_wake_failures=True)


def test_collect_notices_does_not_mark():
    marked: list[str] = []
    pending = PendingReminders((RuntimeReminder("one", "1"),), (lambda: marked.append("x"),))
    source = NoticeSource("one", lambda: pending)

    collect_notices([source])

    assert marked == []


def test_has_pending_wake_asks_only_wake_sources_and_is_fail_safe():
    def broken() -> bool:
        raise RuntimeError("boom")

    never = NoticeSource("mailbox", lambda: PendingReminders())
    assert has_pending_wake([never]) is False
    assert has_pending_wake([NoticeSource("b", lambda: PendingReminders(), has_pending=broken)]) is False
    assert has_pending_wake(
        [
            NoticeSource("b", lambda: PendingReminders(), has_pending=broken),
            NoticeSource("c", lambda: PendingReminders(), has_pending=lambda: True),
        ]
    )


def test_inject_steer_message_flags_metadata_and_displays_after_append():
    history = HistoryStore()
    shown: list[int] = []

    def display(event: ReminderDisplayEvent) -> None:
        shown.append(len(history))
        raise RuntimeError("ui down")  # must not undo the append

    inject_user_message(
        history,
        LLMMessage(role="user", content=[TextBlock("also this")]),
        run_id="run-1",
        steer=True,
        display_event=ReminderDisplayEvent(kind="user_steered", payload={"text": "also this"}),
        display=display,
    )

    [item] = _messages(history)
    assert item.metadata.steer is True
    assert item.metadata.run_id == "run-1"
    assert shown == [1]


def test_inject_user_message_attaches_run_id():
    history = HistoryStore()

    inject_user_message(history, LLMMessage(role="user", content=[TextBlock("hi")]), run_id="run-1")

    [item] = _messages(history)
    assert llm_text(item.content) == "hi"
    assert item.metadata.run_id == "run-1"
    assert item.metadata.runtime_reminder is False


def test_inject_user_message_records_host_context():
    history = HistoryStore()
    context = (HostContext("Project", "alpha", ref="project:1"),)

    inject_user_message(
        history, LLMMessage(role="user", content=[TextBlock("hi")]), run_id="run-1", host_context=context
    )

    [item] = _messages(history)
    assert item.metadata.host_context == context
    assert item.metadata.steer is False
