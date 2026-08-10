from __future__ import annotations

from austere.core.context.token_counter import TiktokenCounter
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolResult,
    TextBlock,
)


def test_phase2_token_counter_counts_tool_result_content_once():
    counter = TiktokenCounter()
    content = [TextBlock("tool result text")]
    message = LLMMessage(
        role="tool",
        content=content,
        tool_result=LLMToolResult(tool_call_id="call_1", content=content),
    )

    assert counter.count([message]) == counter.count([LLMMessage(role="user", content=content)])
