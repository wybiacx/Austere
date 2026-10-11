from __future__ import annotations

import httpx2
import openai
import pytest

from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.llm.errors import LLMProviderStreamError
from tests.helpers.llm_messages import llm_from_dict


class _FakeChatChunk:
    def __init__(self, raw):
        self._raw = raw

    def model_dump(self):
        return self._raw


class _FakeChatStream:
    def __init__(self, events):
        self._events = list(events)

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for event in self._events:
            if isinstance(event, Exception):
                raise event
            yield _FakeChatChunk(event)


class _FakeChatClient:
    class _Completions:
        def __init__(self, events):
            self._events = events

        async def create(self, **kwargs):
            return _FakeChatStream(self._events)

    class _Chat:
        def __init__(self, events):
            self.completions = _FakeChatClient._Completions(events)

    def __init__(self, events):
        self.chat = self._Chat(events)


def _llm(events) -> ChatCompletionsCompatibleLLM:
    llm = ChatCompletionsCompatibleLLM("model", "not-needed", "http://127.0.0.1/v1")
    llm.client = _FakeChatClient(events)
    return llm


def _bare_api_error() -> openai.APIError:
    # What the openai SDK raises for a gateway-style top-level `{"error": ...}`
    # SSE payload on an established (HTTP 200) stream: the bare APIError
    # class, with structured fields extracted from the error body.
    return openai.APIError(
        "Our servers are currently overloaded. Please try again later.",
        httpx2.Request("POST", "http://127.0.0.1/v1/chat/completions"),
        body={"message": "overloaded", "type": "server_error", "code": "overloaded"},
    )


@pytest.mark.asyncio
async def test_bare_api_error_is_normalized_to_provider_stream_error():
    llm = _llm([_bare_api_error()])

    with pytest.raises(LLMProviderStreamError, match="currently overloaded") as excinfo:
        [_ async for _ in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})])]

    assert excinfo.value.error_type == "server_error"
    assert excinfo.value.error_code == "overloaded"
    assert type(excinfo.value.__cause__) is openai.APIError


@pytest.mark.asyncio
async def test_bare_api_error_after_delta_propagates_normalized():
    llm = _llm(
        [
            {"choices": [{"delta": {"content": "partial"}, "finish_reason": None}]},
            _bare_api_error(),
        ]
    )

    chunks = []
    with pytest.raises(LLMProviderStreamError, match="currently overloaded"):
        async for chunk in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})]):
            chunks.append(chunk)

    assert [chunk.delta_type for chunk in chunks] == ["text"]
    assert chunks[0].text == "partial"


@pytest.mark.asyncio
async def test_api_error_subclass_passes_through():
    llm = _llm(
        [
            openai.APIConnectionError(
                message="peer closed connection",
                request=httpx2.Request("POST", "http://127.0.0.1/v1/chat/completions"),
            ),
        ]
    )

    with pytest.raises(openai.APIConnectionError, match="peer closed connection"):
        [_ async for _ in llm.generate_stream([llm_from_dict({"role": "user", "content": "hello"})])]
