from __future__ import annotations

from austere.core.context.runtime_reminders import (
    RuntimeReminder,
    runtime_reminder_message,
)
from austere.core.llm.anthropic_messages import serialize_llm_messages_to_anthropic
from tests.helpers.llm_messages import llm_from_dict


def test_anthropic_serialization_accepts_consecutive_user_messages():
    messages = [
        llm_from_dict({"role": "user", "content": "hello"}),
        runtime_reminder_message([RuntimeReminder(name="a", content="note")]),
    ]

    _system, serialized = serialize_llm_messages_to_anthropic(messages)

    assert [entry["role"] for entry in serialized] == ["user", "user"]
