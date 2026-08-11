from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import (
    serialize_llm_message_to_openai_chat,
    tool_observation_to_llm_message,
)
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.local_tool_provider import _provider


class FakeStreamingLLM:
    def __init__(self):
        self.calls = 0
        self.tools_seen = []

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        self.tools_seen.append(tools)
        if self.calls == 1:
            yield StreamChunk(
                delta_type="reasoning",
                text="need tool",
                reasoning_metadata={
                    "wire_format": "chat_completions",
                    "wire_reasoning_field": "reasoning",
                },
            )
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "hello"}')
            yield StreamChunk(delta_type="done", usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5})
            return
        assert messages[-1].role == "tool"
        assert messages[-1].tool_result.tool_call_id == "call_1"
        assert llm_text(messages[-1]) == "hello"
        yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 6, "completion_tokens": 1, "total_tokens": 7})


@pytest.mark.asyncio
async def test_m0_react_graph_runs_llm_tool_loop():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "say hello with a tool"}))
    run = Run(id="run_1", history=history)
    executor = ToolExecutor(_provider())
    llm = FakeStreamingLLM()
    graph = build_react_graph(SingleModelRouter(llm), executor)
    events = []

    result = await GraphEngine(max_auto_steps=10).run(graph, run, on_event=events.append)

    assert result.state.done is False
    assert result.state.current_node == "human"
    assert is_awaiting_human(result.state) is True
    assert llm.tools_seen[0][0].name == "echo"
    assert llm.tools_seen[0][0].name == "echo"
    assert [step.node_id for step in result.state.steps] == ["gate", "llm", "tools", "gate", "llm", "human"]
    assert result.state.pending_tool_calls == []
    first_llm = result.state.steps[1]
    tool_step = result.state.steps[2]
    final_llm = result.state.steps[4]
    assert first_llm.output.tool_calls[0].name == "echo"
    assert first_llm.output.tool_calls[0].id == "call_1"
    assert first_llm.output.tool_calls[0].arguments == '{"text": "hello"}'
    observation = tool_step.output.tool_observations[0]
    assert observation.result.status == "ok"
    assert serialize_llm_message_to_openai_chat(tool_observation_to_llm_message(observation)) == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "hello",
    }
    assert final_llm.output.text == "done"
    items = list(history.items())
    assert items[-2].kind == HistoryItemKind.TOOL_RESULT
    assert items[-2].content.result.text == "hello"
    assert items[-1].kind == HistoryItemKind.MESSAGE
    assert llm_text(items[-1].content) == "done"
    assert EventKind.TOOL_CALL_COMPLETED in {event.kind for event in events}
    assert EventKind.TEXT_DELTA in {event.kind for event in events}
    assert EventKind.RUN_PAUSED in {event.kind for event in events}


class EmptyThenAnswerLLM:
    """Returns reasoning-only replies (no content, no tool call) for the first
    `empties` calls, then a real text answer — reproducing the reasoning-model
    degenerate turn where the whole answer lands in the thinking channel."""

    def __init__(self, empties: int = 1):
        self.calls = 0
        self.empties = empties

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls <= self.empties:
            yield StreamChunk(
                delta_type="reasoning",
                text="thinking with no answer",
                reasoning_metadata={
                    "wire_format": "chat_completions",
                    "wire_reasoning_field": "reasoning",
                },
            )
            yield StreamChunk(delta_type="done", usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
            return
        yield StreamChunk(delta_type="text", text="recovered answer")
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3})


def test_llm_route_retries_empty_reply_then_pauses():
    from austere.core.agents.react import (
        _EMPTY_REPLY_RETRIES_KEY,
        _MAX_EMPTY_REPLY_RETRIES,
        _llm_route,
    )
    from austere.core.orchestration.node import NodeResult
    from austere.core.tools.contracts.call import ToolCall

    run = Run(id="run_empty_route", history=HistoryStore())

    # Empty reply (no text, no tool call) loops back through gate, bounded.
    for i in range(_MAX_EMPTY_REPLY_RETRIES):
        assert _llm_route(run, "llm", NodeResult(output_text="")) == "gate"
        assert run.state.data[_EMPTY_REPLY_RETRIES_KEY] == i + 1
    # Cap reached: give up and pause; counter clears.
    assert _llm_route(run, "llm", NodeResult(output_text="")) == "human"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data

    # A normal reply routes to human and clears any leftover counter.
    run.state.data[_EMPTY_REPLY_RETRIES_KEY] = 1
    assert _llm_route(run, "llm", NodeResult(output_text="answer")) == "human"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data

    # Whitespace-only text is still degenerate.
    assert _llm_route(run, "llm", NodeResult(output_text="  \n ")) == "gate"
    run.state.data.pop(_EMPTY_REPLY_RETRIES_KEY, None)

    # Pending tool calls always route to tools and clear the counter.
    run.state.data[_EMPTY_REPLY_RETRIES_KEY] = 1
    run.state.pending_tool_calls = [ToolCall(id="c1", name="echo", arguments="{}")]
    assert _llm_route(run, "llm", NodeResult(output_text="")) == "tools"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data

    # A stopped turn (user stop / stream interrupt) is not treated as degenerate.
    run.state.pending_tool_calls = []
    assert _llm_route(run, "llm", NodeResult(output_text="", stop=True)) == "human"
    assert _EMPTY_REPLY_RETRIES_KEY not in run.state.data


@pytest.mark.asyncio
async def test_react_graph_retries_empty_reply_and_recovers():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "analyze"}))
    run = Run(id="run_empty_recover", history=history)
    executor = ToolExecutor(_provider())
    llm = EmptyThenAnswerLLM(empties=1)
    graph = build_react_graph(SingleModelRouter(llm), executor)

    result = await GraphEngine(max_auto_steps=20).run(graph, run)

    assert llm.calls == 2  # one empty reply, one recovered answer
    # Empty reply loops back through gate instead of pausing on a blank turn.
    assert [step.node_id for step in result.state.steps] == ["gate", "llm", "gate", "llm", "human"]
    assert result.state.current_node == "human"
    # No blank assistant message was recorded; only the recovered answer lands.
    messages = [item for item in history.items() if item.kind == HistoryItemKind.MESSAGE]
    assert llm_text(messages[-1].content) == "recovered answer"
    assert sum(1 for m in messages if m.content.role == "assistant") == 1


@pytest.mark.asyncio
async def test_react_graph_gives_up_after_persistent_empty_replies():
    from austere.core.agents.react import _MAX_EMPTY_REPLY_RETRIES

    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "analyze"}))
    run = Run(id="run_empty_forever", history=history)
    executor = ToolExecutor(_provider())
    llm = EmptyThenAnswerLLM(empties=99)  # never produces content
    graph = build_react_graph(SingleModelRouter(llm), executor)

    result = await GraphEngine(max_auto_steps=20).run(graph, run)

    # Initial call + capped retries, then pause — a bounded loop, not a spin.
    assert llm.calls == _MAX_EMPTY_REPLY_RETRIES + 1
    assert result.state.current_node == "human"
    assert is_awaiting_human(result.state) is True


def test_react_graph_threads_retry_delays_into_llm_and_compact_nodes():
    from austere.core.agents import build_manual_compact_graph

    executor = ToolExecutor(_provider())
    graph = build_react_graph(
        SingleModelRouter(FakeStreamingLLM()), executor, retry_delays=(2.0, 4.0)
    )
    assert graph.graph.nodes["llm"].retry_delays == (2.0, 4.0)
    assert graph.graph.nodes["compact"].retry_delays == (2.0, 4.0)

    compact = build_manual_compact_graph(
        SingleModelRouter(FakeStreamingLLM()), retry_delays=(2.0, 4.0)
    )
    assert compact.graph.nodes["compact"].retry_delays == (2.0, 4.0)
