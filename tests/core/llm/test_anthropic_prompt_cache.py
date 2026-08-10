from __future__ import annotations

from austere.core.llm.anthropic_messages import build_anthropic_messages_request
from austere.core.llm.messages import (
    LLMMessage,
    ReasoningContent,
    TextBlock,
)


def test_phase4_anthropic_request_adds_prompt_cache_breakpoints_by_default():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[
            LLMMessage(role="system", content=[TextBlock("You are helpful.")]),
            LLMMessage(role="user", content=[TextBlock("first")]),
            LLMMessage(role="assistant", content=[TextBlock("reply")]),
            LLMMessage(role="user", content=[TextBlock("second")]),
        ],
    )

    # system 断点缓存 tools+system;消息尾断点让多轮增量命中。
    assert request.payload["system"] == [
        {"type": "text", "text": "You are helpful.", "cache_control": {"type": "ephemeral"}}
    ]
    messages = request.payload["messages"]
    assert messages[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    # 只有消息尾一个断点,历史消息不打标记。
    assert all(
        "cache_control" not in block
        for message in messages[:-1]
        for block in message["content"]
    )
    assert "cache_control" not in request.payload
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_request_cache_control_false_disables_breakpoints():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"cache_control": False},
        messages=[
            LLMMessage(role="system", content=[TextBlock("You are helpful.")]),
            LLMMessage(role="user", content=[TextBlock("hello")]),
        ],
    )

    assert request.payload["system"] == "You are helpful."
    assert request.payload["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "hello"}]}
    ]
    assert "cache_control" not in request.payload
    assert request.ignored_kwargs == {}


def test_phase4_anthropic_request_cache_control_dict_overrides_ttl():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={"cache_control": {"type": "ephemeral", "ttl": "1h"}},
        messages=[
            LLMMessage(role="system", content=[TextBlock("You are helpful.")]),
            LLMMessage(role="user", content=[TextBlock("hello")]),
        ],
    )

    expected = {"type": "ephemeral", "ttl": "1h"}
    assert request.payload["system"] == [
        {"type": "text", "text": "You are helpful.", "cache_control": expected}
    ]
    assert request.payload["messages"][-1]["content"][-1]["cache_control"] == expected


def test_phase4_anthropic_prompt_cache_breakpoint_skips_thinking_blocks():
    request = build_anthropic_messages_request(
        model_name="claude-test",
        default_kwargs={},
        messages=[
            LLMMessage(role="user", content=[TextBlock("hello")]),
            LLMMessage(
                role="assistant",
                reasoning=ReasoningContent(
                    details=[{"type": "thinking", "thinking": "plan", "signature": "sig_1"}],
                    metadata={"wire_format": "anthropic_messages"},
                ),
            ),
        ],
    )

    messages = request.payload["messages"]
    # 尾消息只有 thinking block(不接受断点),断点回退到上一条消息的 text block。
    assert messages[-1]["content"] == [{"type": "thinking", "thinking": "plan", "signature": "sig_1"}]
    assert messages[0]["content"][-1] == {
        "type": "text",
        "text": "hello",
        "cache_control": {"type": "ephemeral"},
    }
