from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.context.builders.adaptive import COMPACT_SYSTEM_PROMPT, COMPACT_TASK_MESSAGE, AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


class CharCounter:
    def count(self, messages, tools=None, *, include_image_payload=True):
        return sum(len(llm_message_text(message)) for message in messages)


class RecordingLLM:
    def __init__(self):
        self.react_calls = []
        self.compact_calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        if messages and llm_message_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
            self.compact_calls.append(messages)
            yield StreamChunk(delta_type="text", text="<summary>short</summary>")
        else:
            self.react_calls.append(messages)
            yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
@pytest.mark.parametrize("budget, compact", [(0, False), (2000, True), (100000, False)])
async def test_tool_results_reach_summary_or_main_model_intact(budget, compact):
    history = HistoryStore()
    text = "full tool output " * 1000
    observation = ToolObservation(
        tool_call_id="call-1", tool_name="read_file", arguments={}, result=ToolResult(status="ok", text=text)
    )
    history.append_tool_observation(observation)
    history.append_message(LLMMessage(role="user", content=[TextBlock("next task " * 100)]))
    llm = RecordingLLM()
    graph = build_react_graph(
        SingleModelRouter(llm),
        ToolExecutor(LocalToolProvider()),
        llm_context=AdaptiveHistoryBuilder(token_budget=budget, token_counter=CharCounter(), compact_threshold=0.5),
        compact_context=AdaptiveHistoryBuilder(
            token_budget=0,
            token_counter=CharCounter(),
            system_prompt=COMPACT_SYSTEM_PROMPT,
            task_message=COMPACT_TASK_MESSAGE,
        ),
    )
    run = Run(id="tool-results", history=history)

    await GraphEngine(max_auto_steps=10).run(graph, run)

    expected = ["gate", "compact", "gate", "llm", "human"] if compact else ["gate", "llm", "human"]
    assert [step.node_id for step in run.state.steps] == expected
    assert len(llm.compact_calls) == int(compact)
    assert len(llm.react_calls) == 1
    target = llm.compact_calls[0] if compact else llm.react_calls[0]
    assert text in "\n".join(llm_message_text(message) for message in target)
    assert len(list(history.items(kind=HistoryItemKind.SUMMARY))) == int(compact)
    assert next(history.items(kind=HistoryItemKind.TOOL_RESULT)).content == observation
    event = next(event for event in run.state.steps[0].events if "target" in event.payload)
    assert set(event.payload) == {"target", "reason", "overflow_tokens"}
    assert event.payload["target"] == ("compact" if compact else "llm")
