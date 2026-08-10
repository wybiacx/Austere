from __future__ import annotations

from austere.core.llm.anthropic_messages import build_anthropic_messages_request
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import require_vision_capability
from austere.core.llm.errors import LLMCapabilityError
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    LLMToolSchema,
    ReasoningContent,
    TextBlock,
)
from austere.core.llm.openai_responses import (
    build_openai_responses_request,
)


def test_phase4_provider_adapters_reject_tools_when_capability_is_disabled():
    tool = LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})

    for builder in (
        build_anthropic_messages_request,
        build_openai_responses_request,
    ):
        try:
            builder(
                model_name="model-test",
                default_kwargs={},
                messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                tools=[tool],
                capabilities=ModelCapabilities(tool_calling=False),
            )
        except LLMCapabilityError as exc:
            assert "tool calling" in str(exc)
        else:
            raise AssertionError("expected LLMCapabilityError")


def test_phase4_provider_adapters_reject_historical_tool_loop_when_capability_is_disabled():
    tool_call_message = LLMMessage(
        role="assistant",
        tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={"text": "hi"})],
    )
    tool_result_message = LLMMessage(
        role="tool",
        content=[TextBlock("hi")],
        tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
    )

    for messages in ([tool_call_message], [tool_result_message]):
        for builder in (
            build_anthropic_messages_request,
            build_openai_responses_request,
        ):
            try:
                builder(
                    model_name="model-test",
                    default_kwargs={},
                    messages=messages,
                    tools=None,
                    capabilities=ModelCapabilities(tool_calling=False),
                )
            except LLMCapabilityError as exc:
                assert "tool calling" in str(exc)
            else:
                raise AssertionError("expected LLMCapabilityError")


def test_phase4_provider_adapters_strip_historical_reasoning_when_capability_is_disabled():
    anthropic_request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[
            LLMMessage(
                role="assistant",
                reasoning=ReasoningContent(
                    details=[{"type": "thinking", "thinking": "plan", "signature": "sig_1"}],
                    metadata={"wire_format": "anthropic_messages"},
                ),
                content=[TextBlock("answer")],
            )
        ],
        capabilities=ModelCapabilities(reasoning=False),
    )
    responses_request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=[
            LLMMessage(
                role="assistant",
                reasoning=ReasoningContent(
                    details=[
                        {
                            "type": "reasoning",
                            "id": "rs_1",
                            "summary": [{"type": "summary_text", "text": "plan"}],
                        }
                    ],
                    metadata={"wire_format": "openai_responses"},
                ),
                content=[TextBlock("answer")],
            )
        ],
        capabilities=ModelCapabilities(reasoning=False),
    )

    assert anthropic_request.payload["messages"] == [
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "answer", "cache_control": {"type": "ephemeral"}}],
        }
    ]
    assert responses_request.payload["input"] == [
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "answer"}]}
    ]


def test_phase4_provider_adapters_reject_images_when_vision_capability_is_disabled():
    messages = [LLMMessage(role="user", content=[ImageBlock(source="url", uri="https://example.test/image.png")])]

    for builder in (
        build_anthropic_messages_request,
        build_openai_responses_request,
    ):
        try:
            builder(
                model_name="model-test",
                default_kwargs={},
                messages=messages,
                capabilities=ModelCapabilities(vision=False),
            )
        except LLMCapabilityError as exc:
            assert "image input" in str(exc)
        else:
            raise AssertionError("expected LLMCapabilityError")


def test_phase4_vision_capability_rejects_structured_image_messages():
    messages = [
        LLMMessage(
            role="user",
            content=[
                TextBlock("describe"),
                ImageBlock(source="url", uri="https://example.test/image.png"),
            ],
        )
    ]

    try:
        require_vision_capability(messages, ModelCapabilities(vision=False))
    except LLMCapabilityError as exc:
        assert "image input" in str(exc)
    else:
        raise AssertionError("expected LLMCapabilityError")

    require_vision_capability([LLMMessage(role="user", content=[TextBlock("hello")])], ModelCapabilities(vision=False))
