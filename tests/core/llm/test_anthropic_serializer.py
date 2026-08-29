from __future__ import annotations

from austere.core.llm.anthropic_messages import (
    build_anthropic_messages_request,
    parse_anthropic_message_response,
    serialize_llm_messages_to_anthropic,
)
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    ReasoningContent,
    TextBlock,
    normalize_tools,
)
from tests.helpers.llm_messages import llm_messages_from_dicts


def test_phase1_anthropic_serializer_moves_system_and_regroups_tool_results():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"temperature": 0.2, "response_format": {"type": "json_object"}, "extra_body": {"x": 1}},
        messages=llm_messages_from_dicts(
            [
                {"role": "system", "content": "System one."},
                {"role": "system", "content": "System two."},
                {"role": "user", "content": "use a tool"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "toolu_1",
                            "type": "function",
                            "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "toolu_1", "content": "hi"},
                {"role": "tool", "tool_call_id": "toolu_2", "content": "second"},
                {"role": "user", "content": "thanks"},
            ]
        ),
        tools=normalize_tools(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "echo",
                        "description": "Echo text.",
                        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}},
                    },
                }
            ]
        ),
    )

    assert request.payload == {
        "model": "claude-test",
        "max_tokens": 64_000,
        "temperature": 0.2,
        "system": [
            {
                "type": "text",
                "text": "System one.\n\nSystem two.",
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "use a tool"}]},
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "toolu_1", "name": "echo", "input": {"text": "hi"}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": [{"type": "text", "text": "hi"}],
                    },
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_2",
                        "content": [{"type": "text", "text": "second"}],
                    },
                ],
            },
            {
                "role": "user",
                "content": [{"type": "text", "text": "thanks", "cache_control": {"type": "ephemeral"}}],
            },
        ],
        "tools": [
            {
                "name": "echo",
                "description": "Echo text.",
                "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}},
            }
        ],
    }
    assert request.ignored_kwargs == {
        "response_format": {"type": "json_object"},
        "extra_body": {"x": 1},
    }


def test_phase1_anthropic_response_parser_returns_openai_shaped_message_for_compatibility():
    result = parse_anthropic_message_response(
        {
            "content": [
                {"type": "text", "text": "Need tool."},
                {"type": "tool_use", "id": "toolu_1", "name": "echo", "input": {"text": "hi"}},
            ],
            "usage": {"input_tokens": 1, "output_tokens": 2},
        }
    )

    assert result.usage == {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}
    assert result.message_raw == {
        "role": "assistant",
        "content": "Need tool.",
        "tool_calls": [
            {
                "id": "toolu_1",
                "type": "function",
                "function": {"name": "echo", "arguments": '{"text":"hi"}'},
            }
        ],
    }
    assert result.message is not None
    assert result.message.tool_calls == [
        LLMToolCall(
            id="toolu_1",
            name="echo",
            arguments={"text": "hi"},
            raw={"type": "tool_use", "id": "toolu_1", "name": "echo", "input": {"text": "hi"}},
        )
    ]
    assert result.message.tool_calls[0].wire_arguments == ""


def test_phase1_anthropic_usage_maps_cache_tokens():
    result = parse_anthropic_message_response(
        {
            "content": [{"type": "text", "text": "ok"}],
            "usage": {
                "input_tokens": 10,
                "output_tokens": 2,
                "cache_read_input_tokens": 70,
                "cache_creation_input_tokens": 20,
            },
        }
    )

    # Anthropic input_tokens 是未缓存残量:prompt = 10 + 70(read) + 20(creation);
    # hit + miss = prompt,与其他 adapter 的内部约定一致。
    assert result.usage == {
        "prompt_tokens": 100,
        "completion_tokens": 2,
        "total_tokens": 102,
        "cache_hit_tokens": 70,
        "cache_miss_tokens": 30,
        "cache_write_tokens": 20,
    }


def test_phase1_anthropic_serializer_helper_direct_shape():
    system, messages = serialize_llm_messages_to_anthropic(
        [
            LLMMessage(role="system", content=[TextBlock("sys")]),
            LLMMessage(role="user", content=[TextBlock("hi")]),
        ]
    )

    assert system == "sys"
    assert messages == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]


def test_phase4_anthropic_round_trips_thinking_blocks_for_tool_use():
    message = LLMMessage(
        role="assistant",
        reasoning=ReasoningContent(
            text="I should call a tool.",
            details=[{"type": "thinking", "thinking": "I should call a tool.", "signature": "sig_1"}],
        ),
        tool_calls=[LLMToolCall(id="toolu_1", name="echo", arguments={"text": "hi"})],
    )

    _system, messages = serialize_llm_messages_to_anthropic([message])

    assert messages == [
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "I should call a tool.", "signature": "sig_1"},
                {"type": "tool_use", "id": "toolu_1", "name": "echo", "input": {"text": "hi"}},
            ],
        }
    ]


def test_phase4_anthropic_does_not_synthesize_thinking_from_reasoning_text():
    message = LLMMessage(
        role="assistant",
        reasoning=ReasoningContent(text="provider-neutral reasoning"),
        tool_calls=[LLMToolCall(id="toolu_1", name="echo", arguments={"text": "hi"})],
    )

    _system, messages = serialize_llm_messages_to_anthropic([message])

    assert messages == [
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "toolu_1", "name": "echo", "input": {"text": "hi"}}],
        }
    ]


def test_anthropic_tool_result_images_serialize_as_image_source_blocks():
    # Regression lock for the read_file image path: the Anthropic tool_result
    # serializer reuses the content-block serializer, so a materialized
    # tool-result image ships as a real image source block — no bridge needed.
    from austere.core.llm.messages import ImageBlock, LLMToolResult

    content: list = [
        TextBlock("read"),
        ImageBlock(source="base64", data="aGk=", mime_type="image/png", artifact_id="artifact_a"),
    ]
    _, serialized = serialize_llm_messages_to_anthropic(
        [
            LLMMessage(
                role="tool",
                content=content,
                tool_result=LLMToolResult(tool_call_id="call_1", content=content),
            )
        ]
    )

    assert serialized == [
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "call_1",
                    "content": [
                        {"type": "text", "text": "read"},
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": "image/png", "data": "aGk="},
                        },
                    ],
                }
            ],
        }
    ]
