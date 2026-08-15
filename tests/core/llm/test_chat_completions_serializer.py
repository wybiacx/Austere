from __future__ import annotations

import pytest

from austere.core.llm.chat_completions_compatible import (
    ChatCompletionsCompatibleLLM,
    StreamParseState,
    finish_chat_completion_stream,
    parse_chat_completion_stream_chunk,
)
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolSchema,
    TextBlock,
    normalize_tools,
    serialize_llm_messages_to_openai_chat,
)
from tests.helpers.llm_messages import llm_messages_from_dicts


def test_phase1_chat_completion_serializer_roundtrips_current_text_tool_shapes():
    messages = llm_messages_from_dicts(
        [
            {"role": "system", "content": "You are concise."},
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "hi"},
        ]
    )

    assert serialize_llm_messages_to_openai_chat(messages) == [
        {"role": "system", "content": "You are concise."},
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "hi"},
    ]


def test_phase1_tool_schema_normalizes_openai_function_schema():
    [schema] = normalize_tools(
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
    )

    assert schema.name == "echo"
    assert schema.description == "Echo text."
    assert schema.input_schema == {"type": "object", "properties": {"text": {"type": "string"}}}


def test_phase2_openai_serializer_preserves_wire_reasoning_field():
    [message] = llm_messages_from_dicts(
        [
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "need a tool",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                    }
                ],
            }
        ]
    )

    assert serialize_llm_messages_to_openai_chat([message]) == [
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "need a tool",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                }
            ],
        }
    ]


@pytest.mark.asyncio
async def test_phase2_openai_adapter_serializes_neutral_messages_to_chat_request():
    llm = ChatCompletionsCompatibleLLM(
        model_name="test-model",
        api_key="not-needed",
        base_url="http://127.0.0.1/v1",
        temperature=0.2,
    )
    client = _CaptureOpenAIClient()
    llm.client = client

    await llm.generate(
        [LLMMessage(role="user", content=[TextBlock("hello")])],
        tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
    )

    assert client.calls == [
        {
            "model": "test-model",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.2,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "echo",
                        "description": "Echo text.",
                        "parameters": {"type": "object"},
                    },
                }
            ],
        }
    ]


def test_phase0_stream_parser_keeps_tool_arguments_out_of_text_chunks():
    state = StreamParseState(reasoning_details=[])
    raw_chunks = [
        {"choices": [{"delta": {"reasoning_content": "plan"}, "finish_reason": None}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_",
                                "function": {"name": "ec", "arguments": '{"text"'},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "1",
                                "function": {"name": "ho", "arguments": ':"hi"}'},
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"total_tokens": 5},
        },
    ]

    chunks = []
    for raw in raw_chunks:
        chunks.extend(parse_chat_completion_stream_chunk(raw, state))
    chunks.append(finish_chat_completion_stream(state))

    assert [chunk.delta_type for chunk in chunks] == ["reasoning", "tool_call", "tool_call", "done"]
    assert [chunk.text for chunk in chunks] == ["plan", "", "", ""]
    assert "".join(chunk.tool_id for chunk in chunks) == "call_1"
    assert "".join(chunk.tool_name for chunk in chunks) == "echo"
    assert "".join(chunk.tool_args for chunk in chunks) == '{"text":"hi"}'
    assert chunks[-1].finish_reason == "tool_calls"
    assert chunks[-1].usage == {"total_tokens": 5}


class _CaptureOpenAIClient:
    def __init__(self):
        self.calls = []
        self.chat = _CaptureChat(self)


class _CaptureChat:
    def __init__(self, outer):
        self.completions = _CaptureCompletions(outer)


class _CaptureCompletions:
    def __init__(self, outer):
        self.outer = outer

    async def create(self, **kwargs):
        self.outer.calls.append(kwargs)
        return _FakeOpenAIResponse()


class _FakeOpenAIResponse:
    def model_dump(self):
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}}
