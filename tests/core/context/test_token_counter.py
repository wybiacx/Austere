from __future__ import annotations

import pytest

from austere.core.context.token_counter import IMAGE_CONTEXT_TOKEN_CAP, TiktokenCounter
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolResult,
    TextBlock,
)
from tests.helpers.llm_messages import llm_assistant, llm_user


def test_phase2_token_counter_counts_tool_result_content_once():
    counter = TiktokenCounter()
    content = [TextBlock("tool result text")]
    message = LLMMessage(
        role="tool",
        content=content,
        tool_result=LLMToolResult(tool_call_id="call_1", content=content),
    )

    assert counter.count([message]) == counter.count([LLMMessage(role="user", content=content)])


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
