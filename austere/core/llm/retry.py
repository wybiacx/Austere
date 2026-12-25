from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx2

from austere.core.llm.base import StreamChunk
from austere.core.llm.errors import (
    LLMProviderStreamError,
    LLMRequestRejected,
    LLMStreamInterrupted,
    classify_request_rejection,
)

# Fast start absorbs the common one-shot blips (connection reset, single
# 5xx), then escalates for sustained provider overload. The schedule length
# IS the retry budget: max retries = len(delays), attempts = len + 1.
LLM_RETRY_DELAYS_SECONDS = (1.0, 2.0, 5.0, 5.0, 15.0, 15.0, 15.0, 30.0, 30.0)
LLM_MAX_RETRIES = len(LLM_RETRY_DELAYS_SECONDS)
LLM_TOTAL_ATTEMPTS = LLM_MAX_RETRIES + 1
LLM_RETRY_PHASE_PRE_DELTA = "stream_setup_or_pre_delta"
LLM_RETRY_PHASE_MID_STREAM = "mid_stream_after_delta"
# A server-provided Retry-After beats the schedule (429/503 know better than
# we do), but proxy-supplied values are untrusted: cap the wait.
RETRY_AFTER_CAP_SECONDS = 60.0
LLM_REQUEST_TIMEOUT = httpx2.Timeout(connect=10.0, read=180.0, write=60.0, pool=30.0)

_RETRYABLE_STATUS_CODES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
_NON_RETRYABLE_STATUS_CODES = frozenset({400, 401, 403, 404, 422})
# In-band stream errors (LLMProviderStreamError) default to retryable: the
# stream was established, so auth and request shape already passed server
# validation and what arrives in-band is almost always a server-side
# transient. This denylist names the provider error types/codes that are
# caller mistakes and must fail fast instead. It is a safety valve, not an
# exhaustive catalog — a permanent code missing here costs one bounded run
# through the retry budget, never an unbounded loop.
_NON_RETRYABLE_PROVIDER_ERROR_TYPES = frozenset(
    {
        "authentication_error",
        "billing_not_active",
        "content_filter",
        "content_policy_violation",
        "context_length_exceeded",
        "insufficient_quota",
        "invalid_api_key",
        "invalid_prompt",
        "invalid_request_error",
        "model_not_found",
        "not_found_error",
        "permission_error",
        "request_too_large",
        "string_above_max_length",
    }
)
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


class LLMServiceError(RuntimeError):
    """A service configuration problem, without the potentially sensitive response body."""


def _service_problem(exc: Exception) -> str | None:
    status = _status_code(exc) if getattr(exc, "response", None) is not None else None
    code = getattr(exc, "code", None) or getattr(exc, "error_code", None) or getattr(exc, "error_type", None)
    if status in (301, 302, 303, 307, 308):
        return "Model endpoint redirected the request. Configure the final API base URL."
    if status == 401 or code in ("authentication_error", "invalid_api_key"):
        return "Authentication failed. Check the API key and service region."
    if status == 403 or code == "permission_error":
        return "Access denied. Check model access and account permissions."
    if status == 404 or code in ("model_not_found", "not_found_error"):
        return "Model or endpoint not found. Check the exact model ID and API base URL."
    return None


class LLMRetryExhaustedError(RuntimeError):
    pass


RetryCallback = Callable[[dict[str, Any]], None]
StreamFactory = Callable[[], AsyncIterator[StreamChunk]]


async def generate_stream_with_retries(
    stream_factory: StreamFactory,
    *,
    on_retry: RetryCallback | None = None,
    delays: Sequence[float] | None = None,
) -> AsyncIterator[StreamChunk]:
    """Stream with retries; the single owner of retry/restart/pause decisions.

    Decision matrix (providers only normalize errors, they never decide):
    - pre-delta:  retryable -> back off and retry; non-retryable -> raise;
      exhausted -> LLMRetryExhaustedError.
    - post-delta: retryable -> yield a ``retry_reset`` chunk (consumers must
      drop this attempt's accumulated buffers) and re-request from scratch;
      non-retryable or exhausted -> LLMStreamInterrupted, so the node pauses
      gracefully with the last attempt's partial instead of hard-crashing
      the turn.

    ``delays`` overrides the built-in schedule (the ``retry_delays`` runtime
    knob); its length is the retry budget. A server Retry-After header beats
    the scheduled delay, capped at RETRY_AFTER_CAP_SECONDS.
    """
    schedule = tuple(delays) if delays is not None else LLM_RETRY_DELAYS_SECONDS
    total_attempts = len(schedule) + 1
    for attempt in range(1, total_attempts + 1):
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
            if not is_retryable_llm_error(exc):
                problem = _service_problem(exc)
                if problem:
                    if yielded_model_delta:
                        raise LLMStreamInterrupted(problem) from None
                    raise LLMServiceError(problem) from None
                rejection = classify_request_rejection(exc, status_code=_status_code(exc), partial=yielded_model_delta)
                if rejection is not None:
                    safe_error = LLMRequestRejected(rejection)
                    if yielded_model_delta:
                        raise LLMStreamInterrupted(str(safe_error), request_rejection=rejection) from exc
                    raise safe_error from exc
                if yielded_model_delta:
                    raise LLMStreamInterrupted(str(exc) or type(exc).__name__) from exc
                raise
            if attempt >= total_attempts:
                if yielded_model_delta:
                    raise LLMStreamInterrupted(str(exc) or type(exc).__name__) from exc
                raise retry_exhausted_error(exc, total_attempts=total_attempts) from exc
            retry_after = retry_after_seconds(exc)
            scheduled = _retry_delay(attempt, schedule)
            delay = scheduled if retry_after is None else retry_after
            if yielded_model_delta:
                yield StreamChunk(delta_type="retry_reset")
            if on_retry is not None:
                on_retry(
                    retry_event_payload(
                        exc,
                        attempt=attempt,
                        delay_seconds=delay,
                        mid_stream=yielded_model_delta,
                        max_retries=len(schedule),
                    )
                )
            await asyncio.sleep(delay)


def is_model_delta(chunk: StreamChunk) -> bool:
    return chunk.delta_type in {"text", "reasoning", "tool_call"}


def retry_event_payload(
    exc: Exception,
    *,
    attempt: int,
    delay_seconds: float,
    mid_stream: bool = False,
    max_retries: int = LLM_MAX_RETRIES,
) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "max_retries": max_retries,
        "next_attempt": attempt + 1,
        "delay_seconds": delay_seconds,
        "error_type": type(exc).__name__,
        "phase": LLM_RETRY_PHASE_MID_STREAM if mid_stream else LLM_RETRY_PHASE_PRE_DELTA,
    }


def retry_exhausted_error(exc: Exception, *, total_attempts: int = LLM_TOTAL_ATTEMPTS) -> LLMRetryExhaustedError:
    return LLMRetryExhaustedError(
        f"LLM request failed after {total_attempts} attempts due to repeated transient errors: "
        f"{type(exc).__name__}: {exc}"
    )


def retry_after_seconds(exc: BaseException) -> float | None:
    """Server-provided Retry-After from the exception tree, capped.

    Accepts both header forms: delta-seconds and HTTP-date. None when absent,
    unparseable, or already in the past."""
    for current in _walk_exception_tree(exc):
        headers = getattr(getattr(current, "response", None), "headers", None)
        if headers is None:
            continue
        try:
            raw = headers.get("retry-after")
        except (TypeError, AttributeError):
            continue
        if raw is None:
            continue
        value = _parse_retry_after(str(raw).strip())
        if value is not None and value >= 0:
            return min(value, RETRY_AFTER_CAP_SECONDS)
    return None


def _parse_retry_after(raw: str) -> float | None:
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    return (target - datetime.now(UTC)).total_seconds()


def is_retryable_llm_error(exc: BaseException) -> bool:
    retryable = False
    for current in _walk_exception_tree(exc):
        status_code = _status_code(current)
        if status_code in _NON_RETRYABLE_STATUS_CODES:
            return False
        if _provider_error_field(current, "error_type") in _NON_RETRYABLE_PROVIDER_ERROR_TYPES:
            return False
        if _provider_error_field(current, "error_code") in _NON_RETRYABLE_PROVIDER_ERROR_TYPES:
            return False
        if status_code in _RETRYABLE_STATUS_CODES:
            retryable = True
        if isinstance(current, ssl.SSLError):
            retryable = True
        if _is_transport_error(current):
            retryable = True
        if isinstance(current, LLMProviderStreamError):
            retryable = True
    return retryable


def _retry_delay(attempt: int, schedule: Sequence[float]) -> float:
    index = max(0, min(attempt - 1, len(schedule) - 1))
    return schedule[index]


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
    return cls.__name__ in _TRANSPORT_ERROR_NAMES and root_module in {
        "httpx",
        "httpcore",
        "httpx2",
        "httpcore2",
        "openai",
        "anthropic",
    }


def _provider_error_field(exc: BaseException, field: str) -> str | None:
    value = getattr(exc, field, None)
    return value if isinstance(value, str) else None
