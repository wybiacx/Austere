from __future__ import annotations

import pytest

from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, AdaptiveHistoryBuilder
from austere.core.context.compaction import compact_trigger_tokens
from austere.core.context.history_store import HistoryStore
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult


class CharCounter:
    def count(self, messages, tools=None, *, include_image_payload=True):
        return sum(len(llm_message_text(message)) for message in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_task", [False, True])
@pytest.mark.parametrize("budget", [0, 1000, 100000])
async def test_long_tool_results_remain_complete_in_every_projection(with_task, budget):
    history = HistoryStore()
    texts = ["old result " * 1000, "recent result " * 1000]
    for index, text in enumerate(texts):
        history.append_tool_observation(
            ToolObservation(
                tool_call_id=f"call-{index}",
                tool_name="read_file",
                arguments={"file_path": f"file-{index}"},
                result=ToolResult(status="ok", text=text),
            )
        )
        history.append_message(LLMMessage(role="user", content=[TextBlock("continue " * 100)]))
    original_items = list(history.items())
    builder = AdaptiveHistoryBuilder(
        token_budget=budget,
        token_counter=CharCounter(),
        compact_threshold=0.5,
        task_message=COMPACT_TASK_MESSAGE if with_task else "",
    )

    window = await builder.build(history, node_id="compact" if with_task else "gate")

    projected = "\n".join(llm_message_text(message) for message in window.llm_messages)
    assert all(text in projected for text in texts)
    tools = [message for message in window.llm_messages if message.role == "tool"]
    assert [message.tool_result.tool_call_id for message in tools] == ["call-0", "call-1"]
    report = window.truncation_report
    assert report.original_tokens == report.final_tokens == window.estimated_tokens
    assert report.overflow_tokens == (
        max(window.estimated_tokens - compact_trigger_tokens(budget, 0.5), 0) if budget else 0
    )
    assert list(history.items()) == original_items


@pytest.mark.asyncio
@pytest.mark.parametrize("size, overflow", [(499, 0), (500, 0), (501, 1)])
async def test_overflow_uses_exact_trigger_boundary(size, overflow):
    history = HistoryStore()
    history.append_message(LLMMessage(role="user", content=[TextBlock("x" * size)]))
    builder = AdaptiveHistoryBuilder(token_budget=40_500, compact_threshold=0.5, token_counter=CharCounter())

    window = await builder.build(history, node_id="gate")

    assert window.estimated_tokens == size
    assert window.truncation_report.overflow_tokens == overflow
