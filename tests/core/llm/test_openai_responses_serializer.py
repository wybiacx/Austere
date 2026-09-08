from __future__ import annotations

from copy import deepcopy

import pytest

from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    LLMToolSchema,
    ReasoningContent,
    TextBlock,
)
from austere.core.llm.openai_responses import (
    build_openai_responses_request,
    parse_openai_responses_response,
    serialize_llm_messages_to_openai_responses,
)


def test_phase4_openai_responses_serializer_maps_text_image_tools_and_results():
    tool = LLMToolSchema(
        name="echo",
        description="Echo text.",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
    )
    request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={"temperature": 0.2, "reasoning_effort": "medium"},
        messages=[
            LLMMessage(role="system", content=[TextBlock("System.")]),
            LLMMessage(
                role="user",
                content=[
                    TextBlock("Describe this."),
                    ImageBlock(source="url", uri="https://example.test/image.png"),
                    ImageBlock(source="artifact", artifact_id="file_abc123", mime_type="image/png"),
                ],
            ),
            LLMMessage(
                role="assistant",
                tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={"text": "hi"})],
            ),
            LLMMessage(
                role="tool",
                content=[TextBlock("hi")],
                tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
            ),
        ],
        tools=[tool],
        call_kwargs={"response_format": {"type": "json_object"}},
    )

    assert request.payload == {
        "model": "gpt-test",
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Describe this."},
                    {"type": "input_image", "image_url": "https://example.test/image.png", "detail": "auto"},
                    {"type": "input_image", "file_id": "file_abc123", "detail": "auto"},
                ],
            },
            {
                "type": "function_call",
                "call_id": "call_1",
                "name": "echo",
                "arguments": '{"text":"hi"}',
            },
            {"type": "function_call_output", "call_id": "call_1", "output": "hi"},
        ],
        "instructions": "System.",
        "tools": [
            {
                "type": "function",
                "name": "echo",
                "description": "Echo text.",
                "parameters": {"type": "object", "properties": {"text": {"type": "string"}}},
                "strict": False,
            }
        ],
        "temperature": 0.2,
        "reasoning": {"effort": "medium"},
        "text": {"format": {"type": "json_object"}},
    }
    assert request.ignored_kwargs == {}


def test_phase4_openai_responses_serializer_uses_output_text_for_assistant_history_tool_loop():
    messages = [
        LLMMessage(role="user", content=[TextBlock("Use echo.")]),
        LLMMessage(
            role="assistant",
            content=[TextBlock("I will call echo.")],
            tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={"text": "hi"})],
        ),
        LLMMessage(
            role="tool",
            content=[TextBlock("hi")],
            tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
        ),
    ]

    _instructions, input_items = serialize_llm_messages_to_openai_responses(messages)

    assert input_items == [
        {"role": "user", "content": [{"type": "input_text", "text": "Use echo."}]},
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "I will call echo."}],
        },
        {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'},
        {"type": "function_call_output", "call_id": "call_1", "output": "hi"},
    ]


def test_phase4_openai_responses_input_promotes_function_call_id_to_call_id():
    result = parse_openai_responses_response(
        {
            "output": [
                {
                    "type": "function_call",
                    "id": "fc_only",
                    "name": "echo",
                    "arguments": '{"text":"hi"}',
                    "status": "completed",
                }
            ]
        }
    )
    assert result.message is not None
    # 解析侧 fallback:id-only item 的工具调用 id 取 id 值,
    # 配对的 function_call_output.call_id 也会用同一个值。
    assert result.message.tool_calls[0].id == "fc_only"

    _instructions, input_items = serialize_llm_messages_to_openai_responses([result.message])

    # input 侧 call_id 必填:id 提升为 call_id,与配对 output 保持一致;status 仍剥离。
    assert input_items == [
        {
            "type": "function_call",
            "call_id": "fc_only",
            "name": "echo",
            "arguments": '{"text":"hi"}',
        }
    ]


def test_phase4_openai_responses_input_strips_message_item_id_and_status():
    message_item = {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "done"}],
        "status": "completed",
    }
    result = parse_openai_responses_response({"output": [message_item]})
    assert result.message is not None

    _instructions, input_items = serialize_llm_messages_to_openai_responses([result.message])

    assert input_items == [
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "done"}],
        }
    ]
    assert result.message.metadata["responses_output_items"] == [message_item]


def test_phase4_openai_responses_input_sanitize_does_not_mutate_metadata():
    function_call_item = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "echo",
        "arguments": '{"text":"hi"}',
        "status": "completed",
    }
    result = parse_openai_responses_response({"output": [dict(function_call_item)]})
    assert result.message is not None

    _instructions, input_items = serialize_llm_messages_to_openai_responses([result.message])

    assert input_items == [
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "echo",
            "arguments": '{"text":"hi"}',
        }
    ]
    assert result.message.metadata["responses_output_items"] == [function_call_item]


@pytest.mark.parametrize(
    ("fields", "expected_fields"),
    [
        ({}, {}),
        ({"async": True}, {"async": True}),
        ({"async": False}, {"async": False}),
        ({"async": None}, {}),
        ({"async_": True}, {"async": True}),
        ({"async_": False}, {"async": False}),
        ({"async_": None}, {}),
        ({"async": False, "async_": True}, {"async": False}),
        ({"async": True, "async_": False}, {"async": True}),
        ({"async": None, "async_": True}, {}),
    ],
)
@pytest.mark.parametrize("id_only", [False, True])
def test_responses_input_normalizes_async_alias_without_mutating_history(fields, expected_fields, id_only):
    item = {
        "type": "function_call",
        "id": "call_1" if id_only else "fc_1",
        "name": "echo",
        "arguments": '{"text":"hi"}',
        "status": "completed",
        **fields,
    }
    if not id_only:
        item["call_id"] = "call_1"
    message = LLMMessage(role="assistant", metadata={"responses_output_items": [item]})
    original = deepcopy(message.metadata)
    tool_result = LLMMessage(
        role="tool",
        tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
    )

    _, input_items = serialize_llm_messages_to_openai_responses([message, tool_result])

    assert input_items == [
        {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}', **expected_fields},
        {"type": "function_call_output", "call_id": "call_1", "output": "hi"},
    ]
    assert message.metadata == original


def test_phase4_openai_responses_does_not_synthesize_reasoning_input_items():
    message = LLMMessage(
        role="assistant",
        reasoning=ReasoningContent(
            text="provider-neutral reasoning",
            details=[{"type": "reasoning", "id": "rs_other", "summary": []}],
            metadata={"wire_format": "anthropic_messages"},
        ),
        tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={"text": "hi"})],
    )

    _instructions, input_items = serialize_llm_messages_to_openai_responses([message])

    assert input_items == [{"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'}]


def test_phase4_openai_responses_rejects_extra_body_global_passthrough():
    request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={"extra_body": {"foo": 1}},
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
    )

    assert "foo" not in request.payload
    assert "extra_body" not in request.payload
    assert request.ignored_kwargs == {"extra_body": {"foo": 1}}


def test_phase4_openai_responses_translates_chat_style_json_schema_format():
    request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        call_kwargs={
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "plan",
                    "schema": {"type": "object", "properties": {"steps": {"type": "array"}}},
                    "strict": True,
                },
            }
        },
    )

    assert request.payload["text"] == {
        "format": {
            "type": "json_schema",
            "name": "plan",
            "schema": {"type": "object", "properties": {"steps": {"type": "array"}}},
            "strict": True,
        }
    }


def test_openai_responses_tool_result_images_emit_content_parts():
    # Image-bearing function_call_output uses the content-parts form (late-2025
    # API support); text-only results keep the plain-string flatten so existing
    # wire shapes and their cached prefixes stay byte-identical.
    content: list = [
        TextBlock("read"),
        ImageBlock(source="base64", data="aGk=", mime_type="image/png", artifact_id="artifact_a"),
    ]
    _, items = serialize_llm_messages_to_openai_responses(
        [
            LLMMessage(
                role="tool",
                content=content,
                tool_result=LLMToolResult(tool_call_id="call_1", content=content),
            )
        ]
    )

    assert items == [
        {
            "type": "function_call_output",
            "call_id": "call_1",
            "output": [
                {"type": "input_text", "text": "read"},
                {"type": "input_image", "image_url": "data:image/png;base64,aGk=", "detail": "auto"},
            ],
        }
    ]
