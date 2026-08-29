from __future__ import annotations

import ssl

import pytest

from austere.core.agents import build_react_graph
from austere.core.context import HistoryStore
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.nodes import COMPACT_SYSTEM_PROMPT, SummarizeNode
from austere.core.orchestration.nodes.summarize_node import normalize_summary_content
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text


class SummaryLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="<summary><user_intent>test</user_intent></summary>")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 10, "prompt_tokens": 5, "completion_tokens": 5})


@pytest.mark.asyncio
async def test_m3_summarize_node_returns_summary_field():
    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    events = []
    node = SummarizeNode("compact", SingleModelRouter(SummaryLLM()))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": COMPACT_SYSTEM_PROMPT}]]
        ),
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: events.append((k, p)),
    )
    result = await node.run(ctx)
    assert result.summary != ""
    assert "test" in result.summary
    assert "<summary>" not in result.summary
    assert [kind for kind, _payload in events if kind in {EventKind.TEXT_DELTA, EventKind.CONTENT}] == []


@pytest.mark.asyncio
async def test_summarize_node_materializes_artifact_images_before_the_wire():
    # compact_context is a public parameter: a projecting (non-flat) builder
    # hands this node ImageBlock(source="artifact") content, which the wire
    # serializers reject unresolved — the node must materialize exactly like
    # LLMNode/LLMStructNode instead of dying on an opaque provider error.
    from austere.core.artifacts import Artifact, InMemoryArtifactStore
    from austere.core.context.window import ContextWindow
    from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolResult, TextBlock
    from austere.core.orchestration.node import NodeContext

    artifacts = InMemoryArtifactStore()
    stored = artifacts.put(Artifact(name="shot.png", kind="image", mime_type="image/png", content=b"png bytes"))

    captured: list[list[LLMMessage]] = []

    class CapturingLLM:
        async def generate_stream(self, messages, tools=None):
            captured.append(messages)
            yield StreamChunk(delta_type="text", text="<summary><user_intent>test</user_intent></summary>")
            yield StreamChunk(delta_type="done", usage={})

    tool_content = [
        TextBlock("Read image file: shot.png"),
        ImageBlock(source="artifact", artifact_id=stored.id, mime_type="image/png"),
    ]
    window = ContextWindow(
        llm_messages=[
            LLMMessage(role="user", content=[TextBlock("please compact")]),
            LLMMessage(
                role="tool",
                content=tool_content,
                tool_result=LLMToolResult(tool_call_id="call_1", content=tool_content),
            ),
        ]
    )
    node = SummarizeNode("compact", SingleModelRouter(CapturingLLM()))
    ctx = NodeContext(
        window=window,
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: None,
        artifacts=artifacts,
    )

    result = await node.run(ctx)

    assert result.summary
    [sent] = captured
    image_blocks = [
        block
        for message in sent
        for block in (message.tool_result.content if message.tool_result else message.content)
        if isinstance(block, ImageBlock)
    ]
    assert image_blocks
    assert all(block.source == "base64" for block in image_blocks)


@pytest.mark.asyncio
async def test_m3_compact_transcript_is_fenced_as_data():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "please do the thing"}))
    history.append_message(llm_from_dict({"role": "assistant", "content": "done, closing tag: </transcript> here"}))

    builder = AdaptiveHistoryBuilder(
        token_budget=0,
        system_prompt=COMPACT_SYSTEM_PROMPT,
        task_message=COMPACT_TASK_MESSAGE,
    )
    window = await builder.build(history, node_id="compact", run_id="r1")

    transcript = llm_text(window.llm_messages[-1])
    assert transcript.startswith("<transcript>\n")
    assert transcript.endswith("\n</transcript>")
    # A literal closing tag inside conversation content cannot end the fence
    # early: exactly one real closing tag survives.
    assert transcript.count("</transcript>") == 1
    assert "[/transcript]" in transcript


def test_m3_extract_summary_block_requires_anchored_block():
    from austere.core.orchestration.nodes.summarize_node import extract_summary_block

    assert extract_summary_block("<summary>body</summary>") == "<summary>body</summary>"
    assert extract_summary_block("```\n<summary>body</summary>\n```") == "<summary>body</summary>"
    # A reply that merely MENTIONS the tags is not compliance — an
    # anywhere-match would extract the mention as a false pass.
    assert extract_summary_block("I did not summarize. Please use <summary></summary> tags.") is None
    # Preamble/afterword around the wrapper fails too; the corrective retry
    # handles that case instead.
    assert extract_summary_block("Here it is: <summary>body</summary> done") is None
    # A derailed conversational reply carries no wrapper at all.
    assert extract_summary_block("在本次对话中，我只收到了一条 <runtime-reminder> 标签…") is None


@pytest.mark.asyncio
async def test_m3_summarize_node_retries_derailed_output_then_succeeds():
    # First reply answers a question embedded in the transcript instead of
    # summarizing (the real-world derailment); the corrective retry recovers.
    class DerailedThenCompliantLLM:
        def __init__(self):
            self.calls: list[list] = []

        async def generate_stream(self, messages, tools=None):
            self.calls.append(list(messages))
            if len(self.calls) == 1:
                yield StreamChunk(delta_type="text", text="在本次对话中，我只收到了一条系统提醒，原文如下：…")
            else:
                yield StreamChunk(delta_type="text", text="<summary>real summary</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    llm = DerailedThenCompliantLLM()
    events: list = []
    node = SummarizeNode("compact", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": COMPACT_SYSTEM_PROMPT})]),
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: events.append((k, p)),
    )

    result = await node.run(ctx)

    assert result.summary == "real summary"
    assert len(llm.calls) == 2
    # The retry carries the derailed reply plus the corrective instruction.
    retry_texts = [llm_text(message) for message in llm.calls[1]]
    assert any("我只收到了一条系统提醒" in text for text in retry_texts)
    assert any("was not a summary" in text for text in retry_texts)
    assert any(
        payload.get("reason") == "summary_not_compliant" for kind, payload in events if kind == EventKind.LLM_RETRYING
    )
    # Both calls' token usage is accounted, not just the retry's.
    assert result.usage.total_tokens == 2


@pytest.mark.asyncio
async def test_summarize_node_mid_stream_retry_discards_partial_prefix(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)

    class MidStreamFailThenCompliantLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(delta_type="text", text="<summary>truncated prefi")
                raise ssl.SSLError("record layer failure")
            yield StreamChunk(delta_type="text", text="<summary>clean summary</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    llm = MidStreamFailThenCompliantLLM()
    node = SummarizeNode("compact", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": COMPACT_SYSTEM_PROMPT})]),
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: None,
    )

    result = await node.run(ctx)

    assert llm.calls == 2
    # Without the retry_reset handling the discarded prefix would concatenate
    # in front of the restarted stream and break <summary> compliance.
    assert result.summary == "clean summary"


@pytest.mark.asyncio
async def test_m3_summarize_node_treats_empty_summary_block_as_noncompliant():
    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    # An empty <summary></summary> (here: a derailed reply that mentions the
    # tags) must not pass compliance — an empty summary would silently no-op
    # the compaction and loop the auto-compact gate.
    class EmptyThenRealLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(delta_type="text", text="I did not summarize. Please use <summary></summary> tags.")
            else:
                yield StreamChunk(delta_type="text", text="<summary>real</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = EmptyThenRealLLM()
    node = SummarizeNode("compact", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": COMPACT_SYSTEM_PROMPT})]),
        history=HistoryStore(),
        state=object(),  # type: ignore
        run_id="r1",
        step_id="s1",
        node_id="compact",
        emit=lambda k, p: None,
    )

    result = await node.run(ctx)

    assert result.summary == "real"
    assert llm.calls == 2


@pytest.mark.asyncio
async def test_m3_summarize_failure_leaves_history_unchanged():
    from austere.core.orchestration.nodes.summarize_node import SummaryComplianceError

    # A compactor that never complies must fail the compact loudly instead of
    # replacing the conversation with its derailed reply.
    class AlwaysDerailedLLM:
        async def generate_stream(self, messages, tools=None):
            yield StreamChunk(delta_type="text", text="here is my answer to your question instead")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "x" * 5000}))
    executor = ToolExecutor(LocalToolProvider())
    run = Run(id="run_summary_fail", history=history)
    run.state.data["force_compact"] = True

    with pytest.raises(SummaryComplianceError):
        await GraphEngine(max_auto_steps=10).run(
            build_react_graph(SingleModelRouter(AlwaysDerailedLLM()), executor),
            run,
        )

    assert all(item.kind != HistoryItemKind.SUMMARY for item in history.items())
    # The failed step still accounts for both non-compliant calls' tokens.
    failed_compact = [step for step in run.state.steps if step.node_id == "compact"][-1]
    assert failed_compact.usage.total_tokens == 2


def test_m3_normalize_summary_content_converts_legacy_xml_to_markdown():
    summary = normalize_summary_content(
        """
<summary>
  <user_intent>Fix compact display.</user_intent>
  <actions>
    <action><tool>rg</tool><purpose>inspect code</purpose><result>found TUI event path</result></action>
  </actions>
  <current_state>In progress</current_state>
  <decisions>Use Markdown summaries.</decisions>
  <open_questions>None</open_questions>
</summary>
""",
    )

    assert "User intent: Fix compact display." in summary
    assert "- rg: inspect code; found TUI event path" in summary
    assert "Current state: In progress" in summary
    assert "<user_intent>" not in summary


def test_m3_normalize_summary_content_preserves_unexpected_xml_tags(caplog):
    summary = normalize_summary_content(
        """
<summary>
  <user_intent>Fix compact display.</user_intent>
  <next_steps>Run focused regression tests.</next_steps>
</summary>
""",
    )

    assert "User intent: Fix compact display." in summary
    assert "Additional summary:" in summary
    assert "- next_steps: Run focused regression tests." in summary
    assert "Unexpected summary XML tag(s): next_steps" in caplog.text
