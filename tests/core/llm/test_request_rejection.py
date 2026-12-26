from __future__ import annotations

import json

import anthropic
import httpx2
import openai
import pytest

from austere.core.llm import LLMFactory, StreamChunk
from austere.core.llm.anthropic_messages import (
    AnthropicStreamParseState,
    _stream_error_from_status,
    parse_anthropic_stream_event,
)
from austere.core.llm.errors import (
    LLMProviderStreamError,
    LLMRequestRejected,
    LLMStreamInterrupted,
    classify_request_rejection,
    request_rejection,
)
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.llm.openai_responses import OpenAIResponsesStreamParseState, parse_openai_responses_stream_event
from austere.core.llm.retry import generate_stream_with_retries


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["chat_completions", "openai_responses"])
@pytest.mark.parametrize(
    "param,expected", [("temperature", ""), ("reasoning_effort", "reasoning_effort"), (None, "reasoning_effort")]
)
async def test_sdk_stream_param_survives_provider_normalization_and_classification(provider, param, expected):
    requests = []
    error = {
        "message": "temperature rejected; reasoning_effort also supplied; sensitive-provider-data",
        "type": "invalid_request_error",
        "param": param,
    }

    def respond(request):
        requests.append(request.url.path)
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps({'error': error})}\n\ndata: [DONE]\n\n",
        )

    llm = LLMFactory.create_llm(
        provider=provider, model_name="unknown", api_key="test-only", base_url="https://test.invalid/v1"
    )
    await llm.client.close()
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http:
        async with openai.AsyncOpenAI(
            api_key="test-only", base_url="https://test.invalid/v1", http_client=http
        ) as client:
            llm.client = client
            with pytest.raises(LLMRequestRejected) as caught:
                [
                    _
                    async for _ in generate_stream_with_retries(
                        lambda: llm.generate_stream([LLMMessage(role="user", content=[TextBlock("hello")])])
                    )
                ]
    assert caught.value.request_rejection.parameter == expected
    assert isinstance(caught.value.__cause__, LLMProviderStreamError)
    assert caught.value.__cause__.param == (param or "")
    assert len(requests) == 1
    assert "sensitive-provider-data" not in str(caught.value)
    assert "sensitive-provider-data" not in repr(caught.value.request_rejection)


@pytest.mark.parametrize(
    "shape", ["responses_top", "responses_error", "responses_failed", "anthropic_event", "anthropic_sdk"]
)
def test_native_stream_error_param_takes_precedence_over_message(shape):
    error = {
        "message": "temperature rejected; reasoning_effort also supplied",
        "type": "invalid_request_error",
        "code": "invalid_request_error",
        "param": "temperature",
    }
    if shape == "anthropic_sdk":
        response = httpx2.Response(200, request=httpx2.Request("POST", "https://test.invalid"))
        normalized = _stream_error_from_status(
            anthropic.APIStatusError(error["message"], response=response, body={"error": error})
        )
    else:
        with pytest.raises(LLMProviderStreamError) as caught:
            if shape == "anthropic_event":
                parse_anthropic_stream_event({"type": "error", "error": error}, AnthropicStreamParseState())
            else:
                raw = {
                    "responses_top": {**error, "type": "error"},
                    "responses_error": {"type": "error", "error": error},
                    "responses_failed": {"type": "response.failed", "response": {"error": error}},
                }[shape]
                parse_openai_responses_stream_event(raw, OpenAIResponsesStreamParseState())
        normalized = caught.value
    assert normalized.param == "temperature"
    assert classify_request_rejection(normalized, status_code=None, partial=False).parameter == ""


def _error(provider, status, parameter):
    message = f"unsupported {parameter}; sensitive-provider-data"
    body = {"type": "invalid_request_error", "param": parameter, "message": message}
    response = httpx2.Response(status, request=httpx2.Request("POST", "https://test.invalid"))
    if provider == "anthropic":
        return anthropic.BadRequestError(message, response=response, body={"error": body})
    return openai.APIStatusError(message, response=response, body=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "anthropic", "stream"])
@pytest.mark.parametrize("status", [400, 422])
@pytest.mark.parametrize("partial", [False, True])
async def test_parameter_rejection_is_safe_structured_and_never_retried(provider, status, partial):
    calls = 0
    error = _error(provider, status, "reasoning.effort")
    if provider == "stream":
        error = LLMProviderStreamError(
            "reasoning.effort is invalid: sensitive-provider-data", error_type="invalid_request_error"
        )

    async def stream():
        nonlocal calls
        calls += 1
        if partial:
            yield StreamChunk(delta_type="reasoning", text="partial")
        raise error

    with pytest.raises(LLMStreamInterrupted if partial else LLMRequestRejected) as caught:
        [_ async for _ in generate_stream_with_retries(stream)]
    rejection = request_rejection(caught.value)
    assert rejection.to_dict() == {
        "status_code": 0 if provider == "stream" else status,
        "parameter": "reasoning.effort",
        "partial": partial,
    }
    assert "sensitive-provider-data" not in str(caught.value)
    assert "sensitive-provider-data" not in repr(rejection)
    assert calls == 1


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_other_statuses_are_not_effort_rejections(status):
    assert (
        classify_request_rejection(_error("openai", status, "reasoning_effort"), status_code=status, partial=False)
        is None
    )


def test_uncertain_parameter_and_structured_non_effort_parameter_stay_uncertain():
    error = _error("openai", 400, "temperature")
    error.message = "effort is mentioned incidentally"
    assert classify_request_rejection(error, status_code=400, partial=False).parameter == ""
    assert classify_request_rejection(ConnectionError("effort"), status_code=None, partial=False) is None


@pytest.mark.parametrize("parameter", ["reasoning_effort", "output_config.effort", "thinking", "effort"])
def test_recognizes_only_safe_parameter_identifiers(parameter):
    rejection = classify_request_rejection(_error("openai", 400, parameter), status_code=400, partial=False)
    assert rejection.parameter == parameter


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize(
    "status, message", [(307, "redirected"), (401, "Authentication"), (403, "Access denied"), (404, "Model")]
)
async def test_service_diagnostics_do_not_include_response(provider, status, message):
    import traceback

    from austere.core.llm import LLMServiceError

    async def stream():
        raise _error(provider, status, "model")
        yield  # pragma: no cover

    with pytest.raises(LLMServiceError, match=message) as error:
        [_ async for _ in generate_stream_with_retries(stream)]
    assert "sensitive-provider-data" not in "".join(traceback.format_exception(error.value))
