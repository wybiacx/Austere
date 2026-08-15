from __future__ import annotations

import pytest

from austere.core.context import HistoryStore
from austere.core.context.builders.adaptive import SUMMARY_HEADER, AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm.messages import LLMMessage
from austere.core.prompts.model import PromptLayer
from tests.helpers.context_adaptive_builder import _adaptive_window, _tool_call, _tool_observation
from tests.helpers.llm_messages import llm_from_dict, llm_text


async def _adaptive_messages(store: HistoryStore) -> list[dict]:
    builder = AdaptiveHistoryBuilder(token_budget=10000)
    window = await builder.build(store, node_id="test", run_id="r1")
    return window.llm_messages


@pytest.mark.asyncio
async def test_m3_adaptive_builder_preserves_reasoning_from_plain_assistant_history():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": "answer",
                "reasoning": "hidden",
                "reasoning_content": "hidden deepseek",
                "reasoning_details": [{"type": "summary", "text": "hidden details"}],
            }
        )
    )

    messages = await _adaptive_messages(store)

    assert [(message.role, llm_text(message)) for message in messages] == [("user", "hello"), ("assistant", "answer")]
    assert messages[1].reasoning is not None
    assert messages[1].reasoning.text == "hidden"
    assert messages[1].reasoning.details == [{"type": "summary", "text": "hidden details"}]


@pytest.mark.asyncio
async def test_m3_adaptive_builder_drops_reasoning_only_assistant_history():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "hidden answer that must not be replayed",
            }
        )
    )
    store.append_message(llm_from_dict({"role": "user", "content": "next"}))

    messages = await _adaptive_messages(store)

    assert [(message.role, llm_text(message)) for message in messages] == [("user", "hello"), ("user", "next")]


@pytest.mark.asyncio
async def test_m3_adaptive_builder_preserves_reasoning_from_historical_tool_turn():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "calculate"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "need a tool",
                "tool_calls": [_tool_call("call_1")],
            }
        )
    )
    store.append_tool_observation(_tool_observation("call_1"))
    store.append_message(
        llm_from_dict({"role": "assistant", "content": "answer", "reasoning_content": "final thought"})
    )
    store.append_message(llm_from_dict({"role": "user", "content": "next task"}))

    messages = await _adaptive_messages(store)

    assert messages[1].role == "assistant"
    assert not messages[1].content
    assert [call.id for call in messages[1].tool_calls] == ["call_1"]
    assert messages[1].reasoning is not None
    assert messages[1].reasoning.text == "need a tool"
    assert messages[2].role == "tool"
    assert messages[2].tool_result is not None
    assert messages[2].tool_result.tool_call_id == "call_1"
    assert messages[3].role == "assistant"
    assert llm_text(messages[3]) == "answer"
    assert messages[3].reasoning is not None
    assert messages[3].reasoning.text == "final thought"


@pytest.mark.asyncio
async def test_m3_adaptive_builder_preserves_current_tool_call_reasoning_after_tool_result():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "old task"}))
    store.append_message(
        llm_from_dict({"role": "assistant", "content": "old answer", "reasoning_content": "old hidden"})
    )
    store.append_message(llm_from_dict({"role": "user", "content": "calculate"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "need a tool",
                "tool_calls": [_tool_call("call_1")],
            }
        )
    )
    store.append_tool_observation(_tool_observation("call_1"))

    window = await _adaptive_window(store)
    messages = window.llm_messages

    assert messages[1].role == "assistant"
    assert llm_text(messages[1]) == "old answer"
    assert messages[1].reasoning is not None
    assert messages[1].reasoning.text == "old hidden"
    assert messages[3].role == "assistant"
    assert not messages[3].content
    assert [call.id for call in messages[3].tool_calls] == ["call_1"]
    assert window.llm_messages[3].reasoning is not None
    assert window.llm_messages[3].reasoning.text == "need a tool"
    assert messages[4].role == "tool"


@pytest.mark.asyncio
async def test_m3_adaptive_builder_preserves_current_tool_reasoning_after_summary():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "calculate"}))
    store.append_summary("current task: calculate")
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "need a tool after compaction",
                "tool_calls": [_tool_call("call_1")],
            }
        )
    )
    store.append_tool_observation(_tool_observation("call_1"))

    window = await _adaptive_window(store)
    messages = window.llm_messages

    assert messages[0].role == "user"
    assert SUMMARY_HEADER in llm_text(messages[0])
    assert messages[1].role == "assistant"
    assert not messages[1].content
    assert [call.id for call in messages[1].tool_calls] == ["call_1"]
    assert window.llm_messages[1].reasoning is not None
    assert window.llm_messages[1].reasoning.text == "need a tool after compaction"
    assert messages[2].role == "tool"


@pytest.mark.asyncio
async def test_m3_adaptive_builder_does_not_treat_user_instruction_as_turn_boundary():
    builder = AdaptiveHistoryBuilder(
        token_budget=10000,
        instruction_layers=(
            PromptLayer(name="instructions.user", role="user", content="Follow project instructions."),
        ),
    )
    store = HistoryStore()
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "orphaned tool thought",
                "tool_calls": [_tool_call("call_1")],
            }
        )
    )
    store.append_tool_observation(_tool_observation("call_1"))

    window = await builder.build(store, node_id="test", run_id="r1")

    assert window.llm_messages[0].role == "user"
    assert llm_text(window.llm_messages[0]) == "Follow project instructions."
    assert window.llm_messages[1].role == "assistant"
    assert not window.llm_messages[1].content
    assert [call.id for call in window.llm_messages[1].tool_calls] == ["call_1"]
    assert window.llm_messages[2].role == "tool"


@pytest.mark.asyncio
async def test_m3_adaptive_builder_preserves_current_multistep_tool_call_reasoning():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "calculate twice"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning": "first thought",
                "tool_calls": [_tool_call("call_1")],
            }
        )
    )
    store.append_tool_observation(_tool_observation("call_1"))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "second thought",
                "reasoning_details": [{"type": "text", "text": "detail"}],
                "tool_calls": [_tool_call("call_2")],
            }
        )
    )
    store.append_tool_observation(_tool_observation("call_2"))

    window = await _adaptive_window(store)
    messages = window.llm_messages

    assert messages[1].reasoning is not None
    assert messages[1].reasoning.text == "first thought"
    assert messages[3].reasoning is not None
    assert messages[3].reasoning.text == "second thought"
    assert messages[3].reasoning.details == [{"type": "text", "text": "detail"}]
    assert window.llm_messages[1].reasoning is not None
    assert window.llm_messages[1].reasoning.text == "first thought"
    assert window.llm_messages[3].reasoning is not None
    assert window.llm_messages[3].reasoning.text == "second thought"


@pytest.mark.asyncio
async def test_m3_adaptive_builder_preserves_current_final_answer_reasoning():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "calculate"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "need a tool",
                "tool_calls": [_tool_call("call_1")],
            }
        )
    )
    store.append_tool_observation(_tool_observation("call_1"))
    store.append_message(
        llm_from_dict({"role": "assistant", "content": "answer", "reasoning_content": "final thought"})
    )

    messages = await _adaptive_messages(store)

    assert messages[1].role == "assistant"
    assert not messages[1].content
    assert [call.id for call in messages[1].tool_calls] == ["call_1"]
    assert messages[2].role == "tool"
    assert messages[3].role == "assistant"
    assert llm_text(messages[3]) == "answer"
    assert messages[3].reasoning is not None
    assert messages[3].reasoning.text == "final thought"


@pytest.mark.asyncio
async def test_m3_adaptive_builder_reasoning_projection_does_not_mutate_memory():
    store = HistoryStore()
    message = {
        "role": "assistant",
        "content": "answer",
        "reasoning": "hidden",
        "reasoning_content": "hidden deepseek",
        "reasoning_details": [{"type": "summary", "text": "hidden details"}],
    }
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    store.append_message(llm_from_dict(message))

    messages = await _adaptive_messages(store)

    assert messages[1].role == "assistant"
    assert llm_text(messages[1]) == "answer"
    assert messages[1].reasoning is not None
    assert messages[1].reasoning.text == "hidden"
    assert messages[1].reasoning.details == [{"type": "summary", "text": "hidden details"}]
    stored_messages = [item.content for item in store.items(kind=HistoryItemKind.MESSAGE)]
    assert isinstance(stored_messages[1], LLMMessage)
    assert stored_messages[1].reasoning is not None
    assert stored_messages[1].reasoning.text == "hidden"
    assert stored_messages[1].reasoning.details == [{"type": "summary", "text": "hidden details"}]
    assert stored_messages[1].metadata["reasoning_content"] == "hidden deepseek"
