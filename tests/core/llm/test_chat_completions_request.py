from __future__ import annotations

import pytest

from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.chat_completions_compatible import (
    ChatCompletionsCompatibleLLM,
    build_chat_completion_kwargs,
)
from austere.core.llm.deepseek import DeepSeekLLM
from austere.core.llm.messages import (
    LLMToolSchema,
)
from austere.core.llm.openrouter import OpenRouterLLM
from tests.helpers.chat_completions_capture import _CaptureClient
from tests.helpers.llm_messages import llm_from_dict


def test_phase0_chat_completion_kwargs_preserve_openai_request_shape():
    messages = [
        {"role": "system", "content": "You are concise."},
        {"role": "user", "content": "hello"},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "echo",
                "description": "Echo text.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    kwargs = build_chat_completion_kwargs(
        model_name="model",
        default_kwargs={"temperature": 0.3, "max_tokens": 64},
        messages=messages,
        tools=tools,
        call_kwargs={"temperature": 0.1, "response_format": {"type": "json_object"}},
    )

    assert kwargs == {
        "model": "model",
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": 64,
        "response_format": {"type": "json_object"},
        "tools": tools,
    }


def test_phase0_chat_completion_stream_kwargs_add_only_current_stream_options():
    messages = [{"role": "user", "content": "hello"}]

    kwargs = build_chat_completion_kwargs(
        model_name="model",
        default_kwargs={"temperature": 0.3},
        messages=messages,
        stream=True,
    )

    assert kwargs == {
        "model": "model",
        "messages": messages,
        "temperature": 0.3,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    assert "tools" not in kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("llm", "expected_model"),
    [
        (DeepSeekLLM(model_name="deepseek-test", api_key="not-needed"), "deepseek-test"),
        (OpenRouterLLM(model_name="openrouter-test", api_key="not-needed"), "openrouter-test"),
        (
            ChatCompletionsCompatibleLLM(
                model_name="local-test", api_key="not-needed", base_url="http://127.0.0.1/v1"
            ),
            "local-test",
        ),
    ],
)
async def test_phase0_current_providers_send_chat_completion_wire_shape(llm, expected_model):
    capture = _CaptureClient(
        stream_chunks=[
            {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"total_tokens": 1}},
        ],
        response={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}},
    )
    llm.client = capture
    messages = [llm_from_dict({"role": "user", "content": "hello"})]
    expected_messages = [{"role": "user", "content": "hello"}]
    tools = [LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object", "properties": {}})]
    expected_tools = [
        {
            "type": "function",
            "function": {
                "name": "echo",
                "description": "Echo text.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    await llm.generate(messages, tools=tools, response_format={"type": "json_object"})
    [_ async for _ in llm.generate_stream(messages, tools=tools)]

    assert capture.calls[0] == {
        "model": expected_model,
        "messages": expected_messages,
        "response_format": {"type": "json_object"},
        "tools": expected_tools,
    }
    assert capture.calls[1] == {
        "model": expected_model,
        "messages": expected_messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "tools": expected_tools,
    }


def test_phase4_chat_completions_adapter_has_compatibility_module_name():
    llm = ChatCompletionsCompatibleLLM(model_name="test", api_key="not-needed", base_url="http://127.0.0.1/v1")

    assert llm.capabilities.tool_calling is True
    assert llm.capabilities.json_mode is True


def test_phase4_chat_completions_options_respect_capabilities():
    kwargs = build_chat_completion_kwargs(
        model_name="chat-test",
        default_kwargs={
            "reasoning_effort": "high",
            "extra_body": {"reasoning": {"effort": "medium"}, "foo": 1},
            "parallel_tool_calls": True,
            "max_tokens": 4096,
        },
        messages=[{"role": "user", "content": "hello"}],
        capabilities=ModelCapabilities(reasoning=False, parallel_tool_calls=False, max_output_tokens=1024),
    )

    assert "reasoning_effort" not in kwargs
    assert kwargs["extra_body"] == {"foo": 1}
    assert "parallel_tool_calls" not in kwargs
    assert kwargs["max_tokens"] == 1024


def test_phase4_chat_completions_drops_empty_extra_body_when_reasoning_is_disabled():
    kwargs = build_chat_completion_kwargs(
        model_name="chat-test",
        default_kwargs={"extra_body": {"reasoning": {"effort": "medium"}, "thinking": {"type": "enabled"}}},
        messages=[{"role": "user", "content": "hello"}],
        capabilities=ModelCapabilities(reasoning=False),
    )

    assert "extra_body" not in kwargs
