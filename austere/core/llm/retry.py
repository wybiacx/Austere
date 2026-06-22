from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx

from austere.core.llm.base import StreamChunk
from austere.core.llm.errors import LLMStreamInterrupted

LLM_MAX_RETRIES = 5
LLM_TOTAL_ATTEMPTS = LLM_MAX_RETRIES + 1
LLM_RETRY_DELAYS_SECONDS = (1.0, 2.0)
LLM_RETRY_PHASE = "stream_setup_or_pre_delta"
LLM_REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=60.0, pool=30.0)

_RETRYABLE_STATUS_CODES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
_NON_RETRYABLE_STATUS_CODES = frozenset({400, 401, 403, 404, 422})
_TRANSPORT_ERROR_NAMES = frozenset(
    {
        "APIConnectionError",
        "APITimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "PoolTimeout",
        "ReadError",
        "ReadTimeout",
        "RemoteProtocolError",
        "TimeoutException",
        "WriteError",
        "WriteTimeout",
    }
)


class LLMRetryExhaustedError(RuntimeError):
    pass


RetryCallback = Callable[[dict[str, Any]], None]
StreamFactory = Callable[[], AsyncIterator[StreamChunk]]


async def generate_stream_with_retries(
    stream_factory: StreamFactory,
    *,
    on_retry: RetryCallback | None = None,
) -> AsyncIterator[StreamChunk]:
    for attempt in range(1, LLM_TOTAL_ATTEMPTS + 1):
        yielded_model_delta = False
        try:
            async for chunk in stream_factory():
                yielded_model_delta = yielded_model_delta or is_model_delta(chunk)
                yield chunk
            return
        except asyncio.CancelledError:
            raise
        except LLMStreamInterrupted:
            raise
        except Exception as exc:
            if yielded_model_delta:
                if is_retryable_llm_error(exc):
                    raise LLMStreamInterrupted(str(exc) or type(exc).__name__) from exc
                raise
            if not is_retryable_llm_error(exc):
                raise
            if attempt >= LLM_TOTAL_ATTEMPTS:
                raise retry_exhausted_error(exc) from exc
            delay = _retry_delay(attempt)
            if on_retry is not None:
                on_retry(retry_event_payload(exc, attempt=attempt, delay_seconds=delay))
            await asyncio.sleep(delay)


def is_model_delta(chunk: StreamChunk) -> bool:
    return chunk.delta_type in {"text", "reasoning", "tool_call"}


def retry_event_payload(exc: Exception, *, attempt: int, delay_seconds: float) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "max_retries": LLM_MAX_RETRIES,
        "next_attempt": attempt + 1,
        "delay_seconds": delay_seconds,
        "error_type": type(exc).__name__,
        "phase": LLM_RETRY_PHASE,
    }


def retry_exhausted_error(exc: Exception) -> LLMRetryExhaustedError:
    return LLMRetryExhaustedError(
        f"LLM request failed after {LLM_TOTAL_ATTEMPTS} attempts due to network instability: "
        f"{type(exc).__name__}: {exc}."
    )


def is_retryable_llm_error(exc: BaseException) -> bool:
    retryable = False
    for current in _walk_exception_tree(exc):
        status_code = _status_code(current)
        if status_code in _NON_RETRYABLE_STATUS_CODES:
            return False
        if status_code in _RETRYABLE_STATUS_CODES:
            retryable = True
        if isinstance(current, ssl.SSLError):
            retryable = True
        if _is_transport_error(current):
            retryable = True
        if _is_retryable_provider_stream_error(current):
            retryable = True
    return retryable


def _retry_delay(attempt: int) -> float:
    index = max(0, min(attempt - 1, len(LLM_RETRY_DELAYS_SECONDS) - 1))
    return LLM_RETRY_DELAYS_SECONDS[index]


def _walk_exception_tree(exc: BaseException) -> list[BaseException]:
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    result: list[BaseException] = []
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        result.append(current)
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        cause = current.__cause__
        if cause is not None:
            stack.append(cause)
    return result


def _status_code(exc: BaseException) -> int | None:
    value = getattr(exc, "status_code", None)
    if isinstance(value, int):
        return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int):
        return value
    return None


def _is_transport_error(exc: BaseException) -> bool:
    cls = type(exc)
    root_module = cls.__module__.split(".", 1)[0]
    return cls.__name__ in _TRANSPORT_ERROR_NAMES and root_module in {"httpx", "httpcore", "openai", "anthropic"}


def _is_retryable_provider_stream_error(exc: BaseException) -> bool:
    return getattr(exc, "error_type", None) == "overloaded_error"
