from __future__ import annotations

from typing import Any

import pytest

from austere.core.artifacts import Artifact
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.chat_completions_compatible import (
    ChatCompletionsCompatibleLLM,
    StreamParseState,
    build_chat_completion_kwargs,
    finish_chat_completion_stream,
    parse_chat_completion_stream_chunk,
)
from austere.core.llm.deepseek import DeepSeekLLM
from austere.core.llm.messages import (
    LLMToolSchema,
    serialize_llm_message_to_openai_chat,
    tool_observation_to_llm_message,
)
from austere.core.llm.openrouter import OpenRouterLLM
from austere.core.llm.recording import _request_metadata
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run, RunState
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text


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


@pytest.mark.asyncio
async def test_openrouter_injects_run_scoped_session_without_dropping_reasoning():
    llm = OpenRouterLLM(
        model_name="openrouter-test",
        api_key="not-needed",
        openrouter_session=True,
        current_run_id=lambda: "run-123",
        extra_body={"reasoning": {"effort": "medium"}},
    )
    capture = _CaptureClient(
        stream_chunks=[
            {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"total_tokens": 1}},
        ],
        response={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}},
    )
    llm.client = capture

    await llm.generate([llm_from_dict({"role": "user", "content": "hello"})])

    assert capture.calls[0]["extra_body"] == {
        "reasoning": {"effort": "medium"},
        "session_id": "run-123",
    }


@pytest.mark.asyncio
async def test_openrouter_preserves_explicit_session_id():
    llm = OpenRouterLLM(
        model_name="openrouter-test",
        api_key="not-needed",
        openrouter_session=True,
        current_run_id=lambda: "run-123",
        extra_body={"reasoning": {"effort": "medium"}, "session_id": "manual"},
    )
    capture = _CaptureClient(
        stream_chunks=[],
        response={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}},
    )
    llm.client = capture

    await llm.generate([llm_from_dict({"role": "user", "content": "hello"})])

    assert capture.calls[0]["extra_body"] == {
        "reasoning": {"effort": "medium"},
        "session_id": "manual",
    }


@pytest.mark.asyncio
async def test_openrouter_session_disabled_still_deep_merges_extra_body():
    llm = OpenRouterLLM(
        model_name="openrouter-test",
        api_key="not-needed",
        openrouter_session=False,
        current_run_id=lambda: "run-123",
        extra_body={"reasoning": {"effort": "medium"}, "default": True},
    )
    capture = _CaptureClient(
        stream_chunks=[],
        response={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}},
    )
    llm.client = capture

    await llm.generate(
        [llm_from_dict({"role": "user", "content": "hello"})],
        extra_body={"reasoning": {"exclude": True}, "provider": {"order": ["Anthropic"]}},
    )

    assert capture.calls[0]["extra_body"] == {
        "reasoning": {"effort": "medium", "exclude": True},
        "default": True,
        "provider": {"order": ["Anthropic"]},
    }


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


@pytest.mark.asyncio
async def test_phase0_llm_node_aggregates_tool_call_contract_and_preserves_active_reasoning():
    node = LLMNode("llm", SingleModelRouter(_ToolCallDeltaLLM()))
    run = Run(id="run-phase0", history=HistoryStore())
    events = []
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "use a tool"}]]
        ),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-llm",
        node_id="llm",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    result = await node.run(ctx)

    assert result.output_text == ""
    assert result.reasoning == "need echo"
    assert result.reasoning_details == [{"type": "summary", "text": "tool needed"}]
    assert result.tool_calls == [
        ToolCall(
            id="call_1",
            name="echo",
            arguments='{"text":"hello"}',
        )
    ]
    assert result.llm_messages[0].tool_calls[0].wire_arguments == '{"text":"hello"}'
    assert [serialize_llm_message_to_openai_chat(message) for message in result.llm_messages] == [
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "need echo",
            "reasoning_details": [{"type": "summary", "text": "tool needed"}],
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text":"hello"}'},
                }
            ],
        }
    ]
    assert events == [
        (EventKind.THINKING_DELTA, {"text": "need "}),
        (EventKind.THINKING_DELTA, {"text": "echo"}),
    ]


def test_phase0_run_state_pending_tool_calls_contract():
    state = RunState(pending_tool_calls=[ToolCall(id="stale", name="old", arguments="{}")])
    engine = GraphEngine()
    call = ToolCall(id="call_1", name="echo", arguments='{"text":"hello"}')

    engine._update_pending_tools(NodeResult(tool_calls=[call]), state)
    assert state.pending_tool_calls == [call]

    engine._update_pending_tools(
        NodeResult(llm_messages=[llm_from_dict({"role": "assistant", "content": "final"})]), state
    )
    assert state.pending_tool_calls == [call]

    engine._update_pending_tools(
        NodeResult(
            tool_observations=[
                ToolObservation(
                    tool_call_id="call_1",
                    tool_name="echo",
                    arguments={"text": "hello"},
                    result=ToolResult(status="ok", text="hello"),
                )
            ]
        ),
        state,
    )
    assert state.pending_tool_calls == []


@pytest.mark.asyncio
async def test_phase0_tool_node_consumes_tool_call_arguments_as_json_string():
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo text.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        lambda text: text,
    )
    run = Run(id="run-tools", history=HistoryStore())
    run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"text":"hello"}')]
    node = ToolNode("tools", ToolExecutor(provider))

    result = await node.run(
        NodeContext(
            window=ContextWindow(),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-tools",
            node_id="tools",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.tool_observations[0].arguments == {"text": "hello"}
    assert serialize_llm_message_to_openai_chat(tool_observation_to_llm_message(result.tool_observations[0])) == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "hello",
    }


def test_phase0_tool_observation_to_message_appends_artifact_summaries():
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="write_report",
        arguments={"path": "report.txt"},
        result=ToolResult(
            status="ok",
            text="created",
            artifacts=[
                Artifact(
                    id="artifact_1",
                    name="report.txt",
                    mime_type="text/plain",
                    uri="file:///tmp/report.txt",
                )
            ],
        ),
    )

    assert serialize_llm_message_to_openai_chat(tool_observation_to_llm_message(observation)) == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "created\n\nArtifacts:\nArtifact artifact_1: file:///tmp/report.txt (text/plain)",
    }


def test_phase0_node_result_message_metadata_is_indexed_by_message_position():
    run = Run(id="run-persist", history=HistoryStore())
    result = NodeResult(
        llm_messages=[
            llm_from_dict({"role": "assistant", "content": "first"}),
            llm_from_dict({"role": "assistant", "content": "second"}),
        ],
        message_metadata={1: HistoryMetadata(interrupted=True)},
    )

    GraphEngine()._persist_result(result, run, node_id="llm", step_id="step-1")

    messages = list(run.history.items())
    assert llm_text(messages[0].content) == "first"
    assert messages[0].metadata.node_id == "llm"
    assert messages[0].metadata.interrupted is False
    assert llm_text(messages[1].content) == "second"
    assert messages[1].metadata.interrupted is True


def test_phase0_record_replay_request_hash_includes_provider_model_messages_tools_and_kwargs():
    messages = [{"role": "user", "content": "hello"}]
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
    base = _request_metadata(
        provider="deepseek",
        model="model",
        method="generate_stream",
        messages=messages,
        tools=tools,
        default_kwargs={"temperature": 0.3},
        call_kwargs={"response_format": {"type": "json_object"}},
    )
    default_kwargs_changed = _request_metadata(
        provider="deepseek",
        model="model",
        method="generate_stream",
        messages=messages,
        tools=tools,
        default_kwargs={"temperature": 0.4},
        call_kwargs={"response_format": {"type": "json_object"}},
    )

    variants = [
        {"provider": "openrouter"},
        {"model": "other-model"},
        {"messages": [{"role": "user", "content": "different"}]},
        {"tools": None},
        {"call_kwargs": {"response_format": {"type": "text"}}},
    ]
    for variant in variants:
        changed = _request_metadata(
            provider=variant.get("provider", "deepseek"),
            model=variant.get("model", "model"),
            method="generate_stream",
            messages=variant.get("messages", messages),
            tools=variant.get("tools", tools),
            default_kwargs={"temperature": 0.3},
            call_kwargs=variant.get("call_kwargs", {"response_format": {"type": "json_object"}}),
        )
        assert changed["request_hash"] != base["request_hash"]

    assert default_kwargs_changed["request_hash"] != base["request_hash"]
    assert default_kwargs_changed["request_summary"] == base["request_summary"]
    assert base["request_summary"] == {
        "message_count": 1,
        "message_roles": ["user"],
        "tool_names": ["echo"],
        "kwargs_keys": ["response_format", "temperature"],
        "json_mode": True,
    }


class _ToolCallDeltaLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(
            delta_type="reasoning",
            text="need ",
            reasoning_metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning_content",
            },
        )
        yield StreamChunk(
            delta_type="reasoning",
            text="echo",
            reasoning_metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning_content",
            },
        )
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="1")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="ec")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="ho")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text"')
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=':"hello"}')
        yield StreamChunk(
            delta_type="done",
            usage={"total_tokens": 5},
            finish_reason="tool_calls",
            reasoning_details=[{"type": "summary", "text": "tool needed"}],
        )


class _CaptureClient:
    def __init__(self, *, stream_chunks: list[dict[str, Any]], response: dict[str, Any]):
        self.calls: list[dict[str, Any]] = []
        self.chat = _CaptureChat(self, stream_chunks=stream_chunks, response=response)


class _CaptureChat:
    def __init__(self, capture: _CaptureClient, *, stream_chunks: list[dict[str, Any]], response: dict[str, Any]):
        self.completions = _CaptureCompletions(capture, stream_chunks=stream_chunks, response=response)


class _CaptureCompletions:
    def __init__(self, capture: _CaptureClient, *, stream_chunks: list[dict[str, Any]], response: dict[str, Any]):
        self.capture = capture
        self.stream_chunks = stream_chunks
        self.response = response

    async def create(self, **kwargs):
        self.capture.calls.append(dict(kwargs))
        if kwargs.get("stream"):

            async def _stream():
                for chunk in self.stream_chunks:
                    yield _RawObject(chunk)

            return _stream()
        return _RawObject(self.response)


class _RawObject:
    def __init__(self, raw: dict[str, Any]):
        self.raw = raw

    def model_dump(self) -> dict[str, Any]:
        return self.raw
