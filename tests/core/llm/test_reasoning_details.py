from __future__ import annotations

from austere.core.llm.messages import ReasoningContent
from austere.core.llm.reasoning_details import reasoning_countable_texts


def test_anthropic_thinking_detail_counts_thinking_text_once():
    reasoning = ReasoningContent(
        text="chain of thought",
        details=[{"type": "thinking", "thinking": "chain of thought", "signature": "sig" * 200}],
        metadata={"wire_format": "anthropic_messages"},
    )

    assert reasoning_countable_texts(reasoning) == ["chain of thought"]


def test_anthropic_redacted_only_detail_counts_nothing():
    reasoning = ReasoningContent(
        details=[{"type": "redacted_thinking", "data": "blob" * 500, "signature": "sig" * 200}],
        metadata={"wire_format": "anthropic_messages"},
    )

    assert reasoning_countable_texts(reasoning) == []


def test_details_without_readable_text_fall_back_to_reasoning_text():
    reasoning = ReasoningContent(
        text="visible reasoning",
        details=[{"type": "reasoning.encrypted", "data": "blob" * 500, "format": "anthropic-claude-v1"}],
        metadata={"wire_format": "chat_completions"},
    )

    assert reasoning_countable_texts(reasoning) == ["visible reasoning"]


def test_chat_signed_detail_replaces_reasoning_text():
    # 带签名/结构化 format 的 details 走结构化回放:wire 只发 details,
    # reasoning.text 不上线,只计一份。
    reasoning = ReasoningContent(
        text="duplicated stream text",
        details=[
            {
                "type": "reasoning.text",
                "text": "duplicated stream text",
                "signature": "sig" * 200,
                "format": "anthropic-claude-v1",
                "index": 0,
                "id": "d1",
            }
        ],
        metadata={"wire_format": "chat_completions"},
    )

    assert reasoning_countable_texts(reasoning) == ["duplicated stream text"]


def test_chat_unsigned_details_ship_with_text_and_both_count():
    # chat 序列化器对不要求结构化回放的 details 会把 reasoning_content 与
    # reasoning_details 同时上 wire(契约见 test_chat_completions_reasoning),
    # 计数镜像双发。
    reasoning = ReasoningContent(
        text="chat hidden",
        details=[{"type": "summary", "text": "chat detail"}],
        metadata={"wire_format": "chat_completions"},
    )

    assert reasoning_countable_texts(reasoning) == ["chat hidden", "chat detail"]


def test_anthropic_wire_format_never_mirrors_chat_double_send():
    # 无签名 thinking + 非空 text 在 anthropic wire 上仍只发一份,
    # chat 双发镜像不得波及 anthropic 消息。
    reasoning = ReasoningContent(
        text="chain of thought",
        details=[{"type": "thinking", "thinking": "chain of thought"}],
        metadata={"wire_format": "anthropic_messages"},
    )

    assert reasoning_countable_texts(reasoning) == ["chain of thought"]


def test_raw_item_branch_requires_responses_wire_format():
    # "仅 raw item"的去重分支只对显式标注 openai_responses 的 reasoning 生效:
    # adapter 产出的消息必带 wire_format 戳,未标注形态只可能面向 chat 序列化
    # 器(它接受 None),按通用路径提取全部 details 文本。
    details = [
        {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "raw summary"}]},
        {"type": "reasoning.text", "text": "sibling text"},
    ]

    chat = ReasoningContent(details=list(details), metadata={"wire_format": "chat_completions"})
    responses = ReasoningContent(details=list(details), metadata={"wire_format": "openai_responses"})
    untagged = ReasoningContent(details=list(details))

    assert reasoning_countable_texts(chat) == ["raw summary", "sibling text"]
    assert reasoning_countable_texts(responses) == ["raw summary"]
    assert reasoning_countable_texts(untagged) == ["raw summary", "sibling text"]


def test_untagged_raw_item_with_text_counts_both():
    # 未标注 wire_format + 非空 text + 非结构化 details:chat 序列化器会双发
    # reasoning 与 reasoning_details,text 不能因 raw item 的存在被丢弃。
    reasoning = ReasoningContent(
        text="long hidden reasoning",
        details=[{"type": "reasoning", "id": "rs_1", "summary": [{"text": "short summary"}]}],
        metadata={},
    )

    assert reasoning_countable_texts(reasoning) == ["long hidden reasoning", "short summary"]


def test_chat_string_summary_detail_is_countable():
    reasoning = ReasoningContent(
        details=[{"type": "reasoning.summary", "summary": "a short summary"}],
        metadata={"wire_format": "chat_completions"},
    )

    assert reasoning_countable_texts(reasoning) == ["a short summary"]


def test_responses_raw_item_counts_nested_texts_and_skips_blobs():
    reasoning = ReasoningContent(
        details=[
            {
                "type": "reasoning",
                "id": "rs_1",
                "status": "completed",
                "encrypted_content": "x" * 10_000,
                "summary": [{"type": "summary_text", "text": "summary one"}],
                "content": [{"type": "reasoning_text", "text": "reasoning one"}],
            }
        ],
        metadata={"wire_format": "openai_responses"},
    )

    assert reasoning_countable_texts(reasoning) == ["summary one", "reasoning one"]


def test_responses_encrypted_only_raw_item_counts_nothing():
    reasoning = ReasoningContent(
        details=[{"type": "reasoning", "id": "rs_1", "encrypted_content": "x" * 10_000}],
        metadata={"wire_format": "openai_responses"},
    )

    assert reasoning_countable_texts(reasoning) == []


def test_responses_stream_prefers_raw_item_over_done_fragments():
    # 流式路径里同一段文本会以 `.done` 碎片和 raw item 两种形态并存;
    # `.done` 碎片不上 wire,不应再计一遍。
    reasoning = ReasoningContent(
        details=[
            {"type": "reasoning_summary_text.done", "text": "summary one"},
            {
                "type": "reasoning",
                "id": "rs_1",
                "summary": [{"type": "summary_text", "text": "summary one"}],
            },
        ],
        metadata={"wire_format": "openai_responses"},
    )

    assert reasoning_countable_texts(reasoning) == ["summary one"]


def test_responses_stream_done_fragments_count_without_raw_item():
    # 故意偏离「镜像 wire 份数」的一条:序列化器只发 type=="reasoning" 的 raw
    # item,这个形态下 wire 上一份都没有,这里却计一份。不是漏改——模型确实
    # 产出过这段推理,只是 provider 没回 output item(或流被打断),宁可保守
    # 高估也不把它计成 0。别按总则「修」成 []。
    reasoning = ReasoningContent(
        details=[{"type": "reasoning_summary_text.done", "text": "summary one"}],
        metadata={"wire_format": "openai_responses"},
    )

    assert reasoning_countable_texts(reasoning) == ["summary one"]


def test_text_only_reasoning_counts_text():
    reasoning = ReasoningContent(text="deepseek style reasoning", metadata={"wire_format": "chat_completions"})

    assert reasoning_countable_texts(reasoning) == ["deepseek style reasoning"]


def test_empty_reasoning_counts_nothing():
    assert reasoning_countable_texts(ReasoningContent()) == []


def test_non_dict_details_are_ignored():
    reasoning = ReasoningContent(text="fallback", details=["stray string", 42])

    assert reasoning_countable_texts(reasoning) == ["fallback"]
