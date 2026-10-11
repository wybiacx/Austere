from __future__ import annotations

import pytest

from austere.core.artifacts import Artifact
from austere.core.context import HistoryStore
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.context_adaptive_builder import _adaptive_window, _tool_call, _tool_observation
from tests.helpers.llm_messages import llm_assistant, llm_from_dict


def _image_observation(call_id: str, artifact_id: str, size_bytes: int) -> ToolObservation:
    return ToolObservation(
        tool_call_id=call_id,
        tool_name="read_file",
        arguments={"file_path": "shot.png"},
        result=ToolResult(
            status="ok",
            text=f"Read image file: shot.png (image/png, {size_bytes} bytes)",
            artifacts=[
                Artifact(
                    id=artifact_id,
                    name="shot.png",
                    kind="image",
                    mime_type="image/png",
                    metadata={"size_bytes": size_bytes},
                )
            ],
        ),
    )


def _tool_image_flags(messages: list[LLMMessage]) -> list[bool]:
    return [
        any(isinstance(block, ImageBlock) for block in message.tool_result.content)
        for message in messages
        if message.role == "tool"
    ]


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
    # The strip corrects the record: the surviving Attachments summary still
    # claims an image, so the marker tells the model the pixels are gone.
    assert any(
        isinstance(block, TextBlock) and "[image dropped from context: art_0_0]" in block.text
        for block in stripped.content
    )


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


@pytest.mark.asyncio
async def test_steer_message_keeps_current_turn_images_exempt():
    store = HistoryStore()
    store.append_message(_image_message("art_big", 7 * 1024 * 1024, count=2))
    store.append_message(llm_from_dict({"role": "assistant", "content": "looking"}))
    store.append_message(
        llm_from_dict({"role": "user", "content": "also check the header"}),
        metadata=HistoryMetadata(steer=True),
    )

    window = await _adaptive_window(store)

    # A steer joins the running turn instead of starting one, so the
    # over-budget current-turn images stay in the projection.
    assert _user_image_flags(window.llm_messages) == [True, False]


@pytest.mark.asyncio
async def test_tool_result_image_current_turn_stays_exempt():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "read the shot"}))
    store.append_message(llm_assistant(tool_calls=[_tool_call("call_1", name="read_file")]))
    # 13MiB exceeds the 12MiB budget on its own, yet the newest image-bearing
    # message is exempt while the turn is in flight: the image the model just
    # asked for must reach it.
    store.append_tool_observation(_image_observation("call_1", "art_tool", 13 * 1024 * 1024))

    window = await _adaptive_window(store)

    assert _tool_image_flags(window.llm_messages) == [True]


@pytest.mark.asyncio
async def test_tool_result_image_exemption_transfers_mid_turn():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "read both shots"}))
    store.append_message(llm_assistant(tool_calls=[_tool_call("call_1", name="read_file")]))
    store.append_tool_observation(_image_observation("call_1", "art_a", 7 * 1024 * 1024))
    store.append_message(llm_assistant(tool_calls=[_tool_call("call_2", name="read_file")]))
    store.append_tool_observation(_image_observation("call_2", "art_b", 7 * 1024 * 1024))

    window = await _adaptive_window(store)

    # The exemption transfers to the newest image-bearing message mid-turn:
    # 7+7MiB exceeds the budget, the older tool image is stripped (bounded
    # mid-turn prefix mutation under genuine budget pressure), the newer one
    # rides exempt. The strip covers BOTH the tool payload list and its
    # mirrored message.content, and the text remnant survives in both.
    assert _tool_image_flags(window.llm_messages) == [False, True]
    stripped = next(message for message in window.llm_messages if message.role == "tool")
    assert stripped.tool_result.content == stripped.content
    assert not any(isinstance(block, ImageBlock) for block in stripped.content)
    # The marker is merged into the surviving text block (single-block wire
    # shape preserved): without it the model would believe it saw an image
    # that was stripped before delivery.
    [text_block] = stripped.tool_result.content
    assert isinstance(text_block, TextBlock)
    assert "Read image file" in text_block.text
    assert "[image dropped from context: art_a]" in text_block.text


@pytest.mark.asyncio
async def test_tool_result_images_over_budget_in_parallel_batch_strip_oldest():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "read both"}))
    store.append_message(
        llm_assistant(tool_calls=[_tool_call("call_1", name="read_file"), _tool_call("call_2", name="read_file")])
    )
    store.append_tool_observation(_image_observation("call_1", "art_a", 7 * 1024 * 1024))
    store.append_tool_observation(_image_observation("call_2", "art_b", 7 * 1024 * 1024))

    window = await _adaptive_window(store)

    # Same-batch results are ordered messages too: the accepted consequence of
    # newest-only exemption is that an over-budget older sibling is stripped
    # before the model ever saw it — its text remnant stays.
    assert _tool_image_flags(window.llm_messages) == [False, True]


@pytest.mark.asyncio
async def test_tool_result_image_flip_once_across_sequential_builds():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "read the shot"}))
    store.append_message(llm_assistant(tool_calls=[_tool_call("call_1", name="read_file")]))
    store.append_tool_observation(_image_observation("call_1", "art_a", 7 * 1024 * 1024))

    first = await _adaptive_window(store)
    assert _tool_image_flags(first.llm_messages) == [True]

    store.append_message(llm_assistant(tool_calls=[_tool_call("call_2", name="read_file")]))
    store.append_tool_observation(_image_observation("call_2", "art_b", 7 * 1024 * 1024))

    second = await _adaptive_window(store)
    # kept → stripped happens at most once per message: once art_a loses the
    # exemption to art_b and the budget forces the strip, later builds keep
    # that outcome (load only grows).
    assert _tool_image_flags(second.llm_messages) == [False, True]

    third = await _adaptive_window(store)
    assert _tool_image_flags(third.llm_messages) == [False, True]
