from __future__ import annotations

import json
import os

import pytest

from austere.app.config import resolve_config, resolve_model_name, resolve_token_budget
from austere.app.settings_file import load_settings
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.anthropic_messages import build_anthropic_messages_request, serialize_llm_messages_to_anthropic
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import require_vision_capability
from austere.core.llm.chat_completions_compatible import (
    ChatCompletionsCompatibleLLM,
    _openai_messages,
    build_chat_completion_kwargs,
)
from austere.core.llm.errors import LLMCapabilityError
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
    OpenAIResponsesLLM,
    OpenAIResponsesStreamError,
    OpenAIResponsesStreamParseState,
    build_openai_responses_request,
    finish_openai_responses_stream,
    parse_openai_responses_response,
    parse_openai_responses_stream_event,
    serialize_llm_messages_to_openai_responses,
    serialize_tool_schema_to_openai_responses,
)
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.core.tools.implementations.filesystem.provider import build_filesystem_provider
from austere.core.tools.implementations.shell.provider import build_execution_provider


def test_phase4_chat_completions_adapter_has_compatibility_module_name():
    llm = ChatCompletionsCompatibleLLM(model_name="test", api_key="not-needed", base_url="http://127.0.0.1/v1")

    assert llm.capabilities.tool_calling is True
    assert llm.capabilities.json_mode is True


def test_phase4_openai_responses_config_alias_is_registered(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    path = tmp_path / "setting.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "openai-main": {
                        "type": "openai_responses",
                        "api_key_env": "OPENAI_API_KEY",
                        "models": {"mini": {"model_name": "gpt-5.4-mini"}},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(path)

    config = resolve_config("openai-main", "mini", settings=settings)

    assert resolve_model_name("openai-main", "mini", settings=settings) == "gpt-5.4-mini"
    assert resolve_token_budget("openai-main", None, settings, "mini") == 200_000
    assert config["provider"] == "openai_responses"
    assert config["api_key"] == "test-key"
    assert config["base_url"] == "https://api.openai.com/v1"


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


def test_phase4_openai_responses_auto_prompt_cache_key_is_stable_for_run_model_tools_and_instructions():
    tool = LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})
    messages = [
        LLMMessage(role="system", content=[TextBlock("System.")]),
        LLMMessage(role="user", content=[TextBlock("hello")]),
    ]

    first = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-1",
    )
    second = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-1",
    )
    different_run = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-2",
    )
    different_tools = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[LLMToolSchema(name="other", description="Other.", input_schema={"type": "object"})],
        prompt_cache_run_id="run-1",
    )
    different_model = build_openai_responses_request(
        model_name="gpt-other",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-1",
    )
    different_instructions = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=[
            LLMMessage(role="system", content=[TextBlock("Different system.")]),
            LLMMessage(role="user", content=[TextBlock("hello")]),
        ],
        tools=[tool],
        prompt_cache_run_id="run-1",
    )

    assert first.payload["prompt_cache_key"].startswith("ar-v1-")
    assert len(first.payload["prompt_cache_key"]) <= 64
    assert first.payload["prompt_cache_key"] == second.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_run.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_tools.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_model.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_instructions.payload["prompt_cache_key"]


def test_phase4_openai_responses_auto_prompt_cache_key_respects_explicit_value():
    request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={"prompt_cache_key": "manual-key"},
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        prompt_cache_run_id="run-1",
    )

    assert request.payload["prompt_cache_key"] == "manual-key"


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


def test_phase4_openai_responses_tool_schema_defaults_to_non_strict_for_existing_tools():
    tool = LLMToolSchema(
        name="echo",
        description="Echo text.",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
    )
    strict_tool = LLMToolSchema(
        name="strict_echo",
        description="Echo text.",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        raw={"strict": True},
    )

    assert serialize_tool_schema_to_openai_responses(tool)["strict"] is False
    assert serialize_tool_schema_to_openai_responses(strict_tool)["strict"] is True


def test_phase4_openai_responses_first_party_tool_schemas_are_not_strict_by_default(tmp_path):
    filesystem = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    execution = build_execution_provider(
        mode="host",
        workspace=[str(tmp_path)],
        minimal_env=False,
        env_allow=[],
        trust=False,
    )
    tools = [
        LLMToolSchema(
            name=definition.name,
            description=definition.description,
            input_schema=definition.schema,
        )
        for definition in filesystem.list() + execution.list()
    ]
    exec_tool = "shell" if os.name == "nt" else "bash"
    response_tools = [
        serialize_tool_schema_to_openai_responses(tool) for tool in tools if tool.name in {"read_file", exec_tool}
    ]

    assert {tool["name"] for tool in response_tools} == {"read_file", exec_tool}
    assert all(tool["strict"] is False for tool in response_tools)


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


def test_phase4_chat_completions_strips_neutral_history_reasoning_when_capability_is_disabled():
    messages = _openai_messages(
        [
            LLMMessage(
                role="assistant",
                content=[TextBlock("answer")],
                reasoning=ReasoningContent(
                    text="hidden",
                    details=[{"type": "summary", "text": "hidden details"}],
                    metadata={
                        "wire_format": "chat_completions",
                        "wire_reasoning_field": "reasoning_content",
                    },
                ),
            )
        ],
        include_reasoning=False,
    )

    assert messages == [{"role": "assistant", "content": "answer"}]


def test_phase4_chat_completions_strips_history_reasoning_when_capability_is_disabled():
    message = LLMMessage(
        role="assistant",
        content=[TextBlock("answer")],
        reasoning=ReasoningContent(
            text="hidden openai",
            details=[{"type": "summary", "text": "hidden details"}],
            metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning",
            },
        ),
    )

    messages = _openai_messages([message], include_reasoning=False)

    assert messages == [{"role": "assistant", "content": "answer"}]


def test_phase4_chat_completions_does_not_serialize_cross_provider_reasoning_details():
    messages = _openai_messages(
        [
            LLMMessage(
                role="assistant",
                content=[TextBlock("anthropic answer")],
                reasoning=ReasoningContent(
                    text="anthropic thinking",
                    details=[{"type": "thinking", "thinking": "plan", "signature": "sig_1"}],
                    metadata={"wire_format": "anthropic_messages"},
                ),
            ),
            LLMMessage(
                role="assistant",
                content=[TextBlock("responses answer")],
                reasoning=ReasoningContent(
                    details=[
                        {
                            "type": "reasoning",
                            "id": "rs_1",
                            "summary": [{"type": "summary_text", "text": "plan"}],
                        }
                    ],
                    metadata={"wire_format": "openai_responses"},
                ),
            ),
            LLMMessage(
                role="assistant",
                content=[TextBlock("chat answer")],
                reasoning=ReasoningContent(
                    text="chat hidden",
                    details=[{"type": "summary", "text": "chat detail"}],
                    metadata={
                        "wire_format": "chat_completions",
                        "wire_reasoning_field": "reasoning_content",
                    },
                ),
            ),
        ]
    )

    assert messages == [
        {"role": "assistant", "content": "anthropic answer"},
        {"role": "assistant", "content": "responses answer"},
        {
            "role": "assistant",
            "content": "chat answer",
            "reasoning_content": "chat hidden",
            "reasoning_details": [{"type": "summary", "text": "chat detail"}],
        },
    ]


def test_phase4_chat_completions_serializes_signed_reasoning_details_without_plain_reasoning():
    messages = _openai_messages(
        [
            LLMMessage(
                role="assistant",
                content=[],
                reasoning=ReasoningContent(
                    text="I'm checking the repository.",
                    details=[
                        {
                            "type": "reasoning.text",
                            "format": "anthropic-claude-v1",
                            "index": 0,
                            "text": "I",
                        },
                        {
                            "type": "reasoning.text",
                            "format": "anthropic-claude-v1",
                            "index": 0,
                            "text": "'m checking the repository.",
                        },
                        {
                            "type": "reasoning.text",
                            "format": "anthropic-claude-v1",
                            "index": 0,
                            "signature": "sig_1",
                        },
                    ],
                    metadata={
                        "wire_format": "chat_completions",
                        "wire_reasoning_field": "reasoning",
                    },
                ),
                tool_calls=[
                    LLMToolCall(
                        id="call_1",
                        name="git_status",
                        arguments={},
                        raw={
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "git_status", "arguments": "{}"},
                        },
                    )
                ],
            )
        ]
    )

    assert messages == [
        {
            "role": "assistant",
            "content": None,
            "reasoning_details": [
                {
                    "type": "reasoning.text",
                    "format": "anthropic-claude-v1",
                    "index": 0,
                    "text": "I'm checking the repository.",
                    "signature": "sig_1",
                }
            ],
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "git_status", "arguments": "{}"},
                }
            ],
        }
    ]


def test_phase4_chat_completions_drops_empty_extra_body_when_reasoning_is_disabled():
    kwargs = build_chat_completion_kwargs(
        model_name="chat-test",
        default_kwargs={"extra_body": {"reasoning": {"effort": "medium"}, "thinking": {"type": "enabled"}}},
        messages=[{"role": "user", "content": "hello"}],
        capabilities=ModelCapabilities(reasoning=False),
    )

    assert "extra_body" not in kwargs


def test_phase4_anthropic_request_respects_reasoning_and_max_output_capabilities():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={
            "thinking": {"type": "enabled", "budget_tokens": 2048},
            "temperature": 0.3,
            "max_tokens": 8192,
            "parallel_tool_calls": True,
        },
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        capabilities=ModelCapabilities(reasoning=False, max_output_tokens=1024, parallel_tool_calls=False),
    )

    assert "thinking" not in request.payload
    assert request.payload["temperature"] == 0.3
    assert request.payload["max_tokens"] == 1024
    assert "parallel_tool_calls" not in request.payload
    assert request.ignored_kwargs == {
        "thinking": {"type": "enabled", "budget_tokens": 2048},
        "parallel_tool_calls": True,
    }


def test_phase4_anthropic_default_max_tokens_respects_max_output_capability():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        capabilities=ModelCapabilities(max_output_tokens=1024),
    )

    assert request.payload["max_tokens"] == 1024


def test_phase4_anthropic_request_adds_prompt_cache_breakpoints_by_default():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[
            LLMMessage(role="system", content=[TextBlock("You are helpful.")]),
            LLMMessage(role="user", content=[TextBlock("first")]),
            LLMMessage(role="assistant", content=[TextBlock("reply")]),
            LLMMessage(role="user", content=[TextBlock("second")]),
        ],
    )

    # system 断点缓存 tools+system;消息尾断点让多轮增量命中。
    assert request.payload["system"] == [
        {"type": "text", "text": "You are helpful.", "cache_control": {"type": "ephemeral"}}
    ]
    messages = request.payload["messages"]
    assert messages[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    # 只有消息尾一个断点,历史消息不打标记。
    assert all(
        "cache_control" not in block
        for message in messages[:-1]
        for block in message["content"]
    )
    assert "cache_control" not in request.payload
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_request_cache_control_false_disables_breakpoints():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"cache_control": False},
        messages=[
            LLMMessage(role="system", content=[TextBlock("You are helpful.")]),
            LLMMessage(role="user", content=[TextBlock("hello")]),
        ],
    )

    assert request.payload["system"] == "You are helpful."
    assert request.payload["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "hello"}]}
    ]
    assert "cache_control" not in request.payload
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_request_cache_control_dict_overrides_ttl():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"cache_control": {"type": "ephemeral", "ttl": "1h"}},
        messages=[
            LLMMessage(role="system", content=[TextBlock("You are helpful.")]),
            LLMMessage(role="user", content=[TextBlock("hello")]),
        ],
    )

    expected = {"type": "ephemeral", "ttl": "1h"}
    assert request.payload["system"] == [
        {"type": "text", "text": "You are helpful.", "cache_control": expected}
    ]
    assert request.payload["messages"][-1]["content"][-1]["cache_control"] == expected


def test_phase4_anthropic_prompt_cache_breakpoint_skips_thinking_blocks():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[
            LLMMessage(role="user", content=[TextBlock("hello")]),
            LLMMessage(
                role="assistant",
                reasoning=ReasoningContent(
                    details=[{"type": "thinking", "thinking": "plan", "signature": "sig_1"}],
                    metadata={"wire_format": "anthropic_messages"},
                ),
            ),
        ],
    )

    messages = request.payload["messages"]
    # 尾消息只有 thinking block(不接受断点),断点回退到上一条消息的 text block。
    assert messages[-1]["content"] == [{"type": "thinking", "thinking": "plan", "signature": "sig_1"}]
    assert messages[0]["content"][-1] == {
        "type": "text",
        "text": "hello",
        "cache_control": {"type": "ephemeral"},
    }


def test_phase4_openai_responses_request_respects_reasoning_parallel_and_max_output_capabilities():
    request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={
            "reasoning_effort": "high",
            "reasoning": {"effort": "medium"},
            "parallel_tool_calls": True,
            "max_output_tokens": 8192,
        },
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        capabilities=ModelCapabilities(reasoning=False, parallel_tool_calls=False, max_output_tokens=1024),
    )

    assert "reasoning" not in request.payload
    assert "parallel_tool_calls" not in request.payload
    assert request.payload["max_output_tokens"] == 1024
    assert request.ignored_kwargs == {
        "reasoning_effort": "high",
        "reasoning": {"effort": "medium"},
        "parallel_tool_calls": True,
    }


def test_phase4_provider_adapters_reject_tools_when_capability_is_disabled():
    tool = LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})

    for builder in (
        build_anthropic_messages_request,
        build_openai_responses_request,
    ):
        try:
            builder(
                model_name="model-test",
                default_kwargs={},
                messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                tools=[tool],
                capabilities=ModelCapabilities(tool_calling=False),
            )
        except LLMCapabilityError as exc:
            assert "tool calling" in str(exc)
        else:
            raise AssertionError("expected LLMCapabilityError")


def test_phase4_provider_adapters_reject_historical_tool_loop_when_capability_is_disabled():
    tool_call_message = LLMMessage(
        role="assistant",
        tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={"text": "hi"})],
    )
    tool_result_message = LLMMessage(
        role="tool",
        content=[TextBlock("hi")],
        tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
    )

    for messages in ([tool_call_message], [tool_result_message]):
        for builder in (
            build_anthropic_messages_request,
            build_openai_responses_request,
        ):
            try:
                builder(
                    model_name="model-test",
                    default_kwargs={},
                    messages=messages,
                    tools=None,
                    capabilities=ModelCapabilities(tool_calling=False),
                )
            except LLMCapabilityError as exc:
                assert "tool calling" in str(exc)
            else:
                raise AssertionError("expected LLMCapabilityError")


def test_phase4_provider_adapters_strip_historical_reasoning_when_capability_is_disabled():
    anthropic_request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[
            LLMMessage(
                role="assistant",
                reasoning=ReasoningContent(
                    details=[{"type": "thinking", "thinking": "plan", "signature": "sig_1"}],
                    metadata={"wire_format": "anthropic_messages"},
                ),
                content=[TextBlock("answer")],
            )
        ],
        capabilities=ModelCapabilities(reasoning=False),
    )
    responses_request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=[
            LLMMessage(
                role="assistant",
                reasoning=ReasoningContent(
                    details=[
                        {
                            "type": "reasoning",
                            "id": "rs_1",
                            "summary": [{"type": "summary_text", "text": "plan"}],
                        }
                    ],
                    metadata={"wire_format": "openai_responses"},
                ),
                content=[TextBlock("answer")],
            )
        ],
        capabilities=ModelCapabilities(reasoning=False),
    )

    assert anthropic_request.payload["messages"] == [
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "answer", "cache_control": {"type": "ephemeral"}}],
        }
    ]
    assert responses_request.payload["input"] == [
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "answer"}]}
    ]


def test_phase4_provider_adapters_reject_images_when_vision_capability_is_disabled():
    messages = [LLMMessage(role="user", content=[ImageBlock(source="url", uri="https://example.test/image.png")])]

    for builder in (
        build_anthropic_messages_request,
        build_openai_responses_request,
    ):
        try:
            builder(
                model_name="model-test",
                default_kwargs={},
                messages=messages,
                capabilities=ModelCapabilities(vision=False),
            )
        except LLMCapabilityError as exc:
            assert "image input" in str(exc)
        else:
            raise AssertionError("expected LLMCapabilityError")


def test_phase4_vision_capability_rejects_structured_image_messages():
    messages = [
        LLMMessage(
            role="user",
            content=[
                TextBlock("describe"),
                ImageBlock(source="url", uri="https://example.test/image.png"),
            ],
        )
    ]

    try:
        require_vision_capability(messages, ModelCapabilities(vision=False))
    except LLMCapabilityError as exc:
        assert "image input" in str(exc)
    else:
        raise AssertionError("expected LLMCapabilityError")

    require_vision_capability([LLMMessage(role="user", content=[TextBlock("hello")])], ModelCapabilities(vision=False))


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


def test_phase4_openai_responses_stream_parser_maps_events_to_stream_chunks():
    state = OpenAIResponsesStreamParseState()
    chunks = []
    raw_events = [
        {"type": "response.output_text.delta", "delta": "answer"},
        {
            "type": "response.output_item.added",
            "output_index": 1,
            "item": {"type": "function_call", "call_id": "call_1", "name": "echo"},
        },
        {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": '{"text"'},
        {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": ':"hi"}'},
        {"type": "response.reasoning_text.delta", "delta": "plan"},
        {"type": "response.reasoning_text.done", "text": "plan"},
        {
            "type": "response.completed",
            "response": {"status": "completed", "usage": {"input_tokens": 5, "output_tokens": 7}},
        },
    ]
    for raw in raw_events:
        chunks.extend(parse_openai_responses_stream_event(raw, state))
    chunks.append(finish_openai_responses_stream(state))

    assert [chunk.delta_type for chunk in chunks] == [
        "text",
        "tool_call",
        "tool_call",
        "tool_call",
        "reasoning",
        "done",
    ]
    assert chunks[0].text == "answer"
    assert chunks[1].tool_id == "call_1"
    assert chunks[1].tool_name == "echo"
    assert chunks[2].tool_args == '{"text"'
    assert chunks[3].tool_args == ':"hi"}'
    assert chunks[4].text == "plan"
    assert chunks[-1].usage == {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
    assert chunks[-1].finish_reason == "completed"
    assert chunks[-1].reasoning_details == [{"type": "reasoning_text.done", "text": "plan"}]
    assert chunks[-1].reasoning_metadata == {"wire_format": "openai_responses"}


def test_phase4_openai_responses_stream_done_message_replays_output_items():
    state = OpenAIResponsesStreamParseState()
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
    chunks = []
    raw_events = [
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "msg_1", "role": "assistant", "content": []},
        },
        {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": "I will call "},
        {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": "echo."},
        {"type": "response.output_item.done", "output_index": 0, "item": message_item},
        {
            "type": "response.output_item.added",
            "output_index": 1,
            "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "echo"},
        },
        {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": '{"text"'},
        {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": ':"hi"}'},
        {"type": "response.function_call_arguments.done", "output_index": 1, "arguments": '{"text":"hi"}'},
        {"type": "response.output_item.done", "output_index": 1, "item": function_call_item},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]

    for raw in raw_events:
        chunks.extend(parse_openai_responses_stream_event(raw, state))
    chunks.append(finish_openai_responses_stream(state))

    done = chunks[-1]
    assert done.delta_type == "done"
    assert done.message is not None
    assert done.message.content == [TextBlock("I will call echo.")]
    assert done.message.tool_calls == [
        LLMToolCall(
            id="call_1",
            name="echo",
            arguments={"text": "hi"},
            wire_arguments='{"text":"hi"}',
            raw=function_call_item,
        )
    ]
    assert done.message.metadata["responses_output_items"] == [message_item, function_call_item]


def test_phase4_openai_responses_stream_done_message_captures_function_call_arguments_from_done_item():
    state = OpenAIResponsesStreamParseState()
    function_call_item = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "echo",
        "arguments": '{"text":"hi"}',
        "status": "completed",
    }
    chunks = []
    raw_events = [
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "echo"},
        },
        {"type": "response.output_item.done", "output_index": 0, "item": function_call_item},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]

    for raw in raw_events:
        chunks.extend(parse_openai_responses_stream_event(raw, state))
    chunks.append(finish_openai_responses_stream(state))

    assert [(chunk.delta_type, chunk.tool_id, chunk.tool_name, chunk.tool_args) for chunk in chunks[:-1]] == [
        ("tool_call", "call_1", "echo", "")
    ]
    done = chunks[-1]
    assert done.message is not None
    assert done.message.tool_calls == [
        LLMToolCall(
            id="call_1",
            name="echo",
            arguments={"text": "hi"},
            wire_arguments='{"text":"hi"}',
            raw=function_call_item,
        )
    ]
    assert done.message.metadata["responses_output_items"] == [function_call_item]


def test_phase4_openai_responses_stream_done_message_preserves_refusal_item():
    state = OpenAIResponsesStreamParseState()
    refusal_item = {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "refusal", "refusal": "I can't help with that."}],
    }
    chunks = []
    raw_events = [
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "role": "assistant", "content": []},
        },
        {"type": "response.refusal.delta", "output_index": 0, "content_index": 0, "delta": "I can't help with that."},
        {"type": "response.output_item.done", "output_index": 0, "item": refusal_item},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]

    for raw in raw_events:
        chunks.extend(parse_openai_responses_stream_event(raw, state))
    chunks.append(finish_openai_responses_stream(state))

    done = chunks[-1]
    assert done.message is not None
    assert done.message.content == [TextBlock("I can't help with that.")]
    _instructions, input_items = serialize_llm_messages_to_openai_responses([done.message])
    assert input_items == [refusal_item]


def test_phase4_openai_responses_stream_done_message_filters_reasoning_on_replay_when_disabled():
    state = OpenAIResponsesStreamParseState()
    reasoning_item = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [{"type": "summary_text", "text": "Need a tool."}],
        "encrypted_content": "encrypted_reasoning",
        "status": "completed",
    }
    function_call_item = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "echo",
        "arguments": '{"text":"hi"}',
    }
    raw_events = [
        {"type": "response.output_item.added", "output_index": 0, "item": {"type": "reasoning", "id": "rs_1"}},
        {"type": "response.output_item.done", "output_index": 0, "item": reasoning_item},
        {"type": "response.output_item.added", "output_index": 1, "item": function_call_item},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]

    for raw in raw_events:
        parse_openai_responses_stream_event(raw, state)
    done = finish_openai_responses_stream(state)
    assert done.message is not None

    _instructions, input_items = serialize_llm_messages_to_openai_responses(
        [done.message],
        include_reasoning=False,
    )

    assert input_items == [
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "echo",
            "arguments": '{"text":"hi"}',
        }
    ]


@pytest.mark.asyncio
async def test_phase4_llm_node_prefers_stream_done_message_for_history_and_pending_tool_calls():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(id="call_1", name="echo", arguments={"text": "final"}, wire_arguments='{"text":"final"}')
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final"}],
                },
                {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"final"}'},
            ]
        },
    )
    node = LLMNode("llm", SingleModelRouter(_DoneMessageLLM(done_message)))
    run = Run(id="run-done-message", history=HistoryStore())
    events = []

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda kind, payload: events.append((kind, payload)),
        )
    )

    assert result.output_text == "adapter final"
    assert result.llm_messages == [done_message]
    assert (EventKind.CONTENT, {"text": "adapter final"}) not in events
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", '{"text":"final"}')
    ]


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_for_final_content_and_outcome():
    done_message = LLMMessage(role="assistant", content=[TextBlock("adapter final")])
    node = LLMNode(
        "llm",
        SingleModelRouter(_DoneMessageLLM(done_message, emit_tool_delta=False)),
        outcome_extractor=lambda text: "final" if text == "adapter final" else "delta",
    )
    run = Run(id="run-done-message", history=HistoryStore())
    events = []

    result = await node.run(
        NodeContext(
            window=ContextWindow(llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])]),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda kind, payload: events.append((kind, payload)),
        )
    )

    assert result.output_text == "adapter final"
    assert result.outcome == "final"
    assert result.llm_messages == [done_message]
    assert (EventKind.CONTENT, {"text": "adapter final"}) in events


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_tool_calls_without_stream_delta():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="echo",
                arguments={"text": "hi"},
                wire_arguments='{"text":"hi"}',
                raw={"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'},
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final"}],
                },
                {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'},
            ]
        },
    )
    node = LLMNode("llm", SingleModelRouter(_DoneMessageLLM(done_message, emit_tool_delta=False)))
    run = Run(id="run-done-message", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", '{"text":"hi"}')
    ]


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_arguments_over_empty_stream_delta():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="echo",
                arguments={"text": "hi"},
                wire_arguments='{"text":"hi"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final"}],
                },
                {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'},
            ]
        },
    )
    node = LLMNode("llm", SingleModelRouter(_DoneMessageLLM(done_message, emit_tool_args=False)))
    run = Run(id="run-done-message", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", '{"text":"hi"}')
    ]


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_wire_arguments_for_invalid_json():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="echo",
                arguments={"_raw": "{bad json"},
                wire_arguments="{bad json",
            )
        ],
    )
    node = LLMNode(
        "llm",
        SingleModelRouter(
            _DoneMessageLLM(
                done_message,
                tool_args_delta="{bad json",
            )
        ),
    )
    run = Run(id="run-done-message", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", "{bad json")
    ]


def test_phase4_openai_responses_stream_parser_captures_reasoning_output_item():
    state = OpenAIResponsesStreamParseState()
    reasoning_item = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [{"type": "summary_text", "text": "Need a tool."}],
        "encrypted_content": "encrypted_reasoning",
        "status": "completed",
    }
    chunks = []
    raw_events = [
        {"type": "response.output_item.added", "output_index": 0, "item": {"type": "reasoning", "id": "rs_1"}},
        {"type": "response.output_item.done", "output_index": 0, "item": reasoning_item},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]

    for raw in raw_events:
        chunks.extend(parse_openai_responses_stream_event(raw, state))
    chunks.append(finish_openai_responses_stream(state))

    assert [chunk.delta_type for chunk in chunks] == ["done"]
    assert chunks[-1].reasoning_details == [reasoning_item]
    assert chunks[-1].reasoning_metadata == {"wire_format": "openai_responses"}


def test_phase4_openai_responses_stream_parser_maps_refusal_delta_to_text_chunk():
    state = OpenAIResponsesStreamParseState()
    chunks = []
    raw_events = [
        {"type": "response.refusal.delta", "delta": "I can't help with that."},
        {"type": "response.refusal.done", "refusal": "I can't help with that."},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]

    for raw in raw_events:
        chunks.extend(parse_openai_responses_stream_event(raw, state))
    chunks.append(finish_openai_responses_stream(state))

    assert [chunk.delta_type for chunk in chunks] == ["text", "done"]
    assert chunks[0].text == "I can't help with that."
    assert chunks[-1].finish_reason == "completed"


def test_phase4_openai_responses_stream_parser_raises_on_error_event():
    state = OpenAIResponsesStreamParseState()

    try:
        parse_openai_responses_stream_event(
            {"type": "response.failed", "response": {"error": {"message": "failed"}}},
            state,
        )
    except OpenAIResponsesStreamError as exc:
        assert str(exc) == "failed"
    else:
        raise AssertionError("expected OpenAIResponsesStreamError")


def test_phase4_openai_responses_stream_parser_reads_top_level_error_event_message():
    state = OpenAIResponsesStreamParseState()

    try:
        parse_openai_responses_stream_event(
            {"type": "error", "message": "rate limited", "code": "rate_limit_exceeded"},
            state,
        )
    except OpenAIResponsesStreamError as exc:
        assert str(exc) == "rate limited"
    else:
        raise AssertionError("expected OpenAIResponsesStreamError")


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


def test_phase4_anthropic_adapter_keeps_response_format_as_ignored_degradation():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"response_format": {"type": "json_object"}},
        messages=[LLMMessage(role="user", content=[TextBlock("Return JSON.")])],
    )

    assert "response_format" not in request.payload
    assert request.ignored_kwargs == {"response_format": {"type": "json_object"}}


def test_phase4_anthropic_adapter_passes_output_config_effort():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"output_config": {"effort": "medium"}},
        messages=[LLMMessage(role="user", content=[TextBlock("Think efficiently.")])],
    )

    assert request.payload["output_config"] == {"effort": "medium"}
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_adapter_passes_temperature_without_thinking():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"temperature": 0.3},
        call_kwargs={"temperature": 0.2},
        messages=[LLMMessage(role="user", content=[TextBlock("Hello.")])],
    )

    assert request.payload["temperature"] == 0.2
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_adapter_drops_temperature_one_with_thinking():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"temperature": 1, "thinking": {"type": "enabled", "budget_tokens": 2048}},
        messages=[LLMMessage(role="user", content=[TextBlock("Think carefully.")])],
    )

    assert "temperature" not in request.payload
    assert request.payload["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert request.ignored_kwargs == {"temperature": 1}


def test_phase4_anthropic_adapter_drops_temperature_with_adaptive_thinking():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"temperature": 0.3, "thinking": {"type": "adaptive"}},
        call_kwargs={"temperature": 0.2},
        messages=[LLMMessage(role="user", content=[TextBlock("Think carefully.")])],
    )

    assert "temperature" not in request.payload
    assert request.payload["thinking"] == {"type": "adaptive"}
    assert request.ignored_kwargs == {"temperature": 0.2}


def test_phase4_openai_responses_default_capabilities():
    llm = OpenAIResponsesLLM(model_name="gpt-test", api_key="not-needed")

    assert llm.capabilities == ModelCapabilities(
        tool_calling=True,
        json_mode=True,
        structured_output=True,
        reasoning=True,
        vision=True,
        stream_usage=True,
        parallel_tool_calls=True,
        context_window=200_000,
    )


class _DoneMessageLLM:
    def __init__(
        self,
        message: LLMMessage,
        *,
        emit_tool_delta: bool = True,
        emit_tool_args: bool = True,
        tool_args_delta: str = '{"text":"hi"}',
    ):
        self.message = message
        self.emit_tool_delta = emit_tool_delta
        self.emit_tool_args = emit_tool_args
        self.tool_args_delta = tool_args_delta

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="delta text")
        if self.emit_tool_delta:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
            if self.emit_tool_args:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=self.tool_args_delta)
        yield StreamChunk(
            delta_type="done",
            usage={"total_tokens": 5},
            message=self.message,
        )
