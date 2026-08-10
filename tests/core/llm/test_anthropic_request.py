from __future__ import annotations

from austere.core.llm.anthropic_messages import (
    build_anthropic_messages_request,
)
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.messages import (
    LLMMessage,
    TextBlock,
)
from tests.helpers.llm_messages import llm_messages_from_dicts


def test_phase1_anthropic_request_supports_thinking_kwarg():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"thinking": {"type": "enabled", "budget_tokens": 1024}},
        messages=llm_messages_from_dicts([{"role": "user", "content": "hello"}]),
    )

    assert request.payload["thinking"] == {"type": "enabled", "budget_tokens": 1024}
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_request_respects_reasoning_and_max_output_capabilities():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={
            "thinking": {"type": "enabled", "budget_tokens": 2048},
            "temperature": 0.3,
            "max_tokens": 8192,
            "parallel_tool_calls": True,
        },
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        capabilities=ModelCapabilities(reasoning=False, max_output_tokens=1024, parallel_tool_calls=False),
    )

    assert "thinking" not in request.payload
    assert request.payload["temperature"] == 0.3
    assert request.payload["max_tokens"] == 1024
    assert "parallel_tool_calls" not in request.payload
    assert request.ignored_kwargs == {
        "thinking": {"type": "enabled", "budget_tokens": 2048},
        "parallel_tool_calls": True,
    }


def test_phase4_anthropic_default_max_tokens_respects_max_output_capability():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        capabilities=ModelCapabilities(max_output_tokens=1024),
    )

    assert request.payload["max_tokens"] == 1024


def test_phase4_anthropic_adapter_keeps_response_format_as_ignored_degradation():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"response_format": {"type": "json_object"}},
        messages=[LLMMessage(role="user", content=[TextBlock("Return JSON.")])],
    )

    assert "response_format" not in request.payload
    assert request.ignored_kwargs == {"response_format": {"type": "json_object"}}


def test_phase4_anthropic_adapter_passes_output_config_effort():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"output_config": {"effort": "medium"}},
        messages=[LLMMessage(role="user", content=[TextBlock("Think efficiently.")])],
    )

    assert request.payload["output_config"] == {"effort": "medium"}
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_adapter_passes_temperature_without_thinking():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"temperature": 0.3},
        call_kwargs={"temperature": 0.2},
        messages=[LLMMessage(role="user", content=[TextBlock("Hello.")])],
    )

    assert request.payload["temperature"] == 0.2
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_adapter_drops_temperature_one_with_thinking():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"temperature": 1, "thinking": {"type": "enabled", "budget_tokens": 2048}},
        messages=[LLMMessage(role="user", content=[TextBlock("Think carefully.")])],
    )

    assert "temperature" not in request.payload
    assert request.payload["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert request.ignored_kwargs == {"temperature": 1}


def test_phase4_anthropic_adapter_drops_temperature_with_adaptive_thinking():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"temperature": 0.3, "thinking": {"type": "adaptive"}},
        call_kwargs={"temperature": 0.2},
        messages=[LLMMessage(role="user", content=[TextBlock("Think carefully.")])],
    )

    assert "temperature" not in request.payload
    assert request.payload["thinking"] == {"type": "adaptive"}
    assert request.ignored_kwargs == {"temperature": 0.2}
