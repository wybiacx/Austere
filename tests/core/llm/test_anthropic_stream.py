from __future__ import annotations

import anthropic
import httpx2
import pytest

from austere.core.llm.anthropic_messages import (
    AnthropicMessagesLLM,
    AnthropicStreamError,
    AnthropicStreamParseState,
    finish_anthropic_stream,
    parse_anthropic_stream_event,
)
from tests.helpers.anthropic_fakes import _FakeAnthropicClient
from tests.helpers.llm_messages import llm_from_dict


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
async def test_phase1_anthropic_stream_error_after_delta_propagates_normalized():
    # The provider only normalizes; the retry layer owns the
    # retry/restart/pause decision, so the error keeps its provider shape
    # even after deltas were yielded.
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    llm.client = _FakeAnthropicClient(
        [
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "partial"}},
            {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
        ]
    )

    chunks = []
    try:
        with pytest.raises(AnthropicStreamError, match="overloaded_error: Overloaded"):
            async for chunk in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})]):
                chunks.append(chunk)
    finally:
        await llm.close()

    assert len(chunks) == 1
    assert chunks[0].delta_type == "text"
    assert chunks[0].text == "partial"


@pytest.mark.asyncio
async def test_phase1_anthropic_sdk_transport_error_after_delta_passes_through():
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    llm.client = _FakeAnthropicClient(
        [
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "partial"}},
            anthropic.APIConnectionError(
                message="peer closed connection",
                request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"),
            ),
        ]
    )

    chunks = []
    try:
        with pytest.raises(anthropic.APIConnectionError, match="peer closed connection"):
            async for chunk in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})]):
                chunks.append(chunk)
    finally:
        await llm.close()

    assert len(chunks) == 1
    assert chunks[0].delta_type == "text"
    assert chunks[0].text == "partial"


def _sdk_in_band_status_error(body: object) -> anthropic.APIStatusError:
    # What the anthropic SDK actually raises for an in-band `error` SSE event:
    # `_make_status_error` runs against the streaming response, whose HTTP
    # status is 200, so it falls through to the generic APIStatusError.
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.APIStatusError(
        str(body),
        response=httpx2.Response(200, request=request),
        body=body,
    )


@pytest.mark.asyncio
async def test_phase1_anthropic_sdk_in_band_status_error_is_normalized():
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    llm.client = _FakeAnthropicClient(
        [
            _sdk_in_band_status_error(
                {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
            ),
        ]
    )

    try:
        with pytest.raises(AnthropicStreamError, match="overloaded_error: Overloaded") as excinfo:
            [_ async for _ in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})])]
    finally:
        await llm.close()

    assert excinfo.value.error_type == "overloaded_error"
    assert isinstance(excinfo.value.__cause__, anthropic.APIStatusError)


@pytest.mark.asyncio
async def test_phase1_anthropic_non_200_status_error_passes_through():
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    llm.client = _FakeAnthropicClient(
        [
            anthropic.APIStatusError(
                "internal error",
                response=httpx2.Response(500, request=request),
                body={"type": "error", "error": {"type": "api_error", "message": "internal error"}},
            ),
        ]
    )

    try:
        with pytest.raises(anthropic.APIStatusError, match="internal error"):
            [_ async for _ in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})])]
    finally:
        await llm.close()
