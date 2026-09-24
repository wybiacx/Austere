from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.artifacts import Artifact
from austere.core.context import COMPACTION_NOTICE, HistoryStore, TiktokenCounter, runtime_reminder_message
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, SUMMARY_HEADER, AdaptiveHistoryBuilder
from austere.core.context.calibration import CalibrationAnchor
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.nodes import COMPACT_SYSTEM_PROMPT
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text, llm_user


@pytest.mark.asyncio
async def test_m3_graph_engine_persists_summary_to_memory():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    executor = ToolExecutor(LocalToolProvider())

    class SummaryOnlyLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
            else:
                yield StreamChunk(delta_type="text", text="answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_summary", history=history)
    run.state.data["force_compact"] = True

    events = []
    await GraphEngine(max_auto_steps=5).run(
        build_react_graph(SingleModelRouter(SummaryOnlyLLM()), executor),
        run,
        on_event=events.append,
    )

    summaries = list(history.items(kind=HistoryItemKind.SUMMARY))
    assert len(summaries) == 1
    assert summaries[0].content == "summarized"
    compact_events = [event for event in events if event.node_id == "compact"]
    assert [event.kind for event in compact_events] == [EventKind.NODE_STARTED, EventKind.NODE_COMPLETED]
    assert "summarized" not in "\n".join(str(event.payload) for event in compact_events)


@pytest.mark.asyncio
async def test_m3_react_graph_compact_via_force_compact():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "test"}))

    class CompactLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>forced</summary>")
            else:
                self.modes.append("llm")
                yield StreamChunk(delta_type="text", text="final")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_compact", history=history)
    run.state.data["force_compact"] = True

    executor = ToolExecutor(LocalToolProvider())
    events = []

    llm = CompactLLM()
    result = await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
        on_event=events.append,
    )

    assert result.state.done is False
    assert result.state.current_node == "human"
    assert is_awaiting_human(result.state) is True
    assert [step.node_id for step in result.state.steps] == ["gate", "compact", "gate", "llm", "human"]
    assert llm.modes == ["compact", "llm"]
    summaries = list(history.items(kind=HistoryItemKind.SUMMARY))
    assert len(summaries) == 1


@pytest.mark.asyncio
async def test_m3_react_graph_runs_tools_before_compact_when_force_set_by_tool():
    """Tool observations should complete before the next gate can compact."""
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "calculate 2+2"}))

    class ToolThenCompactLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                transcript = llm_text(messages[-1])
                assert "[assistant -> echo]" in transcript
                assert "[tool echo: ok] 4" in transcript
                yield StreamChunk(delta_type="text", text="<summary>tool result captured</summary>")
            elif "compact" not in self.modes:
                self.modes.append("llm_tool")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "4"}')
            else:
                self.modes.append("llm_final")
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_group", history=history)
    provider = LocalToolProvider()

    def echo(text):
        run.state.data["force_compact"] = True
        return text

    provider.register(
        "echo",
        "Echo text.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        echo,
    )
    executor = ToolExecutor(provider)

    llm = ToolThenCompactLLM()

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
    )

    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert [step.node_id for step in run.state.steps] == [
        "gate",
        "llm",
        "tools",
        "gate",
        "compact",
        "gate",
        "llm",
        "human",
    ]
    assert llm.modes == ["llm_tool", "compact", "llm_final"]
    summaries = list(history.items(kind=HistoryItemKind.SUMMARY))
    assert len(summaries) == 1


@pytest.mark.asyncio
async def test_m3_react_graph_compact_triggered_by_token_threshold():
    """When TruncationReport.overflow_tokens > 0, compact should auto-trigger."""
    history = HistoryStore()
    # Add a lot of content to trigger token threshold
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))

    class SingleCallLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None, **kwargs):
            self.calls += 1
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
            else:
                yield StreamChunk(delta_type="text", text=f"response {self.calls}")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 10})

    executor = ToolExecutor(LocalToolProvider())
    run = Run(id="run_auto_compact", history=history)

    counter = TiktokenCounter()
    llm_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        tools=executor.llm_tools(),
    )
    compact_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        system_prompt=COMPACT_SYSTEM_PROMPT,
        task_message=COMPACT_TASK_MESSAGE,
    )

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(SingleCallLLM()),
            executor,
            llm_context=llm_builder,
            compact_context=compact_builder,
        ),
        run,
    )

    node_order = [step.node_id for step in run.state.steps]
    assert "compact" in node_order


def _anchored_react_run(anchor: CalibrationAnchor):
    # 本地约 120 tokens 的历史:低于名义线(500×0.3=150),但高于 2× 锚换算后
    # 的本地口径线(75)。
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "word " * 120}))

    class CompactAwareLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
            else:
                yield StreamChunk(delta_type="text", text="final answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 10})

    executor = ToolExecutor(LocalToolProvider())
    counter = TiktokenCounter()
    llm_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        tools=executor.llm_tools(),
        anchor_provider=lambda: anchor,
    )
    compact_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=counter,
        compact_threshold=0.3,
        system_prompt=COMPACT_SYSTEM_PROMPT,
        task_message=COMPACT_TASK_MESSAGE,
    )
    graph = build_react_graph(
        SingleModelRouter(CompactAwareLLM()),
        executor,
        llm_context=llm_builder,
        compact_context=compact_builder,
    )
    return graph, Run(id="run_anchored", history=history)


@pytest.mark.asyncio
async def test_react_graph_compacts_when_anchor_reports_double_cost():
    # provider 实测 2× 本地估算(claude 类 tokenizer):本地未过名义线也应
    # 提前 compact,否则真实 context 会先撞穿 provider 上限。
    graph, run = _anchored_react_run(CalibrationAnchor(usage_tokens=200, local_tokens=100))

    await GraphEngine(max_auto_steps=10).run(graph, run)

    assert "compact" in [step.node_id for step in run.state.steps]


@pytest.mark.asyncio
async def test_react_graph_does_not_compact_when_anchor_matches_local():
    graph, run = _anchored_react_run(CalibrationAnchor(usage_tokens=100, local_tokens=100))

    await GraphEngine(max_auto_steps=10).run(graph, run)

    assert "compact" not in [step.node_id for step in run.state.steps]


@pytest.mark.asyncio
async def test_react_graph_does_not_compact_over_reasoning_blobs():
    # reasoning-heavy 历史的容量口径:加密 blob 不按文本计,不应假触发 compact。
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "hi"}))
    history.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": "previous answer",
                "reasoning_details": [
                    {
                        "type": "reasoning",
                        "id": "rs_1",
                        "encrypted_content": "x" * 50_000,
                        "summary": [{"type": "summary_text", "text": "short summary"}],
                    }
                ],
            }
        )
    )

    class FinalAnswerLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            yield StreamChunk(delta_type="text", text="final answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 10})

    executor = ToolExecutor(LocalToolProvider())
    run = Run(id="run_reasoning_no_compact", history=history)
    llm_builder = AdaptiveHistoryBuilder(
        token_budget=500,
        token_counter=TiktokenCounter(),
        compact_threshold=0.3,
        tools=executor.llm_tools(),
    )

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(FinalAnswerLLM()),
            executor,
            llm_context=llm_builder,
        ),
        run,
    )

    node_order = [step.node_id for step in run.state.steps]
    assert "compact" not in node_order
    assert is_awaiting_human(run.state) is True


@pytest.mark.asyncio
async def test_m3_gate_compacts_before_oversized_context_reaches_llm():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))

    class RejectOversizedLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return

            self.modes.append("llm")
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if "x" * 1000 in text:
                raise RuntimeError("provider rejected oversized context")
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    counter = TiktokenCounter()
    llm = RejectOversizedLLM()
    run = Run(id="run_gate_precompact", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                # Post-compact context = summary + the engine's compaction
                # notice; the budget leaves the pair under the threshold so
                # this exercises the normal compact-once-then-proceed path.
                # The gate's no-progress guard (a budget too small for even
                # that pair) has its own regression test below.
                token_budget=300,
                compact_threshold=0.5,
                token_counter=counter,
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=counter,
            ),
        ),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "compact", "gate", "llm", "human"]
    assert llm.modes == ["compact", "llm"]
    assert run.state.steps[0].inputs.truncation_report.overflow_tokens > 0


@pytest.mark.asyncio
async def test_m3_gate_stops_compacting_when_summary_cannot_shrink_below_threshold():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 2000}))

    class CountingLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
            else:
                self.modes.append("llm")
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    llm = CountingLLM()
    run = Run(id="run_gate_no_progress", history=history)

    # The budget is so small that even "summary + compaction notice" stays
    # over the threshold. Without the gate's no-progress guard this would
    # loop gate -> compact (a real LLM call each time) until max_auto_steps.
    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                token_budget=40,
                compact_threshold=0.5,
                token_counter=TiktokenCounter(),
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=TiktokenCounter(),
            ),
        ),
        run,
    )

    # Exactly one compact attempt, then the gate hands the still-over context
    # to the LLM instead of retrying.
    assert llm.modes == ["compact", "llm"]
    assert [step.node_id for step in run.state.steps] == ["gate", "compact", "gate", "llm", "human"]


@pytest.mark.asyncio
async def test_m3_gate_compacts_after_abandoned_compact_route():
    # The gate routed to compact but the compaction never ran (max_auto_steps
    # hit right after the gate) and a new user turn abandoned the position.
    # The no-progress flag records completion (a summary landing), not the
    # gate's routing intent, so the next pass must compact instead of
    # misreading the abandoned route as "just compacted" and shipping the
    # oversized context to the provider.
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))

    class SummaryThenTextLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
            else:
                self.modes.append("llm")
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    llm = SummaryThenTextLLM()
    run = Run(id="run_gate_abandoned", history=history)

    def build_graph():
        return build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                token_budget=300,
                compact_threshold=0.5,
                token_counter=TiktokenCounter(),
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=TiktokenCounter(),
            ),
        )

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await GraphEngine(max_auto_steps=1).run(build_graph(), run)
    assert run.state.current_node == "compact"
    assert llm.modes == []

    # A new user message abandons the paused position (begin_turn resets the
    # entry node); the fresh pass must still run the compaction.
    run.state.current_node = None
    run.state.done = False
    await GraphEngine(max_auto_steps=10).run(build_graph(), run)

    assert llm.modes == ["compact", "llm"]


@pytest.mark.asyncio
async def test_m3_gate_does_not_compact_current_turn_image_payload_before_llm():
    history = HistoryStore()
    run = Run(id="run_current_image", history=history)
    image_bytes = b"x" * 600_000
    artifact = run.artifacts.put(
        Artifact(
            name="large.png",
            kind="image",
            mime_type="image/png",
            content=image_bytes,
            metadata={"size_bytes": len(image_bytes)},
        )
    )
    history.append_message(
        LLMMessage(
            role="user",
            content=[
                TextBlock("describe this image"),
                ImageBlock(
                    source="artifact",
                    artifact_id=artifact.id,
                    mime_type=artifact.mime_type,
                    metadata={"size_bytes": len(image_bytes)},
                ),
            ],
        )
    )

    class CaptureImageLLM:
        def __init__(self):
            self.modes = []
            self.messages = []

        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>image ref only</summary>")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return

            self.modes.append("llm")
            self.messages = list(messages)
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    executor = ToolExecutor(LocalToolProvider())
    llm = CaptureImageLLM()

    await GraphEngine(max_auto_steps=5).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                # The capped context estimate (~IMAGE_CONTEXT_TOKEN_CAP per image)
                # must fit; the uncapped payload estimate (~200k) must not.
                token_budget=10_000,
                compact_threshold=0.9,
                token_counter=TiktokenCounter(),
                tools=executor.llm_tools(),
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10_000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=TiktokenCounter(),
            ),
        ),
        run,
    )

    image_blocks = [block for message in llm.messages for block in message.content if isinstance(block, ImageBlock)]
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "human"]
    assert llm.modes == ["llm"]
    assert image_blocks
    assert image_blocks[0].source == "base64"


@pytest.mark.asyncio
async def test_m3_gate_compacts_before_large_tool_schema_reaches_llm():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "history chunk " * 200}))

    class RejectToolSchemaLLM:
        def __init__(self):
            self.modes = []

        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                self.modes.append("compact")
                yield StreamChunk(delta_type="text", text="<summary>short</summary>")
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return

            self.modes.append("llm")
            text = "\n".join(str(llm_text(message) or "") for message in messages)
            if "history chunk" in text:
                raise RuntimeError("provider received uncompacted history")
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    provider = LocalToolProvider()
    provider.register(
        "large_schema_tool",
        "large schema marker " + ("x" * 5000),
        {
            "type": "object",
            "properties": {
                "payload": {
                    "type": "string",
                    "description": "y" * 5000,
                }
            },
            "required": ["payload"],
        },
        lambda payload: payload,
    )
    executor = ToolExecutor(provider)
    counter = TiktokenCounter()
    llm = RejectToolSchemaLLM()
    run = Run(id="run_gate_tool_schema", history=history)
    tools = executor.llm_tools()
    messages = list(history.items(kind=HistoryItemKind.MESSAGE))
    message_dicts = [item.content for item in messages]
    # The compacted context carries the summary plus the engine's notice.
    summary_messages = [llm_user(SUMMARY_HEADER + "short"), runtime_reminder_message([COMPACTION_NOTICE])]
    message_only_tokens = counter.count(message_dicts)
    summary_with_tools_tokens = counter.count(summary_messages, tools)
    with_tools_tokens = counter.count(message_dicts, tools)
    token_budget = max(message_only_tokens, summary_with_tools_tokens) + 1

    assert message_only_tokens <= token_budget
    assert summary_with_tools_tokens <= token_budget
    assert with_tools_tokens > token_budget

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(
            SingleModelRouter(llm),
            executor,
            llm_context=AdaptiveHistoryBuilder(
                token_budget=token_budget,
                compact_threshold=1.0,
                token_counter=counter,
                tools=tools,
            ),
            compact_context=AdaptiveHistoryBuilder(
                token_budget=10000,
                system_prompt=COMPACT_SYSTEM_PROMPT,
                task_message=COMPACT_TASK_MESSAGE,
                token_counter=counter,
            ),
        ),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "compact", "gate", "llm", "human"]
    assert llm.modes == ["compact", "llm"]
    assert run.state.steps[0].inputs.truncation_report.overflow_tokens > 0
