from __future__ import annotations

from austere.app.replay import ReplayUserPrompt, build_replay_view
from austere.core.context.history_store import HistoryStore
from austere.core.context.runtime_reminders import (
    RuntimeReminder,
)
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.runtime_reminders import _append_reminder, _runtime


def test_history_replay_hides_reminders():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "secret-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    view = build_replay_view(store)

    texts = [getattr(entry, "text", "") for entry in view.entries]
    assert any("hello" in text for text in texts)
    assert all("secret-note" not in text for text in texts)
    assert all("<runtime-reminder>" not in text for text in texts)


def test_run_replay_hides_reminders(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_runtime_reminder_provider(lambda: [RuntimeReminder(name="a", content="secret-note")])
    runtime.begin_turn("hello")
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    view = build_replay_view(runtime.run)

    prompts = [entry for entry in view.entries if isinstance(entry, ReplayUserPrompt)]
    assert prompts and all("secret-note" not in entry.text for entry in prompts)
    rendered = " ".join(str(entry) for entry in view.entries)
    assert "secret-note" not in rendered
