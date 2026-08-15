from __future__ import annotations

from austere.core.llm.chat_completions_compatible import (
    _openai_messages,
)
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    ReasoningContent,
    TextBlock,
)


def test_phase4_chat_completions_strips_neutral_history_reasoning_when_capability_is_disabled():
    messages = _openai_messages(
        [
            LLMMessage(
                role="assistant",
                content=[TextBlock("answer")],
                reasoning=ReasoningContent(
                    text="hidden",
                    details=[{"type": "summary", "text": "hidden details"}],
                    metadata={
                        "wire_format": "chat_completions",
                        "wire_reasoning_field": "reasoning_content",
                    },
                ),
            )
        ],
        include_reasoning=False,
    )

    assert messages == [{"role": "assistant", "content": "answer"}]


def test_phase4_chat_completions_strips_history_reasoning_when_capability_is_disabled():
    message = LLMMessage(
        role="assistant",
        content=[TextBlock("answer")],
        reasoning=ReasoningContent(
            text="hidden openai",
            details=[{"type": "summary", "text": "hidden details"}],
            metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning",
            },
        ),
    )

    messages = _openai_messages([message], include_reasoning=False)

    assert messages == [{"role": "assistant", "content": "answer"}]


def test_phase4_chat_completions_does_not_serialize_cross_provider_reasoning_details():
    messages = _openai_messages(
        [
            LLMMessage(
                role="assistant",
                content=[TextBlock("anthropic answer")],
                reasoning=ReasoningContent(
                    text="anthropic thinking",
                    details=[{"type": "thinking", "thinking": "plan", "signature": "sig_1"}],
                    metadata={"wire_format": "anthropic_messages"},
                ),
            ),
            LLMMessage(
                role="assistant",
                content=[TextBlock("responses answer")],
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
            ),
            LLMMessage(
                role="assistant",
                content=[TextBlock("chat answer")],
                reasoning=ReasoningContent(
                    text="chat hidden",
                    details=[{"type": "summary", "text": "chat detail"}],
                    metadata={
                        "wire_format": "chat_completions",
                        "wire_reasoning_field": "reasoning_content",
                    },
                ),
            ),
        ]
    )

    assert messages == [
        {"role": "assistant", "content": "anthropic answer"},
        {"role": "assistant", "content": "responses answer"},
        {
            "role": "assistant",
            "content": "chat answer",
            "reasoning_content": "chat hidden",
            "reasoning_details": [{"type": "summary", "text": "chat detail"}],
        },
    ]


def test_phase4_chat_completions_serializes_signed_reasoning_details_without_plain_reasoning():
    messages = _openai_messages(
        [
            LLMMessage(
                role="assistant",
                content=[],
                reasoning=ReasoningContent(
                    text="I'm checking the repository.",
                    details=[
                        {
                            "type": "reasoning.text",
                            "format": "anthropic-claude-v1",
                            "index": 0,
                            "text": "I",
                        },
                        {
                            "type": "reasoning.text",
                            "format": "anthropic-claude-v1",
                            "index": 0,
                            "text": "'m checking the repository.",
                        },
                        {
                            "type": "reasoning.text",
                            "format": "anthropic-claude-v1",
                            "index": 0,
                            "signature": "sig_1",
                        },
                    ],
                    metadata={
                        "wire_format": "chat_completions",
                        "wire_reasoning_field": "reasoning",
                    },
                ),
                tool_calls=[
                    LLMToolCall(
                        id="call_1",
                        name="git_status",
                        arguments={},
                        raw={
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "git_status", "arguments": "{}"},
                        },
                    )
                ],
            )
        ]
    )

    assert messages == [
        {
            "role": "assistant",
            "content": None,
            "reasoning_details": [
                {
                    "type": "reasoning.text",
                    "format": "anthropic-claude-v1",
                    "index": 0,
                    "text": "I'm checking the repository.",
                    "signature": "sig_1",
                }
            ],
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "git_status", "arguments": "{}"},
                }
            ],
        }
    ]
