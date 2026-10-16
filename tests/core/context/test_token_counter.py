from __future__ import annotations

import pytest

from austere.core.context.token_counter import IMAGE_CONTEXT_TOKEN_CAP, TiktokenCounter
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolResult,
    ReasoningContent,
    TextBlock,
)
from tests.helpers.llm_messages import llm_assistant, llm_user


def test_phase2_token_counter_counts_tool_result_content_once():
    counter = TiktokenCounter()
    content = [TextBlock("tool result text")]
    message = LLMMessage(
        role="tool",
        content=content,
        tool_result=LLMToolResult(tool_call_id="call_1", content=content),
    )

    assert counter.count([message]) == counter.count([LLMMessage(role="user", content=content)])


def test_m3_tiktoken_counter_returns_positive_count():
    counter = TiktokenCounter()
    messages = [llm_user("Hello, how are you?")]
    count = counter.count(messages)
    assert count > 0


@pytest.mark.parametrize("literal", ["<|endoftext|>", "<|fim_prefix|>", "<|fim_middle|>", "<|fim_suffix|>"])
def test_special_token_literals_in_web_answers_are_counted_as_plain_text(literal):
    counter = TiktokenCounter()
    text = f"The web page documents {literal}."
    message = LLMMessage(role="tool", tool_result=LLMToolResult(tool_call_id="web", content=[TextBlock(text)]))
    assert counter.count([message]) == len(counter._encoder.encode_ordinary(text))


def test_special_token_literals_are_plain_data_in_reasoning_and_tools():
    counter = TiktokenCounter()
    literal = "<|endoftext|>"
    message = llm_assistant(
        content=literal,
        tool_calls=[
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "read_file",
                    "arguments": '{"path":"<|fim_prefix|>"}',
                },
            }
        ],
    )
    message = LLMMessage(
        role="assistant",
        content=message.content,
        tool_calls=message.tool_calls,
        reasoning=ReasoningContent(text=literal),
    )
    tools = [{"name": "read_file", "description": literal}]
    assert counter.count([message], tools) > counter.count([LLMMessage(role="user", content=[TextBlock(literal)])])


def test_m3_tiktoken_counter_rejects_openai_shaped_dict():
    counter = TiktokenCounter()

    with pytest.raises(TypeError, match="expects LLMMessage"):
        counter.count([{"role": "user", "content": "hello"}])  # type: ignore[list-item]


def test_m3_tiktoken_counter_counts_tool_calls():
    counter = TiktokenCounter()
    messages = [
        llm_assistant(
            tool_calls=[
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "calculator", "arguments": '{"expression": "2+2"}'},
                }
            ]
        )
    ]
    count = counter.count(messages)
    assert count > 0


def test_m3_tiktoken_counter_counts_tool_schemas():
    counter = TiktokenCounter()
    messages = [llm_user("hello")]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "large_schema_tool",
                "description": "x" * 2000,
                "parameters": {
                    "type": "object",
                    "properties": {
                        "payload": {
                            "type": "string",
                            "description": "y" * 2000,
                        }
                    },
                    "required": ["payload"],
                },
            },
        }
    ]

    assert counter.count(messages, tools) > counter.count(messages)


def test_m3_tiktoken_counter_counts_base64_image_payload_size():
    counter = TiktokenCounter()
    small = [LLMMessage(role="user", content=[ImageBlock(source="base64", data="a" * 16, mime_type="image/png")])]
    large = [LLMMessage(role="user", content=[ImageBlock(source="base64", data="a" * 4096, mime_type="image/png")])]

    assert counter.count(large) > counter.count(small)


def test_m3_tiktoken_counter_caps_image_context_cost_for_large_images():
    counter = TiktokenCounter()
    block = ImageBlock(source="base64", data="a" * 40_000, mime_type="image/png")
    messages = [LLMMessage(role="user", content=[block])]

    context_cost = counter.count(messages, include_image_payload=False)

    assert counter.count(messages, include_image_payload=True) > context_cost
    assert IMAGE_CONTEXT_TOKEN_CAP <= context_cost <= IMAGE_CONTEXT_TOKEN_CAP + 100


def test_m3_tiktoken_counter_does_not_inflate_small_image_context_cost():
    counter = TiktokenCounter()
    messages = [LLMMessage(role="user", content=[ImageBlock(source="base64", data="a" * 1024, mime_type="image/png")])]

    assert counter.count(messages, include_image_payload=False) < IMAGE_CONTEXT_TOKEN_CAP


def _assistant_with_reasoning(reasoning: ReasoningContent) -> LLMMessage:
    return LLMMessage(role="assistant", content=[TextBlock("final answer")], reasoning=reasoning)


def test_reasoning_thinking_is_counted_once_not_twice():
    counter = TiktokenCounter()
    thinking = "step by step reasoning " * 50
    duplicated = _assistant_with_reasoning(
        ReasoningContent(
            text=thinking,
            details=[{"type": "thinking", "thinking": thinking, "signature": "sig" * 300}],
        )
    )
    text_only = _assistant_with_reasoning(ReasoningContent(text=thinking))

    assert counter.count([duplicated]) == counter.count([text_only])


def test_reasoning_opaque_blobs_do_not_inflate_count():
    counter = TiktokenCounter()

    def message(blob_size: int) -> LLMMessage:
        return _assistant_with_reasoning(
            ReasoningContent(
                details=[
                    {
                        "type": "reasoning",
                        "id": "rs_1",
                        "encrypted_content": "x" * blob_size,
                        "summary": [{"type": "summary_text", "text": "short summary"}],
                    }
                ],
            )
        )

    without_reasoning = LLMMessage(role="assistant", content=[TextBlock("final answer")])

    assert counter.count([message(100)]) == counter.count([message(100_000)])
    assert counter.count([message(100)]) > counter.count([without_reasoning])


def test_signed_reasoning_details_replace_text():
    # 带签名的 details 走结构化回放,wire 不再发 reasoning.text,只计 details 一份。
    counter = TiktokenCounter()
    with_stale_text = _assistant_with_reasoning(
        ReasoningContent(
            text="a very long duplicated reasoning transcript " * 40,
            details=[{"type": "reasoning.text", "text": "tiny", "signature": "sig"}],
        )
    )
    details_text_only = _assistant_with_reasoning(ReasoningContent(text="tiny"))

    assert counter.count([with_stale_text]) == counter.count([details_text_only])


def test_chat_unsigned_double_send_counts_text_and_details():
    # chat 序列化器对非结构化回放 details 双发 reasoning.text + details,
    # 计数应恰为两份之和(以不带 reasoning 的同内容消息为基线)。
    counter = TiktokenCounter()
    metadata = {"wire_format": "chat_completions"}
    base = LLMMessage(role="assistant", content=[TextBlock("final answer")])
    text_only = _assistant_with_reasoning(ReasoningContent(text="chat hidden", metadata=dict(metadata)))
    details_only = _assistant_with_reasoning(
        ReasoningContent(details=[{"type": "summary", "text": "chat detail"}], metadata=dict(metadata))
    )
    both = _assistant_with_reasoning(
        ReasoningContent(
            text="chat hidden",
            details=[{"type": "summary", "text": "chat detail"}],
            metadata=dict(metadata),
        )
    )

    assert counter.count([both]) == counter.count([text_only]) + counter.count([details_only]) - counter.count([base])


def test_reasoning_text_fallback_when_details_opaque_only():
    counter = TiktokenCounter()
    fallback = _assistant_with_reasoning(
        ReasoningContent(
            text="visible reasoning",
            details=[{"type": "reasoning.encrypted", "data": "blob" * 500}],
        )
    )
    text_only = _assistant_with_reasoning(ReasoningContent(text="visible reasoning"))

    assert counter.count([fallback]) == counter.count([text_only])


def test_m3_tiktoken_counter_accumulates_image_context_cost_per_image():
    counter = TiktokenCounter()
    block = ImageBlock(
        source="artifact",
        artifact_id="art_1",
        mime_type="image/png",
        metadata={"size_bytes": 1024 * 1024},
    )
    messages = [LLMMessage(role="user", content=[block, block, block])]

    assert counter.count(messages, include_image_payload=False) >= 3 * IMAGE_CONTEXT_TOKEN_CAP


class _SpyEncoder:
    def __init__(self, encoder):
        self._encoder = encoder
        self.encoded: list[str] = []

    def encode_ordinary(self, text: str):
        self.encoded.append(text)
        return self._encoder.encode_ordinary(text)


def _spied_counter() -> tuple[TiktokenCounter, _SpyEncoder]:
    counter = TiktokenCounter()
    spy = _SpyEncoder(counter._encoder)
    counter._encoder = spy
    return counter, spy


def _mixed_window() -> tuple[list[LLMMessage], list[dict]]:
    image = ImageBlock(source="artifact", artifact_id="art_1", mime_type="image/png", metadata={"size_bytes": 4096})
    assistant = llm_assistant(
        content="calling a tool",
        tool_calls=[{"id": "call_1", "type": "function", "function": {"name": "read", "arguments": '{"p": "a"}'}}],
    )
    messages = [
        llm_user("系统提示与用户问题"),
        LLMMessage(
            role="assistant",
            content=assistant.content,
            tool_calls=assistant.tool_calls,
            reasoning=ReasoningContent(text="thinking it over"),
        ),
        LLMMessage(role="tool", tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("file body")])),
        LLMMessage(role="user", content=[TextBlock("see image"), image]),
    ]
    return messages, [{"name": "read", "description": "read a file"}]


@pytest.mark.parametrize("include_image_payload", [True, False])
def test_cached_counts_match_a_fresh_counter(include_image_payload):
    counter = TiktokenCounter()
    messages, tools = _mixed_window()
    expected = TiktokenCounter().count(messages, tools, include_image_payload=include_image_payload)

    first = counter.count(messages, tools, include_image_payload=include_image_payload)
    second = counter.count(messages, tools, include_image_payload=include_image_payload)

    assert first == second == expected


def test_repeated_window_is_not_re_encoded():
    counter, spy = _spied_counter()
    messages, tools = _mixed_window()
    counter.count(messages, tools)
    spy.encoded.clear()

    counter.count(messages, tools)

    assert spy.encoded == []


def test_appended_message_encodes_only_new_text():
    counter, spy = _spied_counter()
    messages, tools = _mixed_window()
    counter.count(messages, tools)
    spy.encoded.clear()

    counter.count([*messages, llm_user("a brand new question")], tools)

    assert spy.encoded == ["a brand new question"]


def test_cache_keeps_only_the_latest_window_texts():
    counter, spy = _spied_counter()
    counter.count([llm_user("old turn")])
    counter.count([llm_user("compacted summary")])
    counter.count([llm_user("compacted summary")])
    spy.encoded.clear()

    counter.count([llm_user("old turn")])

    assert spy.encoded == ["old turn"]
