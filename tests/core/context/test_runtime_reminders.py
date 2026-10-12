from __future__ import annotations

import pytest

from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_metadata import HistoryMetadata, HostContext
from austere.core.context.history_store import HistoryStore
from austere.core.context.runtime_reminders import (
    COMPACTION_NOTICE,
    RuntimeReminder,
    carried_reminder_messages,
    collect_runtime_reminders,
    render_runtime_reminders,
    runtime_reminder_message,
)
from austere.core.persistence.codec import _decode_history_item, _encode_history_item
from austere.core.prompts.profiles import react_profile
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.runtime_reminders import _append_reminder, _runtime


def test_render_wraps_each_reminder_in_tags():
    rendered = render_runtime_reminders(
        [RuntimeReminder(name="a", content="first"), RuntimeReminder(name="b", content="second")]
    )

    assert rendered == (
        "<runtime-reminder>\nfirst\n</runtime-reminder>\n\n<runtime-reminder>\nsecond\n</runtime-reminder>"
    )


def test_runtime_reminder_message_is_single_user_text_block():
    message = runtime_reminder_message([RuntimeReminder(name="a", content="note")])

    assert message.role == "user"
    assert len(message.content) == 1
    assert "<runtime-reminder>" in llm_text(message)
    assert "note" in llm_text(message)


def test_collect_skips_throwing_provider_and_empty_content():
    def broken():
        raise RuntimeError("boom")

    def ok():
        return [RuntimeReminder(name="ok", content="keep"), RuntimeReminder(name="empty", content="   ")]

    collected = collect_runtime_reminders([broken, ok])

    assert collected == (RuntimeReminder(name="ok", content="keep"),)
    assert collect_runtime_reminders([]) == ()


def test_history_metadata_round_trips_runtime_reminder_flag():
    encoded = HistoryMetadata(runtime_reminder=True).to_dict()

    assert encoded["runtime_reminder"] is True
    assert HistoryMetadata.from_dict(encoded).runtime_reminder is True
    assert HistoryMetadata.from_dict({}).runtime_reminder is False


def test_codec_round_trips_reminder_history_item():
    store = HistoryStore()
    _append_reminder(store, "note")
    item = next(store.items())

    decoded = _decode_history_item(_encode_history_item(item))

    assert decoded.metadata.runtime_reminder is True
    assert "<runtime-reminder>" in llm_text(decoded.content)


@pytest.mark.asyncio
async def test_projection_keeps_reminder_in_history_order(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_runtime_reminder_provider(lambda: [RuntimeReminder(name="a", content="note")])
    runtime.begin_turn("hello")

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)

    user_texts = [llm_text(message) for message in window.llm_messages if message.role == "user"]
    assert user_texts[-2] == "hello"
    assert "<runtime-reminder>" in user_texts[-1]


@pytest.mark.asyncio
async def test_compact_projection_preserves_reminders_for_prefix_stability():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "secret-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    builder = AdaptiveHistoryBuilder(token_budget=0, prompt_profile=react_profile())
    window = await builder.build(store, node_id="compact", run_id="r1")

    transcript = "\n".join(llm_text(message) for message in window.llm_messages)
    assert "hello" in transcript
    assert "done" in transcript
    assert "secret-note" in transcript
    assert "<runtime-reminder>" in transcript
    main = await builder.build(store, node_id="llm", run_id="r1")
    assert window.llm_messages == main.llm_messages


def test_carried_reminders_are_those_after_last_real_user_message():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn one"}))
    _append_reminder(store, "old-note")
    store.append_message(llm_from_dict({"role": "user", "content": "turn two"}))
    _append_reminder(store, "current-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "working"}))

    carried = carried_reminder_messages(store.items())

    assert len(carried) == 1
    assert "current-note" in llm_text(carried[0])


def test_steer_message_does_not_reset_the_carry():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    _append_reminder(store, "before-steer")
    store.append_message(
        llm_from_dict({"role": "user", "content": "also do this"}),
        metadata=HistoryMetadata(steer=True),
    )
    _append_reminder(store, "after-steer")

    carried = carried_reminder_messages(store.items())

    assert len(carried) == 2
    assert "before-steer" in llm_text(carried[0])
    assert "after-steer" in llm_text(carried[1])


def test_history_metadata_round_trips_steer_flag():
    decoded = HistoryMetadata.from_dict(HistoryMetadata(steer=True).to_dict())
    assert decoded.steer is True
    assert HistoryMetadata.from_dict({}).steer is False


def test_history_metadata_round_trips_host_context():
    context = (HostContext("Project", "alpha", ref="project:1"), HostContext("Snippet", "x = 1"))
    encoded = HistoryMetadata(host_context=context).to_dict()
    assert encoded["host_context"][1] == {"label": "Snippet", "content": "x = 1", "ref": ""}
    assert HistoryMetadata.from_dict(encoded).host_context == context
    assert HistoryMetadata.from_dict({}).host_context == ()
    assert HistoryMetadata.from_dict({"host_context": "bad"}).host_context == ()


def test_carried_reminders_reset_by_summary_so_recompaction_never_duplicates():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    _append_reminder(store, "note")
    store.append_summary("summarized")
    # The carry that accompanied this summary:
    _append_reminder(store, "note")

    carried = carried_reminder_messages(store.items())

    assert len(carried) == 1


def test_carried_reminders_empty_without_current_turn_reminder():
    store = HistoryStore()
    _append_reminder(store, "old-note")
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    assert carried_reminder_messages(store.items()) == ()


def test_no_carry_reminders_are_never_carried():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    store.append_summary("summarized")
    # Regenerable reminders (compaction notice, task snapshot) land with the
    # no-carry flag; a later compaction must drop them and keep only the
    # turn-scoped directives.
    store.append_message(
        runtime_reminder_message([COMPACTION_NOTICE]),
        metadata=HistoryMetadata(runtime_reminder=True, runtime_reminder_no_carry=True),
    )
    _append_reminder(store, "directive")

    carried = carried_reminder_messages(store.items())

    assert len(carried) == 1
    assert "directive" in llm_text(carried[0])


def test_history_metadata_round_trips_no_carry_flag():
    meta = HistoryMetadata(runtime_reminder=True, runtime_reminder_no_carry=True)
    decoded = HistoryMetadata.from_dict(meta.to_dict())
    assert decoded.runtime_reminder_no_carry is True
    assert HistoryMetadata.from_dict({}).runtime_reminder_no_carry is False
