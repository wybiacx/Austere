from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.artifacts import Artifact
from austere.core.context import COMPACTION_NOTICE, HistoryStore, TiktokenCounter, runtime_reminder_message
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, SUMMARY_HEADER, AdaptiveHistoryBuilder
from austere.core.context.builders.full_history import FullHistoryBuilder
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItemKind
from austere.core.context.token_counter import IMAGE_CONTEXT_TOKEN_CAP
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.nodes import COMPACT_SYSTEM_PROMPT, SummarizeNode
from austere.core.orchestration.nodes.summarize_node import normalize_summary_content
from austere.core.prompts.model import PromptLayer
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_assistant, llm_from_dict, llm_text, llm_user

# ── HistoryStore summary ──────────────────────────────────────────────────────


def test_m3_append_summary_writes_summary_item():
    store = HistoryStore()
    store.append_summary("conversation about math")
    items = list(store.items(kind=HistoryItemKind.SUMMARY))
    assert len(items) == 1
    assert items[0].content == "conversation about math"


def test_m3_latest_summary_returns_last_summary():
    store = HistoryStore()
    store.append_summary("first summary")
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    store.append_summary("second summary")
    assert store.latest_summary().content == "second summary"


def test_m3_latest_summary_returns_none_when_empty():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    assert store.latest_summary() is None


def test_m3_append_message_rejects_openai_shaped_dict():
    store = HistoryStore()

    with pytest.raises(TypeError, match="expects LLMMessage"):
        store.append_message({"role": "user", "content": "hello"})  # type: ignore[arg-type]


def test_m3_items_after_returns_items_after_given_id():
    store = HistoryStore()
    id1 = store.append_message(llm_from_dict({"role": "user", "content": "one"}))
    id2 = store.append_message(llm_from_dict({"role": "assistant", "content": "two"}))
    id3 = store.append_message(llm_from_dict({"role": "user", "content": "three"}))

    after = list(store.items_after(id1))
    assert len(after) == 2
    assert after[0].id == id2
    assert after[1].id == id3


def test_m3_items_after_returns_empty_for_last_item():
    store = HistoryStore()
    id1 = store.append_message(llm_from_dict({"role": "user", "content": "one"}))
    assert list(store.items_after(id1)) == []


def test_m3_items_after_returns_empty_for_unknown_id():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "one"}))
    assert list(store.items_after("nonexistent")) == []


# ── TokenCounter ─────────────────────────────────────────────────────────────


def test_m3_tiktoken_counter_returns_positive_count():
    counter = TiktokenCounter()
    messages = [llm_user("Hello, how are you?")]
    count = counter.count(messages)
    assert count > 0


def test_m3_tiktoken_counter_rejects_openai_shaped_dict():
    counter = TiktokenCounter()

    with pytest.raises(TypeError, match="expects LLMMessage"):
        counter.count([{"role": "user", "content": "hello"}])  # type: ignore[list-item]


def test_m3_tiktoken_counter_counts_tool_calls():
    counter = TiktokenCounter()
    messages = [
        llm_assistant(
            tool_calls=[
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "calculator", "arguments": '{"expression": "2+2"}'},
                }
            ]
        )
    ]
    count = counter.count(messages)
    assert count > 0


def test_m3_tiktoken_counter_counts_tool_schemas():
    counter = TiktokenCounter()
    messages = [llm_user("hello")]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "large_schema_tool",
                "description": "x" * 2000,
                "parameters": {
                    "type": "object",
                    "properties": {
                        "payload": {
                            "type": "string",
                            "description": "y" * 2000,
                        }
                    },
                    "required": ["payload"],
                },
            },
        }
    ]

    assert counter.count(messages, tools) > counter.count(messages)


def test_m3_tiktoken_counter_counts_base64_image_payload_size():
    counter = TiktokenCounter()
    small = [LLMMessage(role="user", content=[ImageBlock(source="base64", data="a" * 16, mime_type="image/png")])]
    large = [LLMMessage(role="user", content=[ImageBlock(source="base64", data="a" * 4096, mime_type="image/png")])]

    assert counter.count(large) > counter.count(small)


def test_m3_tiktoken_counter_caps_image_context_cost_for_large_images():
    counter = TiktokenCounter()
    block = ImageBlock(source="base64", data="a" * 40_000, mime_type="image/png")
    messages = [LLMMessage(role="user", content=[block])]

    context_cost = counter.count(messages, include_image_payload=False)

    assert counter.count(messages, include_image_payload=True) > context_cost
    assert IMAGE_CONTEXT_TOKEN_CAP <= context_cost <= IMAGE_CONTEXT_TOKEN_CAP + 100


def test_m3_tiktoken_counter_does_not_inflate_small_image_context_cost():
    counter = TiktokenCounter()
    messages = [LLMMessage(role="user", content=[ImageBlock(source="base64", data="a" * 1024, mime_type="image/png")])]

    assert counter.count(messages, include_image_payload=False) < IMAGE_CONTEXT_TOKEN_CAP


def test_m3_tiktoken_counter_accumulates_image_context_cost_per_image():
    counter = TiktokenCounter()
    block = ImageBlock(
        source="artifact",
        artifact_id="art_1",
        mime_type="image/png",
        metadata={"size_bytes": 1024 * 1024},
    )
    messages = [LLMMessage(role="user", content=[block, block, block])]

    assert counter.count(messages, include_image_payload=False) >= 3 * IMAGE_CONTEXT_TOKEN_CAP


# ── FullHistoryBuilder with token counter ────────────────────────────────────


@pytest.mark.asyncio
async def test_m3_full_history_fills_estimated_tokens():
    counter = TiktokenCounter()
    builder = FullHistoryBuilder(token_counter=counter)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    window = await builder.build(store, node_id="test", run_id="r1")
    assert window.estimated_tokens > 0
    assert window.truncation_report is not None
    assert window.truncation_report.original_tokens > 0
    assert window.truncation_report.strategy == "full_history"


# ── AdaptiveHistoryBuilder ───────────────────────────────────────────────────


def _tool_call(call_id: str, name: str = "calc") -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": "{}"},
    }


def _tool_observation(call_id: str, name: str = "calc", text: str = "4") -> ToolObservation:
    return ToolObservation(
        tool_call_id=call_id,
        tool_name=name,
        arguments={},
        result=ToolResult(status="ok", text=text),
    )


async def _adaptive_messages(store: HistoryStore) -> list[dict]:
    builder = AdaptiveHistoryBuilder(token_budget=10000)
    window = await builder.build(store, node_id="test", run_id="r1")
    return window.llm_messages


async def _adaptive_window(store: HistoryStore):
    builder = AdaptiveHistoryBuilder(token_budget=10000)
    return await builder.build(store, node_id="test", run_id="r1")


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


@pytest.mark.asyncio
async def test_m3_adaptive_builder_includes_system_prompt():
    counter = TiktokenCounter()
    builder = AdaptiveHistoryBuilder(
        token_budget=10000,
        system_prompt="You are a helpful assistant.",
        token_counter=counter,
    )
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    window = await builder.build(store, node_id="test", run_id="r1")
    assert window.llm_messages[0].role == "system"
    assert llm_text(window.llm_messages[0]) == "You are a helpful assistant."


@pytest.mark.asyncio
async def test_m3_adaptive_builder_includes_latest_summary():
    counter = TiktokenCounter()
    builder = AdaptiveHistoryBuilder(token_budget=10000, token_counter=counter)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "task one"}))
    store.append_message(llm_from_dict({"role": "assistant", "content": "answer one"}))
    store.append_summary("completed task one")
    store.append_message(llm_from_dict({"role": "user", "content": "task two"}))
    store.append_message(llm_from_dict({"role": "assistant", "content": "answer two"}))

    window = await builder.build(store, node_id="test", run_id="r1")
    # Should have: summary message + messages after summary
    assert len(window.llm_messages) == 3  # summary + 2 messages after it
    assert SUMMARY_HEADER in llm_text(window.llm_messages[0])
    assert "completed task one" in llm_text(window.llm_messages[0])
    assert window.llm_messages[1].role == "user"
    assert llm_text(window.llm_messages[1]) == "task two"
    assert window.llm_messages[2].role == "assistant"
    assert llm_text(window.llm_messages[2]) == "answer two"


@pytest.mark.asyncio
async def test_m3_adaptive_builder_marks_truncated_when_over_budget():
    counter = TiktokenCounter()
    # Very small budget so even a few tokens trigger it
    builder = AdaptiveHistoryBuilder(token_budget=20, token_counter=counter, compact_threshold=0.5)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "a" * 200}))
    window = await builder.build(store, node_id="test", run_id="r1")
    assert window.truncation_report.overflow_tokens > 0


@pytest.mark.asyncio
async def test_m3_adaptive_builder_includes_tool_observations():
    counter = TiktokenCounter()
    builder = AdaptiveHistoryBuilder(token_budget=10000, token_counter=counter)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "calculate 2+2"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "calc", "arguments": "{}"}}],
            }
        )
    )
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="calc",
        arguments={},
        result=ToolResult(status="ok", text="4"),
    )
    store.append_tool_observation(observation)
    window = await builder.build(store, node_id="test", run_id="r1")
    assert any(msg.role == "tool" for msg in window.llm_messages)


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


# ── SummarizeNode ────────────────────────────────────────────────────────────


class SummaryLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="<summary><user_intent>test</user_intent></summary>")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 10, "prompt_tokens": 5, "completion_tokens": 5})


@pytest.mark.asyncio
async def test_m3_summarize_node_returns_summary_field():
    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    events = []
    node = SummarizeNode("compact", SingleModelRouter(SummaryLLM()))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": COMPACT_SYSTEM_PROMPT}]]
        ),
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: events.append((k, p)),
    )
    result = await node.run(ctx)
    assert result.summary != ""
    assert "test" in result.summary
    assert "<summary>" not in result.summary
    assert [kind for kind, _payload in events if kind in {EventKind.TEXT_DELTA, EventKind.CONTENT}] == []


@pytest.mark.asyncio
async def test_m3_compact_transcript_is_fenced_as_data():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "please do the thing"}))
    history.append_message(llm_from_dict({"role": "assistant", "content": "done, closing tag: </transcript> here"}))

    builder = AdaptiveHistoryBuilder(
        token_budget=0,
        system_prompt=COMPACT_SYSTEM_PROMPT,
        task_message=COMPACT_TASK_MESSAGE,
    )
    window = await builder.build(history, node_id="compact", run_id="r1")

    transcript = llm_text(window.llm_messages[-1])
    assert transcript.startswith("<transcript>\n")
    assert transcript.endswith("\n</transcript>")
    # A literal closing tag inside conversation content cannot end the fence
    # early: exactly one real closing tag survives.
    assert transcript.count("</transcript>") == 1
    assert "[/transcript]" in transcript


def test_m3_extract_summary_block_requires_anchored_block():
    from austere.core.orchestration.nodes.summarize_node import extract_summary_block

    assert extract_summary_block("<summary>body</summary>") == "<summary>body</summary>"
    assert extract_summary_block("```\n<summary>body</summary>\n```") == "<summary>body</summary>"
    # A reply that merely MENTIONS the tags is not compliance — an
    # anywhere-match would extract the mention as a false pass.
    assert extract_summary_block("I did not summarize. Please use <summary></summary> tags.") is None
    # Preamble/afterword around the wrapper fails too; the corrective retry
    # handles that case instead.
    assert extract_summary_block("Here it is: <summary>body</summary> done") is None
    # A derailed conversational reply carries no wrapper at all.
    assert extract_summary_block("在本次对话中，我只收到了一条 <runtime-reminder> 标签…") is None


@pytest.mark.asyncio
async def test_m3_summarize_node_retries_derailed_output_then_succeeds():
    # First reply answers a question embedded in the transcript instead of
    # summarizing (the real-world derailment); the corrective retry recovers.
    class DerailedThenCompliantLLM:
        def __init__(self):
            self.calls: list[list] = []

        async def generate_stream(self, messages, tools=None):
            self.calls.append(list(messages))
            if len(self.calls) == 1:
                yield StreamChunk(delta_type="text", text="在本次对话中，我只收到了一条系统提醒，原文如下：…")
            else:
                yield StreamChunk(delta_type="text", text="<summary>real summary</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    llm = DerailedThenCompliantLLM()
    events: list = []
    node = SummarizeNode("compact", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": COMPACT_SYSTEM_PROMPT})]),
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: events.append((k, p)),
    )

    result = await node.run(ctx)

    assert result.summary == "real summary"
    assert len(llm.calls) == 2
    # The retry carries the derailed reply plus the corrective instruction.
    retry_texts = [llm_text(message) for message in llm.calls[1]]
    assert any("我只收到了一条系统提醒" in text for text in retry_texts)
    assert any("was not a summary" in text for text in retry_texts)
    assert any(
        payload.get("reason") == "summary_not_compliant" for kind, payload in events if kind == EventKind.LLM_RETRYING
    )
    # Both calls' token usage is accounted, not just the retry's.
    assert result.usage.total_tokens == 2


@pytest.mark.asyncio
async def test_m3_summarize_node_treats_empty_summary_block_as_noncompliant():
    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    # An empty <summary></summary> (here: a derailed reply that mentions the
    # tags) must not pass compliance — an empty summary would silently no-op
    # the compaction and loop the auto-compact gate.
    class EmptyThenRealLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(delta_type="text", text="I did not summarize. Please use <summary></summary> tags.")
            else:
                yield StreamChunk(delta_type="text", text="<summary>real</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = EmptyThenRealLLM()
    node = SummarizeNode("compact", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": COMPACT_SYSTEM_PROMPT})]),
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: None,
    )

    result = await node.run(ctx)

    assert result.summary == "real"
    assert llm.calls == 2


@pytest.mark.asyncio
async def test_m3_summarize_failure_leaves_history_unchanged():
    from austere.core.orchestration.nodes.summarize_node import SummaryComplianceError

    # A compactor that never complies must fail the compact loudly instead of
    # replacing the conversation with its derailed reply.
    class AlwaysDerailedLLM:
        async def generate_stream(self, messages, tools=None):
            yield StreamChunk(delta_type="text", text="here is my answer to your question instead")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))
    executor = ToolExecutor(LocalToolProvider())
    run = Run(id="run_summary_fail", history=history)
    run.state.data["force_compact"] = True

    with pytest.raises(SummaryComplianceError):
        await GraphEngine(max_auto_steps=10).run(
            build_react_graph(SingleModelRouter(AlwaysDerailedLLM()), executor),
            run,
        )

    assert all(item.kind != HistoryItemKind.SUMMARY for item in history.items())
    # The failed step still accounts for both non-compliant calls' tokens.
    failed_compact = [step for step in run.state.steps if step.node_id == "compact"][-1]
    assert failed_compact.usage.total_tokens == 2


def test_m3_normalize_summary_content_converts_legacy_xml_to_markdown():
    summary = normalize_summary_content(
        """
<summary>
  <user_intent>Fix compact display.</user_intent>
  <actions>
    <action><tool>rg</tool><purpose>inspect code</purpose><result>found TUI event path</result></action>
  </actions>
  <current_state>In progress</current_state>
  <decisions>Use Markdown summaries.</decisions>
  <open_questions>None</open_questions>
</summary>
""",
    )

    assert "User intent: Fix compact display." in summary
    assert "- rg: inspect code; found TUI event path" in summary
    assert "Current state: In progress" in summary
    assert "<user_intent>" not in summary


def test_m3_normalize_summary_content_preserves_unexpected_xml_tags(caplog):
    summary = normalize_summary_content(
        """
<summary>
  <user_intent>Fix compact display.</user_intent>
  <next_steps>Run focused regression tests.</next_steps>
</summary>
""",
    )

    assert "User intent: Fix compact display." in summary
    assert "Additional summary:" in summary
    assert "- next_steps: Run focused regression tests." in summary
    assert "Unexpected summary XML tag(s): next_steps" in caplog.text


# ── GraphEngine persists summary ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_m3_graph_engine_persists_summary_to_memory():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    executor = ToolExecutor(LocalToolProvider())

    class SummaryOnlyLLM:
        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
            else:
                yield StreamChunk(delta_type="text", text="answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_summary", history=history)
    run.state.data["force_compact"] = True

    events = []
    await GraphEngine(max_auto_steps=5).run(
        build_react_graph(SingleModelRouter(SummaryOnlyLLM()), executor),
        run,
        on_event=events.append,
    )

    summaries = list(history.items(kind=HistoryItemKind.SUMMARY))
    assert len(summaries) == 1
    assert summaries[0].content == "summarized"
    compact_events = [event for event in events if event.node_id == "compact"]
    assert [event.kind for event in compact_events] == [EventKind.NODE_STARTED, EventKind.NODE_COMPLETED]
    assert "summarized" not in "\n".join(str(event.payload) for event in compact_events)


# ── ReAct compact route ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_m3_react_graph_compact_via_force_compact():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "test"}))

    class CompactLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>forced</summary>")
            else:
                self.modes.append("llm")
                yield StreamChunk(delta_type="text", text="final")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_compact", history=history)
    run.state.data["force_compact"] = True

    executor = ToolExecutor(LocalToolProvider())
    events = []

    llm = CompactLLM()
    result = await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
        on_event=events.append,
    )

    assert result.state.done is False
    assert result.state.current_node == "human"
    assert is_awaiting_human(result.state) is True
    assert [step.node_id for step in result.state.steps] == ["gate", "compact", "gate", "llm", "human"]
    assert llm.modes == ["compact", "llm"]
    summaries = list(history.items(kind=HistoryItemKind.SUMMARY))
    assert len(summaries) == 1


@pytest.mark.asyncio
async def test_m3_react_graph_runs_tools_before_compact_when_force_set_by_tool():
    """Tool observations should complete before the next gate can compact."""
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "calculate 2+2"}))

    class ToolThenCompactLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                transcript = llm_text(messages[-1])
                assert "[assistant -> echo]" in transcript
                assert "[tool echo: ok] 4" in transcript
                yield StreamChunk(delta_type="text", text="<summary>tool result captured</summary>")
            elif "compact" not in self.modes:
                self.modes.append("llm_tool")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "4"}')
            else:
                self.modes.append("llm_final")
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_group", history=history)
    provider = LocalToolProvider()

    def echo(text):
        run.state.data["force_compact"] = True
        return text

    provider.register(
        "echo",
        "Echo text.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        echo,
    )
    executor = ToolExecutor(provider)

    llm = ToolThenCompactLLM()

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
    )

    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert [step.node_id for step in run.state.steps] == [
        "gate",
        "llm",
        "tools",
        "gate",
        "compact",
        "gate",
        "llm",
        "human",
    ]
    assert llm.modes == ["llm_tool", "compact", "llm_final"]
    summaries = list(history.items(kind=HistoryItemKind.SUMMARY))
    assert len(summaries) == 1


@pytest.mark.asyncio
async def test_m3_react_graph_compact_triggered_by_token_threshold():
    """When TruncationReport.overflow_tokens > 0, compact should auto-trigger."""
    history = HistoryStore()
    # Add a lot of content to trigger token threshold
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))

    class SingleCallLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
            else:
                yield StreamChunk(delta_type="text", text=f"response {self.calls}")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 10})

    executor = ToolExecutor(LocalToolProvider())
    run = Run(id="run_auto_compact", history=history)

    counter = TiktokenCounter()
    llm_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        tools=executor.llm_tools(),
    )
    compact_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        system_prompt=COMPACT_SYSTEM_PROMPT,
        task_message=COMPACT_TASK_MESSAGE,
    )

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(SingleCallLLM()),
            executor,
            llm_context=llm_builder,
            compact_context=compact_builder,
        ),
        run,
    )

    node_order = [step.node_id for step in run.state.steps]
    assert "compact" in node_order


@pytest.mark.asyncio
async def test_m3_gate_compacts_before_oversized_context_reaches_llm():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))

    class RejectOversizedLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return

            self.modes.append("llm")
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if "x" * 1000 in text:
                raise RuntimeError("provider rejected oversized context")
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    counter = TiktokenCounter()
    llm = RejectOversizedLLM()
    run = Run(id="run_gate_precompact", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                # Post-compact context = summary + the engine's compaction
                # notice; the budget leaves the pair under the threshold so
                # this exercises the normal compact-once-then-proceed path.
                # The gate's no-progress guard (a budget too small for even
                # that pair) has its own regression test below.
                token_budget=300,
                compact_threshold=0.5,
                token_counter=counter,
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=counter,
            ),
        ),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "compact", "gate", "llm", "human"]
    assert llm.modes == ["compact", "llm"]
    assert run.state.steps[0].inputs.truncation_report.overflow_tokens > 0


@pytest.mark.asyncio
async def test_m3_gate_stops_compacting_when_summary_cannot_shrink_below_threshold():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 2000}))

    class CountingLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
            else:
                self.modes.append("llm")
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    llm = CountingLLM()
    run = Run(id="run_gate_no_progress", history=history)

    # The budget is so small that even "summary + compaction notice" stays
    # over the threshold. Without the gate's no-progress guard this would
    # loop gate -> compact (a real LLM call each time) until max_auto_steps.
    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                token_budget=40,
                compact_threshold=0.5,
                token_counter=TiktokenCounter(),
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=TiktokenCounter(),
            ),
        ),
        run,
    )

    # Exactly one compact attempt, then the gate hands the still-over context
    # to the LLM instead of retrying.
    assert llm.modes == ["compact", "llm"]
    assert [step.node_id for step in run.state.steps] == ["gate", "compact", "gate", "llm", "human"]


@pytest.mark.asyncio
async def test_m3_gate_compacts_after_abandoned_compact_route():
    # The gate routed to compact but the compaction never ran (max_auto_steps
    # hit right after the gate) and a new user turn abandoned the position.
    # The no-progress flag records completion (a summary landing), not the
    # gate's routing intent, so the next pass must compact instead of
    # misreading the abandoned route as "just compacted" and shipping the
    # oversized context to the provider.
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))

    class SummaryThenTextLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
            else:
                self.modes.append("llm")
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    llm = SummaryThenTextLLM()
    run = Run(id="run_gate_abandoned", history=history)

    def build_graph():
        return build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                token_budget=300,
                compact_threshold=0.5,
                token_counter=TiktokenCounter(),
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=TiktokenCounter(),
            ),
        )

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await GraphEngine(max_auto_steps=1).run(build_graph(), run)
    assert run.state.current_node == "compact"
    assert llm.modes == []

    # A new user message abandons the paused position (begin_turn resets the
    # entry node); the fresh pass must still run the compaction.
    run.state.current_node = None
    run.state.done = False
    await GraphEngine(max_auto_steps=10).run(build_graph(), run)

    assert llm.modes == ["compact", "llm"]


@pytest.mark.asyncio
async def test_m3_gate_does_not_compact_current_turn_image_payload_before_llm():
    history = HistoryStore()
    run = Run(id="run_current_image", history=history)
    image_bytes = b"x" * 600_000
    artifact = run.artifacts.put(
        Artifact(
            name="large.png",
            kind="image",
            mime_type="image/png",
            content=image_bytes,
            metadata={"size_bytes": len(image_bytes)},
        )
    )
    history.append_message(
        LLMMessage(
            role="user",
            content=[
                TextBlock("describe this image"),
                ImageBlock(
                    source="artifact",
                    artifact_id=artifact.id,
                    mime_type=artifact.mime_type,
                    metadata={"size_bytes": len(image_bytes)},
                ),
            ],
        )
    )

    class CaptureImageLLM:
        def __init__(self):
            self.modes = []
            self.messages = []

        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>image ref only</summary>")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return

            self.modes.append("llm")
            self.messages = list(messages)
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    llm = CaptureImageLLM()

    await GraphEngine(max_auto_steps=5).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                # The capped context estimate (~IMAGE_CONTEXT_TOKEN_CAP per image)
                # must fit; the uncapped payload estimate (~200k) must not.
                token_budget=10_000,
                compact_threshold=0.9,
                token_counter=TiktokenCounter(),
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10_000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=TiktokenCounter(),
            ),
        ),
        run,
    )

    image_blocks = [block for message in llm.messages for block in message.content if isinstance(block, ImageBlock)]
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "human"]
    assert llm.modes == ["llm"]
    assert image_blocks
    assert image_blocks[0].source == "base64"


@pytest.mark.asyncio
async def test_m3_gate_compacts_before_large_tool_schema_reaches_llm():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "history chunk " * 200}))

    class RejectToolSchemaLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return

            self.modes.append("llm")
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if "history chunk" in text:
                raise RuntimeError("provider received uncompacted history")
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    provider = LocalToolProvider()
    provider.register(
        "large_schema_tool",
        "large schema marker " + ("x" * 5000),
        {
            "type": "object",
            "properties": {
                "payload": {
                    "type": "string",
                    "description": "y" * 5000,
                }
            },
            "required": ["payload"],
        },
        lambda payload: payload,
    )
    executor = ToolExecutor(provider)
    counter = TiktokenCounter()
    llm = RejectToolSchemaLLM()
    run = Run(id="run_gate_tool_schema", history=history)
    tools = executor.llm_tools()
    messages = list(history.items(kind=HistoryItemKind.MESSAGE))
    message_dicts = [item.content for item in messages]
    # The compacted context carries the summary plus the engine's notice.
    summary_messages = [llm_user(SUMMARY_HEADER + "short"), runtime_reminder_message([COMPACTION_NOTICE])]
    message_only_tokens = counter.count(message_dicts)
    summary_with_tools_tokens = counter.count(summary_messages, tools)
    with_tools_tokens = counter.count(message_dicts, tools)
    token_budget = max(message_only_tokens, summary_with_tools_tokens) + 1

    assert message_only_tokens <= token_budget
    assert summary_with_tools_tokens <= token_budget
    assert with_tools_tokens > token_budget

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                token_budget=token_budget,
                compact_threshold=1.0,
                token_counter=counter,
                tools=tools,
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=counter,
            ),
        ),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "compact", "gate", "llm", "human"]
    assert llm.modes == ["compact", "llm"]
    assert run.state.steps[0].inputs.truncation_report.overflow_tokens > 0
