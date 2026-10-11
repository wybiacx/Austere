from __future__ import annotations

import ssl
from datetime import UTC

import httpx
import httpx2
import pytest

from austere.core.llm.anthropic_messages import AnthropicMessagesLLM, AnthropicStreamError
from austere.core.llm.base import StreamChunk
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.llm.errors import LLMProviderStreamError, LLMStreamInterrupted
from austere.core.llm.openai_responses import OpenAIResponsesLLM
from austere.core.llm.retry import (
    LLM_REQUEST_TIMEOUT,
    LLM_RETRY_DELAYS_SECONDS,
    LLMRetryExhaustedError,
    generate_stream_with_retries,
    is_retryable_llm_error,
    retry_after_seconds,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("llm_class", [ChatCompletionsCompatibleLLM, OpenAIResponsesLLM, AnthropicMessagesLLM])
async def test_llm_clients_disable_sdk_retries_and_use_global_timeout(llm_class):
    llm = llm_class("model", "not-needed", "http://127.0.0.1/v1")
    try:
        assert llm.client.max_retries == 0
        assert llm.client.timeout == LLM_REQUEST_TIMEOUT
        assert isinstance(llm.client.timeout, httpx2.Timeout)
        assert llm.client.timeout.as_dict() == {"connect": 10.0, "read": 180.0, "write": 60.0, "pool": 30.0}
    finally:
        await llm.close()


def test_ssl_error_is_retryable_llm_error():
    assert is_retryable_llm_error(ssl.SSLError("record layer failure"))


def test_retryable_http_status_codes_are_retryable():
    for status_code in (408, 409, 429, 500, 502, 503, 504, 529):
        assert is_retryable_llm_error(_StatusError(status_code))


def test_non_retryable_http_status_codes_are_not_retryable():
    for status_code in (400, 401, 403, 404, 422):
        assert not is_retryable_llm_error(_StatusError(status_code))


@pytest.mark.parametrize("http_library", [httpx, httpx2])
@pytest.mark.parametrize("error_name", ["RemoteProtocolError", "ReadTimeout", "ConnectError"])
def test_http_transport_errors_are_retryable(http_library, error_name):
    assert is_retryable_llm_error(getattr(http_library, error_name)("transport failed"))


def test_sdk_named_transport_errors_are_retryable():
    assert is_retryable_llm_error(_OpenAIConnectionError("connect failed"))
    assert is_retryable_llm_error(_AnthropicTimeoutError("timed out"))


def test_retryable_cause_is_used_for_classification():
    exc = RuntimeError("wrapper")
    exc.__cause__ = ssl.SSLError("record layer failure")

    assert is_retryable_llm_error(exc)


def test_unrelated_context_is_not_used_for_classification():
    exc = RuntimeError("wrapper")
    exc.__context__ = ssl.SSLError("old unrelated transport error")

    assert not is_retryable_llm_error(exc)


def test_exception_group_is_used_for_classification():
    exc = ExceptionGroup("group", [RuntimeError("plain"), ssl.SSLError("record layer failure")])

    assert is_retryable_llm_error(exc)


def test_provider_stream_errors_default_to_retryable():
    # The stream was established (HTTP 200), so what arrives in-band is almost
    # always a server-side transient — including gateway payloads that carry
    # no structured error fields at all.
    assert is_retryable_llm_error(LLMProviderStreamError("Overloaded", error_type="overloaded_error"))
    assert is_retryable_llm_error(LLMProviderStreamError("internal glitch", error_type="server_error"))
    assert is_retryable_llm_error(LLMProviderStreamError("Our servers are currently overloaded."))


def test_provider_stream_error_denylist_is_not_retryable():
    assert not is_retryable_llm_error(LLMProviderStreamError("bad request", error_type="invalid_request_error"))
    assert not is_retryable_llm_error(LLMProviderStreamError("quota exhausted", error_code="insufficient_quota"))
    assert not is_retryable_llm_error(LLMProviderStreamError("blocked", error_code="content_filter"))
    # Permanent Responses/gateway failure codes must not burn the retry budget.
    assert not is_retryable_llm_error(LLMProviderStreamError("bad prompt", error_code="invalid_prompt"))
    assert not is_retryable_llm_error(LLMProviderStreamError("too long", error_code="context_length_exceeded"))
    assert not is_retryable_llm_error(LLMProviderStreamError("too long", error_code="string_above_max_length"))
    assert not is_retryable_llm_error(LLMProviderStreamError("no model", error_code="model_not_found"))


def test_anthropic_stream_error_classification():
    assert is_retryable_llm_error(AnthropicStreamError("overloaded_error", "Overloaded"))
    assert is_retryable_llm_error(AnthropicStreamError("api_error", "internal server error"))
    assert not is_retryable_llm_error(AnthropicStreamError("invalid_request_error", "bad request"))


def _no_sleep_retries(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)


@pytest.mark.asyncio
async def test_mid_stream_retryable_error_emits_retry_reset_and_restreams(monkeypatch):
    _no_sleep_retries(monkeypatch)
    calls = 0

    async def stream():
        nonlocal calls
        calls += 1
        if calls == 1:
            yield StreamChunk(delta_type="text", text="partial")
            raise LLMProviderStreamError("Overloaded", error_type="overloaded_error")
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done")

    chunks = [chunk async for chunk in generate_stream_with_retries(lambda: stream())]

    # The consumer sees the discarded attempt, then the reset marker, then the
    # full restarted stream — the reset is its contract to drop its buffers.
    assert [chunk.delta_type for chunk in chunks] == ["text", "retry_reset", "text", "done"]
    assert calls == 2


@pytest.mark.asyncio
async def test_mid_stream_non_retryable_error_becomes_stream_interrupted():
    async def stream():
        yield StreamChunk(delta_type="text", text="partial")
        raise LLMProviderStreamError("bad request", error_type="invalid_request_error")

    with pytest.raises(LLMStreamInterrupted, match="parameters were rejected") as caught:
        [_ async for _ in generate_stream_with_retries(lambda: stream())]
    assert caught.value.request_rejection.partial
    assert caught.value.request_rejection.parameter == ""


@pytest.mark.asyncio
async def test_mid_stream_exhaustion_becomes_stream_interrupted(monkeypatch):
    _no_sleep_retries(monkeypatch)
    calls = 0

    async def stream():
        nonlocal calls
        calls += 1
        yield StreamChunk(delta_type="text", text="partial")
        raise LLMProviderStreamError("Overloaded", error_type="overloaded_error")

    with pytest.raises(LLMStreamInterrupted, match="Overloaded"):
        [_ async for _ in generate_stream_with_retries(lambda: stream())]

    assert calls == 10


def test_default_schedule_is_fast_start_then_tiered():
    assert LLM_RETRY_DELAYS_SECONDS == (1.0, 2.0, 5.0, 5.0, 15.0, 15.0, 15.0, 30.0, 30.0)


def _rate_limited(retry_after: str) -> RuntimeError:
    exc = _StatusError(429)
    exc.response = httpx.Response(
        429,
        headers={"retry-after": retry_after},
        request=httpx.Request("GET", "http://127.0.0.1/v1"),
    )
    return exc


def test_retry_after_seconds_reads_header_and_caps():
    assert retry_after_seconds(_rate_limited("0")) == 0.0
    assert retry_after_seconds(_rate_limited("20")) == 20.0
    assert retry_after_seconds(_rate_limited("300")) == 60.0
    # Garbage and negative values fall back to the schedule.
    assert retry_after_seconds(_rate_limited("soonish")) is None
    assert retry_after_seconds(_rate_limited("-5")) is None
    assert retry_after_seconds(_StatusError(429)) is None


def test_retry_after_seconds_parses_http_date_form():
    from datetime import datetime, timedelta
    from email.utils import format_datetime

    future = format_datetime(datetime.now(UTC) + timedelta(seconds=45))
    value = retry_after_seconds(_rate_limited(future))
    assert value is not None and 40.0 < value <= 45.0

    far_future = format_datetime(datetime.now(UTC) + timedelta(seconds=300))
    assert retry_after_seconds(_rate_limited(far_future)) == 60.0

    past = format_datetime(datetime.now(UTC) - timedelta(seconds=30))
    assert retry_after_seconds(_rate_limited(past)) is None


def test_retry_after_seconds_walks_the_cause_chain():
    wrapper = RuntimeError("wrapped")
    wrapper.__cause__ = _rate_limited("15")
    assert retry_after_seconds(wrapper) == 15.0


@pytest.mark.asyncio
async def test_retry_after_header_overrides_schedule(monkeypatch):
    sleeps: list[float] = []

    async def record_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", record_sleep)
    calls = 0

    async def stream():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _rate_limited("20")
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done")

    events: list[dict] = []
    chunks = [c async for c in generate_stream_with_retries(lambda: stream(), on_retry=events.append)]

    assert [c.delta_type for c in chunks] == ["text", "done"]
    assert sleeps == [20.0]
    assert events[0]["delay_seconds"] == 20.0


@pytest.mark.asyncio
async def test_zero_retry_after_header_overrides_schedule(monkeypatch):
    sleeps: list[float] = []

    async def record_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", record_sleep)
    calls = 0

    async def stream():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _rate_limited("0")
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done")

    events: list[dict] = []
    chunks = [
        c
        async for c in generate_stream_with_retries(
            lambda: stream(),
            delays=(7.0,),
            on_retry=events.append,
        )
    ]

    assert [c.delta_type for c in chunks] == ["text", "done"]
    assert sleeps == [0.0]
    assert events[0]["delay_seconds"] == 0.0


@pytest.mark.asyncio
async def test_custom_delays_set_the_retry_budget():
    calls = 0

    async def stream():
        nonlocal calls
        calls += 1
        raise ssl.SSLError("record layer failure")
        if False:
            yield StreamChunk(delta_type="done")

    with pytest.raises(LLMRetryExhaustedError, match="failed after 2 attempts"):
        [_ async for _ in generate_stream_with_retries(lambda: stream(), delays=(0.0,))]

    assert calls == 2


@pytest.mark.asyncio
async def test_empty_delays_mean_zero_retries():
    calls = 0

    async def stream():
        nonlocal calls
        calls += 1
        raise ssl.SSLError("record layer failure")
        if False:
            yield StreamChunk(delta_type="done")

    with pytest.raises(LLMRetryExhaustedError, match="failed after 1 attempt"):
        [_ async for _ in generate_stream_with_retries(lambda: stream(), delays=())]

    assert calls == 1


class _StatusError(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


class _OpenAIConnectionError(RuntimeError):
    pass


_OpenAIConnectionError.__name__ = "APIConnectionError"
_OpenAIConnectionError.__module__ = "openai"


class _AnthropicTimeoutError(RuntimeError):
    pass


_AnthropicTimeoutError.__name__ = "APITimeoutError"
_AnthropicTimeoutError.__module__ = "anthropic"
