from __future__ import annotations

from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    ReasoningContent,
    TextBlock,
)
from austere.core.llm.openai_responses import (
    parse_openai_responses_response,
    serialize_llm_messages_to_openai_responses,
)


def test_phase4_openai_responses_parser_preserves_output_items_for_tool_loop_replay():
    message_item = {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "I will call echo."}],
        "status": "completed",
    }
    function_call_item = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "echo",
        "arguments": '{"text":"hi"}',
        "status": "completed",
    }
    result = parse_openai_responses_response({"output": [message_item, function_call_item]})
    assert result.message is not None
    tool_result = LLMMessage(
        role="tool",
        content=[TextBlock("hi")],
        tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
    )

    _instructions, input_items = serialize_llm_messages_to_openai_responses([result.message, tool_result])

    assert input_items == [
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "I will call echo."}],
        },
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "echo",
            "arguments": '{"text":"hi"}',
        },
        {"type": "function_call_output", "call_id": "call_1", "output": "hi"},
    ]
    assert result.message.metadata["responses_output_items"] == [message_item, function_call_item]


def test_phase4_openai_responses_legacy_assistant_text_falls_back_to_output_text():
    message = LLMMessage(role="assistant", content=[TextBlock("legacy answer")])

    _instructions, input_items = serialize_llm_messages_to_openai_responses([message])

    assert input_items == [
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "legacy answer"}],
        }
    ]


def test_phase4_openai_responses_parser_returns_neutral_message():
    result = parse_openai_responses_response(
        {
            "output": [
                {
                    "type": "reasoning",
                    "id": "rs_1",
                    "summary": [{"type": "summary_text", "text": "Need a tool."}],
                },
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Need tool.", "annotations": []}],
                },
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_1",
                    "name": "echo",
                    "arguments": '{"text":"hi"}',
                },
            ],
            "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
        }
    )

    assert result.usage == {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
    assert result.message is not None
    assert result.message.role == "assistant"
    assert result.message.content == [TextBlock("Need tool.")]
    assert result.message.reasoning == ReasoningContent(
        details=[
            {
                "type": "reasoning",
                "id": "rs_1",
                "summary": [{"type": "summary_text", "text": "Need a tool."}],
            }
        ],
        metadata={"wire_format": "openai_responses"},
    )
    assert result.message.tool_calls == [
        LLMToolCall(
            id="call_1",
            name="echo",
            arguments={"text": "hi"},
            wire_arguments='{"text":"hi"}',
            raw={
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_1",
                "name": "echo",
                "arguments": '{"text":"hi"}',
            },
        )
    ]
    assert result.message.metadata["responses_output_items"] == [
        {
            "type": "reasoning",
            "id": "rs_1",
            "summary": [{"type": "summary_text", "text": "Need a tool."}],
        },
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "Need tool.", "annotations": []}],
        },
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_1",
            "name": "echo",
            "arguments": '{"text":"hi"}',
        },
    ]
    assert result.message_raw["tool_calls"][0]["function"]["arguments"] == '{"text":"hi"}'


def test_phase4_openai_responses_usage_maps_cached_tokens():
    result = parse_openai_responses_response(
        {
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}],
            "usage": {
                "input_tokens": 100,
                "output_tokens": 3,
                "total_tokens": 103,
                "input_tokens_details": {"cached_tokens": 80},
            },
        }
    )

    assert result.usage == {
        "prompt_tokens": 100,
        "completion_tokens": 3,
        "total_tokens": 103,
        "cache_hit_tokens": 80,
        "cache_miss_tokens": 20,
    }


def test_phase4_openai_responses_usage_maps_zero_cached_tokens():
    result = parse_openai_responses_response(
        {
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}],
            "usage": {
                "input_tokens": 100,
                "output_tokens": 3,
                "total_tokens": 103,
                "input_tokens_details": {"cached_tokens": 0},
            },
        }
    )

    assert result.usage == {
        "prompt_tokens": 100,
        "completion_tokens": 3,
        "total_tokens": 103,
        "cache_hit_tokens": 0,
        "cache_miss_tokens": 100,
    }


def test_phase4_openai_responses_round_trips_reasoning_item_for_tool_loop():
    reasoning_item = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [{"type": "summary_text", "text": "Need a tool."}],
        "encrypted_content": "encrypted_reasoning",
        "status": "completed",
    }
    result = parse_openai_responses_response(
        {
            "output": [
                reasoning_item,
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_1",
                    "name": "echo",
                    "arguments": '{"text":"hi"}',
                },
            ]
        }
    )
    assert result.message is not None
    tool_result = LLMMessage(
        role="tool",
        content=[TextBlock("hi")],
        tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
    )

    _instructions, input_items = serialize_llm_messages_to_openai_responses([result.message, tool_result])

    assert input_items == [
        {
            "type": "reasoning",
            "id": "rs_1",
            "summary": [{"type": "summary_text", "text": "Need a tool."}],
            "encrypted_content": "encrypted_reasoning",
        },
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "echo",
            "arguments": '{"text":"hi"}',
        },
        {"type": "function_call_output", "call_id": "call_1", "output": "hi"},
    ]
    _instructions, input_items_without_reasoning = serialize_llm_messages_to_openai_responses(
        [result.message, tool_result],
        include_reasoning=False,
    )
    assert input_items_without_reasoning == [
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "echo",
            "arguments": '{"text":"hi"}',
        },
        {"type": "function_call_output", "call_id": "call_1", "output": "hi"},
    ]
    # 出站清洗不改写 metadata 原件:审计原貌保留 status。
    assert result.message.metadata["responses_output_items"][0] == reasoning_item


def test_phase4_openai_responses_parser_maps_non_stream_refusal_to_text_content():
    refusal_item = {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "refusal", "refusal": "I can't help with that."}],
    }
    result = parse_openai_responses_response(
        {
            "output": [refusal_item]
        }
    )

    assert result.message is not None
    assert result.message.role == "assistant"
    assert result.message.content == [TextBlock("I can't help with that.")]
    assert result.message_raw["content"] == "I can't help with that."
    _instructions, input_items = serialize_llm_messages_to_openai_responses([result.message])
    assert input_items == [refusal_item]
