from __future__ import annotations

import pytest

from austere.app.config import ROLE_PROMPT
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import ReplayUserPrompt, build_replay_view
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.reminders import (
    SystemReminder,
    carried_reminder_messages,
    collect_system_reminders,
    render_system_reminders,
    system_reminder_message,
)
from austere.core.instructions import InstructionBundle
from austere.core.llm.anthropic_messages import serialize_llm_messages_to_anthropic
from austere.core.llm.messages import ImageBlock
from austere.core.persistence.codec import _decode_history_item, _encode_history_item
from austere.core.prompts.catalog import PLAN_SYSTEM_PROMPT, SYSTEM_REMINDER_CONTRACT_PROMPT
from austere.core.prompts.profiles import compact_profile
from austere.core.runtime.plan import is_plan_active
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text


def _reminder_metadata() -> HistoryMetadata:
    return HistoryMetadata(system_reminder=True)


def _append_reminder(store: HistoryStore, content: str) -> None:
    store.append_message(
        system_reminder_message([SystemReminder(name="a", content=content)]),
        metadata=_reminder_metadata(),
    )


def _runtime(tmp_path) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    return runtime


# ---------------------------------------------------------------------------
# reminders module


def test_render_wraps_each_reminder_in_tags():
    rendered = render_system_reminders(
        [SystemReminder(name="a", content="first"), SystemReminder(name="b", content="second")]
    )

    assert rendered == "<system-reminder>\nfirst\n</system-reminder>\n\n<system-reminder>\nsecond\n</system-reminder>"


def test_system_reminder_message_is_single_user_text_block():
    message = system_reminder_message([SystemReminder(name="a", content="note")])

    assert message.role == "user"
    assert len(message.content) == 1
    assert "<system-reminder>" in llm_text(message)
    assert "note" in llm_text(message)


def test_collect_skips_throwing_provider_and_empty_content():
    def broken():
        raise RuntimeError("boom")

    def ok():
        return [SystemReminder(name="ok", content="keep"), SystemReminder(name="empty", content="   ")]

    collected = collect_system_reminders([broken, ok])

    assert collected == (SystemReminder(name="ok", content="keep"),)
    assert collect_system_reminders([]) == ()


# ---------------------------------------------------------------------------
# history metadata


def test_history_metadata_round_trips_system_reminder_flag():
    encoded = HistoryMetadata(system_reminder=True).to_dict()

    assert encoded["system_reminder"] is True
    assert HistoryMetadata.from_dict(encoded).system_reminder is True
    assert HistoryMetadata.from_dict({}).system_reminder is False


def test_codec_round_trips_reminder_history_item():
    store = HistoryStore()
    _append_reminder(store, "note")
    item = next(store.items())

    decoded = _decode_history_item(_encode_history_item(item))

    assert decoded.metadata.system_reminder is True
    assert "<system-reminder>" in llm_text(decoded.content)


# ---------------------------------------------------------------------------
# begin_turn injection


def test_begin_turn_appends_reminder_after_user_message(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="note")])

    runtime.begin_turn("hello")

    items = list(runtime.history.items())
    assert llm_text(items[-2].content) == "hello"
    assert items[-1].metadata.system_reminder is True
    assert items[-1].content.role == "user"
    assert "<system-reminder>" in llm_text(items[-1].content)
    assert "note" in llm_text(items[-1].content)


def test_begin_turn_without_reminders_appends_nothing(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("hello")
    assert all(not item.metadata.system_reminder for item in runtime.history.items())

    runtime.register_system_reminder_provider(lambda: [])
    runtime.begin_turn("again")
    assert all(not item.metadata.system_reminder for item in runtime.history.items())


def test_begin_turn_survives_throwing_provider(tmp_path):
    runtime = _runtime(tmp_path)

    def broken():
        raise RuntimeError("boom")

    runtime.register_system_reminder_provider(broken)
    runtime.begin_turn("hello")

    items = list(runtime.history.items())
    assert llm_text(items[-1].content) == "hello"
    assert all(not item.metadata.system_reminder for item in items)


def test_begin_plan_turn_injects_reminder_too(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="note")])

    runtime.begin_plan_turn("plan this")

    assert is_plan_active(runtime.run.state)
    items = list(runtime.history.items())
    assert items[-1].metadata.system_reminder is True


# ---------------------------------------------------------------------------
# context projection


@pytest.mark.asyncio
async def test_projection_keeps_reminder_in_history_order(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="note")])
    runtime.begin_turn("hello")

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)

    user_texts = [llm_text(message) for message in window.llm_messages if message.role == "user"]
    assert user_texts[-2] == "hello"
    assert "<system-reminder>" in user_texts[-1]


@pytest.mark.asyncio
async def test_reminder_does_not_strip_images_from_current_user_message():
    store = HistoryStore()
    store.append_message(
        llm_from_dict(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look at this"},
                    {"type": "image_url", "image_url": {"url": "https://example.test/pic.png"}},
                ],
            }
        )
    )
    _append_reminder(store, "note")

    builder = AdaptiveHistoryBuilder(token_budget=0)
    window = await builder.build(store, node_id="llm", run_id="r1")

    real_user = window.llm_messages[0]
    assert llm_text(real_user) == "look at this"
    assert any(isinstance(block, ImageBlock) for block in real_user.content)


@pytest.mark.asyncio
async def test_compact_flat_transcript_excludes_reminders():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "secret-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    builder = AdaptiveHistoryBuilder(token_budget=0, prompt_profile=compact_profile())
    window = await builder.build(store, node_id="compact", run_id="r1")

    transcript = "\n".join(llm_text(message) for message in window.llm_messages)
    assert "hello" in transcript
    assert "done" in transcript
    assert "secret-note" not in transcript
    assert "<system-reminder>" not in transcript


# ---------------------------------------------------------------------------
# compaction carry-forward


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


@pytest.mark.asyncio
async def test_compaction_carries_current_reminder_past_summary():
    from austere.core.agents import build_react_graph
    from austere.core.context.history_store import HistoryItemKind
    from austere.core.llm import SingleModelRouter, StreamChunk
    from austere.core.orchestration.engine import GraphEngine
    from austere.core.orchestration.nodes import COMPACT_SYSTEM_PROMPT
    from austere.core.runtime.run import Run

    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "carry-me")

    class SummaryOnlyLLM:
        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
            else:
                yield StreamChunk(delta_type="text", text="answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_reminder_carry", history=store)
    run.state.data["force_compact"] = True

    await GraphEngine(max_auto_steps=5).run(
        build_react_graph(SingleModelRouter(SummaryOnlyLLM()), ToolExecutor(LocalToolProvider())),
        run,
    )

    items = list(store.items())
    summary_index = next(i for i, item in enumerate(items) if item.kind == HistoryItemKind.SUMMARY)
    carried = [i for i, item in enumerate(items) if item.metadata.system_reminder and i > summary_index]
    assert len(carried) == 1
    assert "carry-me" in llm_text(items[carried[0]].content)

    builder = AdaptiveHistoryBuilder(token_budget=0)
    window = await builder.build(store, node_id="llm", run_id=run.id)
    projected = "\n".join(llm_text(message) for message in window.llm_messages)
    assert "carry-me" in projected


# ---------------------------------------------------------------------------
# replay invisibility


def test_history_replay_hides_reminders():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "secret-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    view = build_replay_view(store)

    texts = [getattr(entry, "text", "") for entry in view.entries]
    assert any("hello" in text for text in texts)
    assert all("secret-note" not in text for text in texts)
    assert all("<system-reminder>" not in text for text in texts)


def test_run_replay_hides_reminders(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="secret-note")])
    runtime.begin_turn("hello")
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    view = build_replay_view(runtime.run)

    prompts = [entry for entry in view.entries if isinstance(entry, ReplayUserPrompt)]
    assert prompts and all("secret-note" not in entry.text for entry in prompts)
    rendered = " ".join(str(entry) for entry in view.entries)
    assert "secret-note" not in rendered


# ---------------------------------------------------------------------------
# prompt contract


def test_contract_present_in_react_and_planner_prompts():
    assert SYSTEM_REMINDER_CONTRACT_PROMPT in ROLE_PROMPT
    assert SYSTEM_REMINDER_CONTRACT_PROMPT in PLAN_SYSTEM_PROMPT
    assert "<system-reminder>" in SYSTEM_REMINDER_CONTRACT_PROMPT


# ---------------------------------------------------------------------------
# adapter smoke: consecutive user messages stay legal


def test_anthropic_serialization_accepts_consecutive_user_messages():
    messages = [
        llm_from_dict({"role": "user", "content": "hello"}),
        system_reminder_message([SystemReminder(name="a", content="note")]),
    ]

    _system, serialized = serialize_llm_messages_to_anthropic(messages)

    assert [entry["role"] for entry in serialized] == ["user", "user"]
