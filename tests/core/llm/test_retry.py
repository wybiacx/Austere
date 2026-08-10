from __future__ import annotations

import ssl

import httpx

from austere.core.llm.anthropic_messages import AnthropicMessagesLLM
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.llm.openai_responses import OpenAIResponsesLLM
from austere.core.llm.retry import LLM_REQUEST_TIMEOUT, is_retryable_llm_error


def test_llm_clients_disable_sdk_retries_and_use_global_timeout():
    llms = [
        ChatCompletionsCompatibleLLM("model", "not-needed", "http://127.0.0.1/v1"),
        OpenAIResponsesLLM("model", "not-needed"),
        AnthropicMessagesLLM("model", "not-needed"),
    ]

    for llm in llms:
        assert llm.client.max_retries == 0
        assert llm.client.timeout == LLM_REQUEST_TIMEOUT


def test_ssl_error_is_retryable_llm_error():
    assert is_retryable_llm_error(ssl.SSLError("record layer failure"))


def test_retryable_http_status_codes_are_retryable():
    for status_code in (408, 409, 429, 500, 502, 503, 504, 529):
        assert is_retryable_llm_error(_StatusError(status_code))


def test_non_retryable_http_status_codes_are_not_retryable():
    for status_code in (400, 401, 403, 404, 422):
        assert not is_retryable_llm_error(_StatusError(status_code))


def test_httpx_transport_errors_are_retryable():
    assert is_retryable_llm_error(httpx.RemoteProtocolError("server disconnected"))
    assert is_retryable_llm_error(httpx.ReadTimeout("read timed out"))
    assert is_retryable_llm_error(httpx.ConnectError("connect failed"))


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


def test_anthropic_overloaded_error_is_retryable():
    assert is_retryable_llm_error(_AnthropicStreamError("overloaded_error"))
    assert not is_retryable_llm_error(_AnthropicStreamError("invalid_request_error"))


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


class _AnthropicStreamError(RuntimeError):
    def __init__(self, error_type: str):
        self.error_type = error_type
        super().__init__(error_type)
