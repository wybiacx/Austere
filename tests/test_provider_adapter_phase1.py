from __future__ import annotations

import json

import anthropic
import httpx
import pytest

from austere.app.config import resolve_config, resolve_model_name, resolve_token_budget
from austere.app.runtime import AgentRuntimeV2
from austere.app.settings_file import load_settings
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.anthropic_messages import (
    AnthropicMessagesLLM,
    AnthropicStreamError,
    AnthropicStreamParseState,
    build_anthropic_messages_request,
    finish_anthropic_stream,
    parse_anthropic_message_response,
    parse_anthropic_stream_event,
    serialize_llm_messages_to_anthropic,
)
from austere.core.llm.errors import LLMStreamInterrupted
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    TextBlock,
    normalize_tools,
    serialize_llm_messages_to_openai_chat,
)
from austere.core.llm.recording import LLMRecordingConfig
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.runtime.run import Run
from tests.llm_helpers import llm_from_dict, llm_messages_from_dicts, llm_text


def test_phase1_llm_message_invariants():
    with pytest.raises(ValueError, match="requires tool_result"):
        LLMMessage(role="tool")

    with pytest.raises(ValueError, match="only valid for assistant"):
        LLMMessage(role="user", tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={})])

    with pytest.raises(ValueError, match="only valid for role"):
        LLMMessage(
            role="assistant",
            tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("ok")]),
        )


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
                "content": [
                    {"type": "text", "text": "thanks", "cache_control": {"type": "ephemeral"}}
                ],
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


def test_phase1_anthropic_request_supports_thinking_kwarg():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"thinking": {"type": "enabled", "budget_tokens": 1024}},
        messages=llm_messages_from_dicts([{"role": "user", "content": "hello"}]),
    )

    assert request.payload["thinking"] == {"type": "enabled", "budget_tokens": 1024}
    assert request.ignored_kwargs == {}


def test_phase1_anthropic_stream_parser_maps_events_to_stream_chunks():
    state = AnthropicStreamParseState()
    chunks = []
    raw_events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        },
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "plan"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig_1"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "answer"}},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "tool_use", "id": "toolu_1", "name": "echo", "input": {}},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '{"text":"hi"}'},
        },
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 7}},
    ]
    for raw in raw_events:
        chunks.extend(parse_anthropic_stream_event(raw, state))
    chunks.append(finish_anthropic_stream(state))

    assert [chunk.delta_type for chunk in chunks] == ["reasoning", "text", "tool_call", "tool_call", "done"]
    assert chunks[0].text == "plan"
    assert chunks[0].reasoning_metadata == {"wire_format": "anthropic_messages"}
    assert chunks[1].text == "answer"
    assert chunks[2].tool_id == "toolu_1"
    assert chunks[2].tool_name == "echo"
    assert chunks[3].tool_args == '{"text":"hi"}'
    assert chunks[-1].finish_reason == "tool_use"
    assert chunks[-1].usage == {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
    assert chunks[-1].reasoning_details == [{"type": "thinking", "thinking": "plan", "signature": "sig_1"}]
    assert chunks[-1].reasoning_metadata == {"wire_format": "anthropic_messages"}


def test_phase1_anthropic_stream_parser_raises_on_error_event():
    state = AnthropicStreamParseState()

    with pytest.raises(AnthropicStreamError, match="overloaded_error: Overloaded"):
        parse_anthropic_stream_event(
            {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
            state,
        )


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


@pytest.mark.asyncio
async def test_phase1_anthropic_generate_uses_sdk_messages_create_to_dict():
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    fake_client = _FakeAnthropicClient(
        raw_response={
            "content": [{"type": "text", "text": "hello"}],
            "usage": {"input_tokens": 3, "output_tokens": 4},
        }
    )
    llm.client = fake_client

    try:
        result = await llm.generate([llm_from_dict({"role": "user", "content": "hello"})], max_tokens=1)
    finally:
        await llm.close()

    assert result.usage == {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
    assert result.message_raw == {"role": "assistant", "content": "hello"}
    assert fake_client.messages.requests[0]["model"] == "claude-test"
    assert fake_client.messages.requests[0]["messages"] == [
        {
            "role": "user",
            "content": [{"type": "text", "text": "hello", "cache_control": {"type": "ephemeral"}}],
        }
    ]
    assert "stream" not in fake_client.messages.requests[0]
    assert fake_client.closed is True


def test_phase1_anthropic_config_alias_is_registered(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    path = tmp_path / "setting.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "anthropic-main": {
                        "type": "anthropic_messages",
                        "api_key_env": "ANTHROPIC_API_KEY",
                        "models": {"sonnet": {"model_name": "claude-sonnet-4-5", "params": {"max_tokens": 64_000}}},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(path)

    config = resolve_config("anthropic-main", "sonnet", settings=settings)

    assert resolve_model_name("anthropic-main", "sonnet", settings=settings) == "claude-sonnet-4-5"
    assert resolve_token_budget("anthropic-main", None, settings, "sonnet") == 1_000_000
    assert config["provider"] == "anthropic_messages"
    assert config["api_key"] == "test-key"
    assert config["base_url"] == "https://api.anthropic.com"
    assert config["max_tokens"] == 64_000


@pytest.mark.asyncio
async def test_phase1_anthropic_record_replay_is_explicitly_unsupported(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "anthropic_messages",
            "model_name": "claude-test",
            "api_key": "replay-not-needed",
            "base_url": "https://api.anthropic.com",
        },
        instructions=InstructionBundle(),
        llm_recording=LLMRecordingConfig(
            mode="replay",
            fixture_name="empty",
            fixture_dir=tmp_path,
            strict=False,
        ),
    )

    with pytest.raises(RuntimeError, match="not supported for anthropic_messages"):
        await runtime.start(approval_callback=None)


def test_phase1_anthropic_serializer_helper_direct_shape():
    system, messages = serialize_llm_messages_to_anthropic(
        [
            LLMMessage(role="system", content=[TextBlock("sys")]),
            LLMMessage(role="user", content=[TextBlock("hi")]),
        ]
    )

    assert system == "sys"
    assert messages == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]


@pytest.mark.asyncio
async def test_phase1_llm_node_preserves_anthropic_usage_and_reasoning_details():
    node = LLMNode("llm", SingleModelRouter(_AnthropicLikeLLM()))
    run = Run(id="run-phase1", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "hello"}]]
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.usage.prompt_tokens == 5
    assert result.usage.completion_tokens == 7
    assert result.usage.total_tokens == 12
    assert result.reasoning_details == [{"type": "signature", "signature": "sig_1"}]
    assert [message.role for message in result.llm_messages] == ["assistant"]
    assert [llm_text(message) for message in result.llm_messages] == ["answer"]
    assert result.llm_messages[0].reasoning is not None
    assert result.llm_messages[0].reasoning.details == [{"type": "signature", "signature": "sig_1"}]
    assert result.llm_messages[0].reasoning.metadata == {"wire_format": "anthropic_messages"}


class _AnthropicLikeLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="answer")
        yield StreamChunk(
            delta_type="done",
            usage={"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
            reasoning_metadata={"wire_format": "anthropic_messages"},
            reasoning_details=[{"type": "signature", "signature": "sig_1"}],
            finish_reason="stop",
        )


@pytest.mark.asyncio
async def test_phase1_anthropic_stream_error_before_delta_preserves_provider_error():
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    llm.client = _FakeAnthropicClient(
        [
            {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
        ]
    )

    try:
        with pytest.raises(AnthropicStreamError, match="overloaded_error: Overloaded"):
            [_ async for _ in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})])]
    finally:
        await llm.close()


@pytest.mark.asyncio
async def test_phase1_anthropic_stream_error_after_delta_is_interrupted():
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    llm.client = _FakeAnthropicClient(
        [
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "partial"}},
            {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
        ]
    )

    chunks = []
    try:
        with pytest.raises(LLMStreamInterrupted, match="overloaded_error: Overloaded"):
            async for chunk in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})]):
                chunks.append(chunk)
    finally:
        await llm.close()

    assert len(chunks) == 1
    assert chunks[0].delta_type == "text"
    assert chunks[0].text == "partial"


@pytest.mark.asyncio
async def test_phase1_anthropic_sdk_transport_error_after_delta_is_interrupted():
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    llm.client = _FakeAnthropicClient(
        [
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "partial"}},
            anthropic.APIConnectionError(
                message="peer closed connection",
                request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
            ),
        ]
    )

    chunks = []
    try:
        with pytest.raises(LLMStreamInterrupted, match="peer closed connection"):
            async for chunk in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})]):
                chunks.append(chunk)
    finally:
        await llm.close()

    assert len(chunks) == 1
    assert chunks[0].delta_type == "text"
    assert chunks[0].text == "partial"


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url", ["https://example.com", "https://example.com/v1", "https://example.com/v1/"])
async def test_phase1_anthropic_sdk_base_url_accepts_optional_v1_suffix(base_url):
    seen_urls = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "claude-test",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
            request=request,
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="test-key", base_url=base_url)
    llm.client = anthropic.AsyncAnthropic(
        api_key="test-key",
        base_url=llm.client.base_url,
        http_client=http_client,
    )

    try:
        result = await llm.generate([llm_from_dict({"role": "user", "content": "hello"})], max_tokens=1)
    finally:
        await llm.close()

    assert result.message_raw == {"role": "assistant", "content": "ok"}
    assert seen_urls == ["https://example.com/v1/messages"]


class _FakeAnthropicClient:
    def __init__(self, raw_events=None, raw_response=None):
        self.messages = _FakeAnthropicMessages(raw_events or [], raw_response)
        self.closed = False

    async def close(self):
        self.closed = True


class _FakeAnthropicMessages:
    def __init__(self, raw_events, raw_response):
        self.raw_events = raw_events
        self.raw_response = raw_response or {"content": [], "usage": {}}
        self.requests = []

    async def create(self, **payload):
        self.requests.append(payload)
        if payload.get("stream"):
            return _FakeAnthropicStream(self.raw_events)
        return _FakeAnthropicObject(self.raw_response)


class _FakeAnthropicStream:
    def __init__(self, raw_events):
        self.raw_events = raw_events

    async def __aiter__(self):
        for event in self.raw_events:
            if isinstance(event, Exception):
                raise event
            yield _FakeAnthropicObject(event)


class _FakeAnthropicObject:
    def __init__(self, raw):
        self.raw = raw

    def to_dict(self):
        return dict(self.raw)
