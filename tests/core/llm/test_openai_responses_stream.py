from __future__ import annotations

import httpx2
import openai
import pytest

from austere.core.llm.messages import (
    LLMToolCall,
    TextBlock,
)
from austere.core.llm.openai_responses import (
    OpenAIResponsesLLM,
    OpenAIResponsesStreamError,
    OpenAIResponsesStreamParseState,
    finish_openai_responses_stream,
    parse_openai_responses_stream_event,
    serialize_llm_messages_to_openai_responses,
)
from tests.helpers.llm_messages import llm_from_dict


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
            {"type": "response.failed", "response": {"error": {"message": "failed", "code": "server_error"}}},
            state,
        )
    except OpenAIResponsesStreamError as exc:
        assert str(exc) == "failed"
        assert exc.error_code == "server_error"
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
        assert exc.error_code == "rate_limit_exceeded"
    else:
        raise AssertionError("expected OpenAIResponsesStreamError")


class _FakeResponsesEvent:
    def __init__(self, raw):
        self._raw = raw

    def model_dump(self, *, by_alias=False):
        assert by_alias is True
        return self._raw


class _FakeResponsesStream:
    def __init__(self, events):
        self._events = list(events)

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for event in self._events:
            if isinstance(event, Exception):
                raise event
            yield _FakeResponsesEvent(event)


class _FakeResponsesClient:
    class _Responses:
        def __init__(self, events):
            self._events = events

        async def create(self, **kwargs):
            return _FakeResponsesStream(self._events)

    def __init__(self, events):
        self.responses = self._Responses(events)


@pytest.mark.asyncio
async def test_phase4_openai_responses_sdk_bare_api_error_is_normalized():
    # The openai SDK pre-empts gateway-style top-level `{"error": ...}` SSE
    # payloads on an established stream and raises the bare APIError class.
    llm = OpenAIResponsesLLM("model", "not-needed")
    llm.client = _FakeResponsesClient(
        [
            openai.APIError(
                "Our servers are currently overloaded. Please try again later.",
                httpx2.Request("POST", "https://api.openai.com/v1/responses"),
                body={"message": "overloaded", "type": "server_error", "code": "overloaded"},
            ),
        ]
    )

    with pytest.raises(OpenAIResponsesStreamError, match="currently overloaded") as excinfo:
        [_ async for _ in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})])]

    assert excinfo.value.error_type == "server_error"
    assert excinfo.value.error_code == "overloaded"
    assert type(excinfo.value.__cause__) is openai.APIError


@pytest.mark.asyncio
async def test_phase4_openai_responses_sdk_api_error_subclass_passes_through():
    llm = OpenAIResponsesLLM("model", "not-needed")
    llm.client = _FakeResponsesClient(
        [
            openai.APIConnectionError(
                message="peer closed connection",
                request=httpx2.Request("POST", "https://api.openai.com/v1/responses"),
            ),
        ]
    )

    with pytest.raises(openai.APIConnectionError, match="peer closed connection"):
        [_ async for _ in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})])]
