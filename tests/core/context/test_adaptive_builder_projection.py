from __future__ import annotations

import pytest

from austere.core.context import HistoryStore, TiktokenCounter
from austere.core.context.builders.adaptive import SUMMARY_HEADER, AdaptiveHistoryBuilder
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict, llm_text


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
async def test_adaptive_builder_reasoning_blobs_do_not_trigger_overflow():
    # 协议 blob(encrypted_content 等)不按文本计:200k 字符的加密 reasoning
    # 不应把远未满的 context 推过 compact 阈值。
    counter = TiktokenCounter()
    builder = AdaptiveHistoryBuilder(token_budget=42_000, token_counter=counter)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    store.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": "done",
                "reasoning_details": [
                    {
                        "type": "reasoning",
                        "id": "rs_1",
                        "encrypted_content": "x" * 200_000,
                        "summary": [{"type": "summary_text", "text": "short summary"}],
                    }
                ],
            }
        )
    )

    window = await builder.build(store, node_id="test", run_id="r1")

    assert window.truncation_report.overflow_tokens == 0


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
