from __future__ import annotations

import json

import httpx
import openai
import pytest

from austere.core.context.compaction import SummaryBudget
from austere.core.llm.anthropic_messages import AnthropicMessagesLLM, build_anthropic_messages_request
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import resolve_output_token_limit
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM, build_chat_completion_kwargs
from austere.core.llm.errors import LLMCapabilityError
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.llm.openai_responses import OpenAIResponsesLLM, build_openai_responses_request


@pytest.mark.parametrize(
    "provider, key",
    [
        ("chat", "max_tokens"),
        ("chat", "max_completion_tokens"),
        ("anthropic", "max_tokens"),
        ("responses", "max_output_tokens"),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
def test_call_limit_is_translated_capped_and_does_not_mutate_defaults(provider, key, stream):
    defaults = {key: 20000}
    call = {"output_token_limit": 4000}
    caps = ModelCapabilities(max_output_tokens=3000)
    messages = [LLMMessage(role="user", content=[TextBlock("hello")])]

    def build(call_kwargs):
        kwargs = dict(
            model_name="test", default_kwargs=defaults, call_kwargs=call_kwargs, capabilities=caps, stream=stream
        )
        if provider == "chat":
            return build_chat_completion_kwargs(messages=[{"role": "user", "content": "hello"}], **kwargs)
        if provider == "anthropic":
            return build_anthropic_messages_request(messages=messages, **kwargs).payload
        return build_openai_responses_request(messages=messages, **kwargs).payload

    payload = build(call)
    assert payload[key] == 3000
    assert "output_token_limit" not in payload
    assert set(payload) & {"max_tokens", "max_completion_tokens", "max_output_tokens"} == {key}
    assert defaults == {key: 20000}
    assert call == {"output_token_limit": 4000}
    assert build({})[key] == 3000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cls, options, key, configured",
    [
        (ChatCompletionsCompatibleLLM, {"max_tokens": 1024}, "max_tokens", 1024),
        (ChatCompletionsCompatibleLLM, {"max_completion_tokens": 1024}, "max_completion_tokens", 1024),
        (ChatCompletionsCompatibleLLM, {"extra_body": {"max_completion_tokens": 1024}}, "max_completion_tokens", 1024),
        (ChatCompletionsCompatibleLLM, {"extra_body": {"max_tokens": 1024}}, "max_tokens", 1024),
        (ChatCompletionsCompatibleLLM, {"max_tokens": 2048, "extra_body": {"max_tokens": 1024}}, "max_tokens", 1024),
        (ChatCompletionsCompatibleLLM, {"max_tokens": 1024, "extra_body": {"max_tokens": 2048}}, "max_tokens", 2048),
        (AnthropicMessagesLLM, {"max_tokens": 1024}, "max_tokens", 1024),
        (OpenAIResponsesLLM, {"max_output_tokens": 1024}, "max_output_tokens", 1024),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
async def test_summary_budget_and_request_preserve_smaller_configured_limit(cls, options, key, configured, stream):
    llm = cls(
        model_name="test",
        api_key="not-needed",
        base_url="http://127.0.0.1/v1",
        capabilities=ModelCapabilities(context_window=32000),
        **options,
    )
    try:
        budget = SummaryBudget.for_model(llm)
        assert budget.output_tokens == configured
        assert budget.input_tokens == int(0.8 * (32000 - configured))
        args = dict(
            model_name="test",
            default_kwargs=llm.kwargs,
            stream=stream,
            call_kwargs={"output_token_limit": 8000},
            capabilities=llm.capabilities,
        )
        if cls is ChatCompletionsCompatibleLLM:
            payload = build_chat_completion_kwargs(messages=[], **args)
        elif cls is AnthropicMessagesLLM:
            payload = build_anthropic_messages_request(messages=[], **args).payload
        else:
            payload = build_openai_responses_request(messages=[], **args).payload
        assert payload[key] == configured
        assert set(payload) & {"max_tokens", "max_completion_tokens", "max_output_tokens"} == {key}
        assert not (set(payload.get("extra_body", {})) & {"max_tokens", "max_completion_tokens", "max_output_tokens"})
        assert llm.kwargs == options
    finally:
        await llm.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options, key",
    [
        ({"max_tokens": 1024}, "max_tokens"),
        ({"extra_body": {"max_completion_tokens": 1024}}, "max_completion_tokens"),
    ],
)
async def test_summary_request_stays_compatible_on_sdk_wire(options, key):
    observed = []

    def backend(request):
        body = json.loads(request.content)
        fields = {name: body[name] for name in ("max_tokens", "max_completion_tokens") if name in body}
        observed.append(fields)
        if set(fields) != {key} or fields[key] > 4096:
            return httpx.Response(
                400, json={"error": {"message": "unsupported output parameter", "type": "invalid_request_error"}}
            )
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": "test",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
            },
        )

    llm = ChatCompletionsCompatibleLLM(
        model_name="test", api_key="not-needed", base_url="http://127.0.0.1/v1", **options
    )
    await llm.client.close()
    llm.client = openai.AsyncOpenAI(
        api_key="not-needed",
        base_url="https://test.invalid/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(backend)),
    )
    try:
        messages = [LLMMessage(role="user", content=[TextBlock("short summary input")])]
        await llm.generate(messages)
        await llm.generate(messages, output_token_limit=SummaryBudget.for_model(llm).output_tokens)
        assert observed == [{key: 1024}, {key: 1024}]
    finally:
        await llm.close()


def test_chat_preserves_completion_parameter_type_from_extra_body():
    options = {"extra_body": {"max_completion_tokens": 1024, "custom": True}}
    payload = build_chat_completion_kwargs(
        model_name="test",
        default_kwargs=options,
        messages=[],
        call_kwargs={"output_token_limit": 8000},
    )
    assert payload["max_completion_tokens"] == 1024
    assert "max_tokens" not in payload
    assert payload["extra_body"] == {"custom": True}
    assert options["extra_body"]["max_completion_tokens"] == 1024


@pytest.mark.asyncio
async def test_configured_output_limit_cannot_be_raised_to_accommodate_thinking():
    options = {"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 8000}}
    llm = AnthropicMessagesLLM(model_name="test", api_key="not-needed", **options)
    try:
        with pytest.raises(LLMCapabilityError, match="thinking budget"):
            SummaryBudget.for_model(llm)
        with pytest.raises(LLMCapabilityError, match="thinking budget"):
            build_anthropic_messages_request(
                model_name="test",
                default_kwargs=options,
                messages=[],
                call_kwargs={"output_token_limit": 4096},
            )
    finally:
        await llm.close()


def test_extra_body_cannot_override_request_output_limit():
    defaults = {"max_tokens": 20000, "extra_body": {"max_tokens": 30000, "custom": True}}
    payload = build_chat_completion_kwargs(
        model_name="test",
        messages=[],
        default_kwargs=defaults,
        call_kwargs={"output_token_limit": 4000},
    )
    assert payload["max_tokens"] == 4000
    assert payload["extra_body"] == {"custom": True}
    assert defaults["extra_body"]["max_tokens"] == 30000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cls, options, expected",
    [
        (AnthropicMessagesLLM, {"thinking": {"type": "enabled", "budget_tokens": 8000}}, 9024),
        (ChatCompletionsCompatibleLLM, {"extra_body": {"reasoning": {"max_tokens": 8000}}}, 9024),
        (OpenAIResponsesLLM, {"thinking": {"type": "enabled", "budget_tokens": 8000}}, 4096),
    ],
)
async def test_model_reservation_matches_only_provider_supported_budget_options(cls, options, expected):
    llm = cls(model_name="test", api_key="not-needed", base_url="http://127.0.0.1/v1", **options)
    try:
        assert llm.resolve_output_token_limit(4096) == expected
    finally:
        await llm.close()


def test_limit_keeps_explicit_thinking_budget_and_visible_summary_room():
    options = {"thinking": {"type": "enabled", "budget_tokens": 8000}}
    assert resolve_output_token_limit(4096, ModelCapabilities(), options) == 9024
    payload = build_anthropic_messages_request(
        model_name="test", default_kwargs=options, messages=[], call_kwargs={"output_token_limit": 4096}
    ).payload
    assert payload["max_tokens"] == 9024
    assert payload["thinking"] == options["thinking"]
    with pytest.raises(LLMCapabilityError, match="thinking budget"):
        resolve_output_token_limit(4096, ModelCapabilities(max_output_tokens=8192), options)
    assert resolve_output_token_limit(4096, ModelCapabilities(reasoning=False), options) == 4096


def test_router_reasoning_budget_is_included():
    options = {"extra_body": {"reasoning": {"max_tokens": 10000}}}
    assert resolve_output_token_limit(8192, ModelCapabilities(), options) == 11024


@pytest.mark.parametrize("value", [0, -1, True, "100"])
def test_invalid_call_limit_is_rejected(value):
    with pytest.raises(ValueError, match="positive integer"):
        resolve_output_token_limit(value, ModelCapabilities())
