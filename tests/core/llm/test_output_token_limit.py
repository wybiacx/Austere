from __future__ import annotations

from copy import deepcopy

import pytest

from austere.core.llm.anthropic_messages import DEFAULT_MAX_TOKENS, build_anthropic_messages_request
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.chat_completions_compatible import build_chat_completion_kwargs
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.llm.openai_responses import build_openai_responses_request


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
def test_native_output_limits_preserve_call_overrides_and_capabilities(provider, key, stream):
    defaults = {key: 20000}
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

    for requested, expected in [(4000, 3000), (1024, 1024)]:
        call = {key: requested}
        payload = build(call)
        assert payload[key] == expected
        assert set(payload) & {"max_tokens", "max_completion_tokens", "max_output_tokens"} == {key}
        assert call == {key: requested}
    assert defaults == {key: 20000}
    assert build({})[key] == 3000


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "options, expected_output",
    [
        ({}, DEFAULT_MAX_TOKENS),
        ({"thinking": {"type": "adaptive"}}, DEFAULT_MAX_TOKENS),
        ({"max_tokens": 8192, "thinking": {"type": "enabled", "budget_tokens": 8000}}, 8192),
    ],
)
def test_anthropic_preserves_native_output_and_thinking_configuration(options, expected_output, stream):
    original = deepcopy(options)
    payload = build_anthropic_messages_request(
        model_name="test", default_kwargs=options, messages=[], stream=stream
    ).payload
    assert payload["max_tokens"] == expected_output
    if "thinking" in options:
        assert payload["thinking"] == options["thinking"]
    else:
        assert "thinking" not in payload
    assert options == original


@pytest.mark.parametrize("provider", ["chat", "responses"])
@pytest.mark.parametrize("stream", [False, True])
def test_unconfigured_output_limit_is_not_invented(provider, stream):
    caps = ModelCapabilities(context_window=200_000, max_output_tokens=8192)
    args = dict(model_name="test", default_kwargs={}, messages=[], capabilities=caps, stream=stream)
    payload = (
        build_chat_completion_kwargs(**args) if provider == "chat" else build_openai_responses_request(**args).payload
    )
    assert not (set(payload) & {"max_tokens", "max_completion_tokens", "max_output_tokens"})


@pytest.mark.parametrize("stream", [False, True])
def test_chat_preserves_extra_body_without_consolidating_output_fields(stream):
    options = {
        "max_tokens": 2048,
        "extra_body": {"max_tokens": 1024, "reasoning": {"max_tokens": 10000}, "custom": True},
    }
    original = deepcopy(options)
    payload = build_chat_completion_kwargs(model_name="test", messages=[], default_kwargs=options, stream=stream)
    assert payload["max_tokens"] == 2048
    assert payload["extra_body"] == original["extra_body"]
    assert options == original
