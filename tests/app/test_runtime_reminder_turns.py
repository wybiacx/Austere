from __future__ import annotations

from austere.core.context.runtime_reminders import (
    RuntimeReminder,
)
from austere.core.runtime.plan import (
    is_plan_active,
)
from tests.helpers.llm_messages import llm_text
from tests.helpers.runtime_reminders import _runtime


def test_begin_turn_appends_reminder_after_user_message(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_runtime_reminder_provider(lambda: [RuntimeReminder(name="a", content="note")])

    runtime.begin_turn("hello")

    items = list(runtime.history.items())
    assert llm_text(items[-2].content) == "hello"
    assert items[-1].metadata.runtime_reminder is True
    assert items[-1].content.role == "user"
    assert "<runtime-reminder>" in llm_text(items[-1].content)
    assert "note" in llm_text(items[-1].content)


def test_begin_turn_without_reminders_appends_nothing(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("hello")
    assert all(not item.metadata.runtime_reminder for item in runtime.history.items())

    runtime.register_runtime_reminder_provider(lambda: [])
    runtime.begin_turn("again")
    assert all(not item.metadata.runtime_reminder for item in runtime.history.items())


def test_begin_turn_survives_throwing_provider(tmp_path):
    runtime = _runtime(tmp_path)

    def broken():
        raise RuntimeError("boom")

    runtime.register_runtime_reminder_provider(broken)
    runtime.begin_turn("hello")

    items = list(runtime.history.items())
    assert llm_text(items[-1].content) == "hello"
    assert all(not item.metadata.runtime_reminder for item in items)


def test_begin_turn_splits_carry_and_no_carry_reminders(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_runtime_reminder_provider(lambda: [RuntimeReminder(name="d", content="directive")])
    runtime.register_runtime_reminder_provider(lambda: [RuntimeReminder(name="s", content="snapshot", carry=False)])

    runtime.begin_turn("hello")

    items = list(runtime.history.items())
    assert llm_text(items[-3].content) == "hello"
    carry_message, no_carry_message = items[-2], items[-1]
    assert carry_message.metadata.runtime_reminder is True
    assert carry_message.metadata.runtime_reminder_no_carry is False
    assert "directive" in llm_text(carry_message.content)
    assert no_carry_message.metadata.runtime_reminder_no_carry is True
    assert "snapshot" in llm_text(no_carry_message.content)


def test_begin_plan_turn_injects_reminder_too(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_runtime_reminder_provider(lambda: [RuntimeReminder(name="a", content="note")])

    runtime.begin_plan_turn("plan this")

    assert is_plan_active(runtime.run.state)
    items = list(runtime.history.items())
    assert items[-1].metadata.runtime_reminder is True
