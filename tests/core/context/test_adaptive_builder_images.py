from __future__ import annotations

import pytest

from austere.core.context import HistoryStore
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock
from tests.helpers.context_adaptive_builder import _adaptive_window, _tool_call, _tool_observation
from tests.helpers.llm_messages import llm_assistant, llm_from_dict


def _image_message(artifact_id: str, size_bytes: int, count: int = 1) -> LLMMessage:
    blocks: list = [TextBlock(f"Attachments:\n- shot.png (image, image/png, artifact_id={artifact_id})")]
    blocks.extend(
        ImageBlock(
            source="artifact",
            artifact_id=f"{artifact_id}_{index}",
            mime_type="image/png",
            metadata={"size_bytes": size_bytes},
        )
        for index in range(count)
    )
    return LLMMessage(role="user", content=blocks)


def _image_turn(store: HistoryStore, artifact_id: str, size_bytes: int) -> None:
    store.append_message(_image_message(artifact_id, size_bytes))
    store.append_message(llm_from_dict({"role": "assistant", "content": "ok"}))


def _user_image_flags(messages: list[LLMMessage]) -> list[bool]:
    return [
        any(isinstance(block, ImageBlock) for block in message.content)
        for message in messages
        if message.role == "user"
    ]


@pytest.mark.asyncio
async def test_m3_adaptive_builder_keeps_historical_images_under_byte_budget():
    store = HistoryStore()
    for turn in range(3):
        _image_turn(store, f"art_{turn}", 1024 * 1024)

    window = await _adaptive_window(store)

    assert _user_image_flags(window.llm_messages) == [True, True, True]


@pytest.mark.asyncio
async def test_m3_adaptive_builder_drops_oldest_images_over_byte_budget():
    store = HistoryStore()
    for turn in range(3):
        _image_turn(store, f"art_{turn}", 5 * 1024 * 1024)

    window = await _adaptive_window(store)

    # 3 x 5MiB exceeds the 12MiB budget: the oldest image is stripped, the two
    # newest ride the stable prefix, and the text summary line survives.
    assert _user_image_flags(window.llm_messages) == [False, True, True]
    stripped = next(message for message in window.llm_messages if message.role == "user")
    assert any(isinstance(block, TextBlock) and "art_0" in block.text for block in stripped.content)


@pytest.mark.asyncio
async def test_m3_adaptive_builder_never_strips_current_turn_images():
    store = HistoryStore()
    _image_turn(store, "art_old", 1024 * 1024)
    # Current turn (no reply yet): two 7MiB images in one message exceed the
    # 12MiB budget on their own, yet must reach the LLM; the older image is
    # evicted to make room.
    store.append_message(_image_message("art_new", 7 * 1024 * 1024, count=2))

    window = await _adaptive_window(store)

    assert _user_image_flags(window.llm_messages) == [False, True]


@pytest.mark.asyncio
async def test_m3_adaptive_builder_strips_over_budget_images_once_turn_ends():
    store = HistoryStore()
    store.append_message(_image_message("art_big", 7 * 1024 * 1024, count=2))
    store.append_message(llm_from_dict({"role": "assistant", "content": "described"}))
    store.append_message(llm_from_dict({"role": "user", "content": "text-only follow-up"}))

    window = await _adaptive_window(store)

    # The exemption expires with the next real user turn: a single over-budget
    # multi-image message cannot pin the request payload above provider caps
    # forever, so a run that hit request-too-large self-heals even when the
    # follow-up carries no image.
    assert _user_image_flags(window.llm_messages) == [False, False]


@pytest.mark.asyncio
async def test_m3_adaptive_builder_keeps_current_turn_images_through_tool_loop_and_reminders():
    store = HistoryStore()
    store.append_message(_image_message("art_big", 7 * 1024 * 1024, count=2))
    store.append_message(
        LLMMessage(role="user", content=[TextBlock("<runtime-reminder>note</runtime-reminder>")]),
        metadata=HistoryMetadata(runtime_reminder=True),
    )
    store.append_message(llm_assistant(tool_calls=[_tool_call("call_1")]))
    store.append_tool_observation(_tool_observation("call_1"))

    window = await _adaptive_window(store)

    # Reminder (user-role) and same-turn tool-loop messages do not end the
    # turn: the over-budget current-turn images stay in the projection.
    assert _user_image_flags(window.llm_messages) == [True, False]
