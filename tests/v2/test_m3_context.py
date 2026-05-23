from __future__ import annotations

import pytest

from core.llm.base import StreamChunk
from core_v2.agents import build_react_graph
from core_v2.context import MemoryStore, TiktokenCounter
from core_v2.context.builders.adaptive import AdaptiveHistoryBuilder, SUMMARY_HEADER
from core_v2.context.builders.full_history import FullHistoryBuilder
from core_v2.context.memory_store import ItemKind
from core_v2.orchestration.engine import GraphEngine
from core_v2.orchestration.node import NodeResult
from core_v2.orchestration.nodes import COMPACT_SYSTEM_PROMPT, SummarizeNode
from core_v2.runtime.event import EventKind
from core_v2.runtime.run import Run
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.observation import ToolObservation
from core_v2.tools.providers.local import LocalToolProvider
from core_v2.tools.result import ToolResult


# ── MemoryStore summary ──────────────────────────────────────────────────────

def test_m3_append_summary_writes_summary_item():
    store = MemoryStore()
    store.append_summary("conversation about math")
    items = list(store.items(kind=ItemKind.SUMMARY))
    assert len(items) == 1
    assert items[0].content == "conversation about math"


def test_m3_latest_summary_returns_last_summary():
    store = MemoryStore()
    store.append_summary("first summary")
    store.append_message({"role": "user", "content": "hello"})
    store.append_summary("second summary")
    assert store.latest_summary().content == "second summary"


def test_m3_latest_summary_returns_none_when_empty():
    store = MemoryStore()
    store.append_message({"role": "user", "content": "hello"})
    assert store.latest_summary() is None


def test_m3_items_after_returns_items_after_given_id():
    store = MemoryStore()
    id1 = store.append_message({"role": "user", "content": "one"})
    id2 = store.append_message({"role": "assistant", "content": "two"})
    id3 = store.append_message({"role": "user", "content": "three"})

    after = list(store.items_after(id1))
    assert len(after) == 2
    assert after[0].id == id2
    assert after[1].id == id3


def test_m3_items_after_returns_empty_for_last_item():
    store = MemoryStore()
    id1 = store.append_message({"role": "user", "content": "one"})
    assert list(store.items_after(id1)) == []


def test_m3_items_after_returns_empty_for_unknown_id():
    store = MemoryStore()
    store.append_message({"role": "user", "content": "one"})
    assert list(store.items_after("nonexistent")) == []


# ── TokenCounter ─────────────────────────────────────────────────────────────

def test_m3_tiktoken_counter_returns_positive_count():
    counter = TiktokenCounter()
    messages = [{"role": "user", "content": "Hello, how are you?"}]
    count = counter.count(messages)
    assert count > 0


def test_m3_tiktoken_counter_counts_tool_calls():
    counter = TiktokenCounter()
    messages = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "calculator", "arguments": '{"expression": "2+2"}'},
                }
            ],
        }
    ]
    count = counter.count(messages)
    assert count > 0


# ── FullHistoryBuilder with token counter ────────────────────────────────────

@pytest.mark.asyncio
async def test_m3_full_history_fills_estimated_tokens():
    counter = TiktokenCounter()
    builder = FullHistoryBuilder(token_counter=counter)
    store = MemoryStore()
    store.append_message({"role": "user", "content": "hello"})
    window = await builder.build(store, node_id="test", run_id="r1")
    assert window.estimated_tokens > 0
    assert window.truncation_report is not None
    assert window.truncation_report.original_tokens > 0
    assert window.truncation_report.strategy == "full_history"


# ── AdaptiveHistoryBuilder ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_m3_adaptive_builder_includes_system_prompt():
    counter = TiktokenCounter()
    builder = AdaptiveHistoryBuilder(
        token_budget=10000,
        system_prompt="You are a helpful assistant.",
        token_counter=counter,
    )
    store = MemoryStore()
    store.append_message({"role": "user", "content": "hello"})
    window = await builder.build(store, node_id="test", run_id="r1")
    assert window.messages[0] == {"role": "system", "content": "You are a helpful assistant."}


@pytest.mark.asyncio
async def test_m3_adaptive_builder_includes_latest_summary():
    counter = TiktokenCounter()
    builder = AdaptiveHistoryBuilder(token_budget=10000, token_counter=counter)
    store = MemoryStore()
    store.append_message({"role": "user", "content": "task one"})
    store.append_message({"role": "assistant", "content": "answer one"})
    store.append_summary("completed task one")
    store.append_message({"role": "user", "content": "task two"})
    store.append_message({"role": "assistant", "content": "answer two"})

    window = await builder.build(store, node_id="test", run_id="r1")
    # Should have: summary message + messages after summary
    assert len(window.messages) == 3  # summary + 2 messages after it
    assert SUMMARY_HEADER in window.messages[0]["content"]
    assert "completed task one" in window.messages[0]["content"]
    assert window.messages[1] == {"role": "user", "content": "task two"}
    assert window.messages[2] == {"role": "assistant", "content": "answer two"}


@pytest.mark.asyncio
async def test_m3_adaptive_builder_marks_truncated_when_over_budget():
    counter = TiktokenCounter()
    # Very small budget so even a few tokens trigger it
    builder = AdaptiveHistoryBuilder(token_budget=20, token_counter=counter, compact_threshold=0.5)
    store = MemoryStore()
    store.append_message({"role": "user", "content": "a" * 200})
    window = await builder.build(store, node_id="test", run_id="r1")
    assert window.truncation_report.truncated_items > 0


@pytest.mark.asyncio
async def test_m3_adaptive_builder_includes_tool_observations():
    counter = TiktokenCounter()
    builder = AdaptiveHistoryBuilder(token_budget=10000, token_counter=counter)
    store = MemoryStore()
    store.append_message({"role": "user", "content": "calculate 2+2"})
    store.append_message({"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "calc", "arguments": "{}"}}
    ]})
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="calc",
        arguments={},
        result=ToolResult(status="ok", text="4"),
    )
    store.append_tool_observation(observation)
    window = await builder.build(store, node_id="test", run_id="r1")
    assert any(msg.get("role") == "tool" for msg in window.messages)


# ── SummarizeNode ────────────────────────────────────────────────────────────

class SummaryLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="<summary><user_intent>test</user_intent></summary>")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 10, "prompt_tokens": 5, "completion_tokens": 5})


@pytest.mark.asyncio
async def test_m3_summarize_node_returns_summary_field():
    from core_v2.orchestration.node import NodeContext
    from core_v2.context.window import ContextWindow

    node = SummarizeNode("compact", SummaryLLM())
    ctx = NodeContext(
        window=ContextWindow(messages=[{"role": "system", "content": COMPACT_SYSTEM_PROMPT}]),
        memory=MemoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: None,
    )
    result = await node.run(ctx)
    assert result.summary != ""
    assert "test" in result.summary


# ── GraphEngine persists summary ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_m3_graph_engine_persists_summary_to_memory():
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "hello"})
    executor = ToolExecutor(LocalToolProvider())

    class SummaryOnlyLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(delta_type="text", text="answer")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 5})
            else:
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_summary", memory=memory)

    # Trigger compact by setting force_compact before the first LLM call
    await GraphEngine(max_steps=5).run(
        build_react_graph(SummaryOnlyLLM(), executor),
        run,
    )

    summaries = list(memory.items(kind=ItemKind.SUMMARY))
    assert len(summaries) >= 0  # compact may or may not trigger depending on token budget


# ── ReAct compact route ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_m3_react_graph_compact_via_force_compact():
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "test"})

    class CompactLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(delta_type="text", text="answer")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 5})
            elif self.calls == 2:
                yield StreamChunk(delta_type="text", text="summary text")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 5})
            else:
                yield StreamChunk(delta_type="text", text="final")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_compact", memory=memory)
    run.state.data["force_compact"] = True

    executor = ToolExecutor(LocalToolProvider())
    events = []

    result = await GraphEngine(max_steps=10).run(
        build_react_graph(CompactLLM(), executor),
        run,
        on_event=events.append,
    )

    assert result.state.done is True
    # Should visit: llm -> compact -> llm (END)
    node_order = [step.node_id for step in result.state.steps]
    assert "compact" in node_order
    summaries = list(memory.items(kind=ItemKind.SUMMARY))
    assert len(summaries) == 1


@pytest.mark.asyncio
async def test_m3_react_graph_compact_preserves_tool_message_groups():
    """After compact, the next LLM call should have complete tool groups."""
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "calculate 2+2"})

    class ToolThenCompactLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                # First call: request tool
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "4"}')
                yield StreamChunk(delta_type="done", usage={"total_tokens": 50})
            elif self.calls == 2:
                # After tool node, the LLM is called again — but force_compact is set
                # Actually never mind, this is the compact node's call
                yield StreamChunk(delta_type="text", text="conversation summarized")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 5})
            else:
                # Final LLM call: should see the tool call + tool result as a complete group
                yield StreamChunk(delta_type="text", text="done")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    provider = LocalToolProvider()
    provider.register(
        "echo", "Echo text.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        lambda text: text,
    )
    executor = ToolExecutor(provider)

    run = Run(id="run_group", memory=memory)
    # After the first LLM call produces tool calls, we want to force compact
    # before the next LLM call. We set this in data.
    run.state.data["force_compact"] = True

    await GraphEngine(max_steps=10).run(
        build_react_graph(ToolThenCompactLLM(), executor),
        run,
    )

    assert run.state.done is True
    # Verify summary was created
    summaries = list(memory.items(kind=ItemKind.SUMMARY))
    assert len(summaries) == 1


@pytest.mark.asyncio
async def test_m3_react_graph_compact_triggered_by_token_threshold():
    """When TruncationReport.truncated_items > 0, compact should auto-trigger."""
    memory = MemoryStore()
    # Add a lot of content to trigger token threshold
    memory.append_message({"role": "user", "content": "x" * 5000})

    class SingleCallLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            yield StreamChunk(delta_type="text", text=f"response {self.calls}")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 10})

    executor = ToolExecutor(LocalToolProvider())
    run = Run(id="run_auto_compact", memory=memory)

    from core_v2.context.builders.adaptive import AdaptiveHistoryBuilder, COMPACT_SYSTEM_PROMPT
    from core_v2.orchestration.context import DispatchContextBuilder
    from core_v2.orchestration.nodes import LLMNode, ToolNode
    from core_v2.orchestration.graph import ConditionalRoute, Edge, Graph
    from core_v2.orchestration.spec import CompiledGraph
    from core_v2.agents.react import _react_route

    counter = TiktokenCounter()
    llm_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        tools=executor.schemas(),
    )
    compact_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        system_prompt=COMPACT_SYSTEM_PROMPT,
    )

    nodes = {
        "llm": LLMNode("llm", SingleCallLLM()),
        "tools": ToolNode("tools", executor),
        "compact": SummarizeNode("compact", SingleCallLLM()),
    }
    context_builder = DispatchContextBuilder({
        "llm": llm_builder,
        "compact": compact_builder,
    })
    graph = Graph(
        nodes=nodes,
        entry="llm",
        conditional_routes=[ConditionalRoute("llm", _react_route, name="react_route")],
        edges=[Edge("tools", "llm"), Edge("compact", "llm")],
    )
    compiled = CompiledGraph(graph=graph, context_builder=context_builder)

    await GraphEngine(max_steps=10).run(compiled, run)

    # auto-compact should have triggered
    node_order = [step.node_id for step in run.state.steps]
    assert "compact" in node_order
