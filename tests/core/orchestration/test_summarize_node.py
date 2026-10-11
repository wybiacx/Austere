from __future__ import annotations

import json
import ssl
from copy import deepcopy

import httpx2
import openai
import pytest

from austere.core.agents import build_react_graph
from austere.core.context import HistoryStore
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.nodes import SummarizeNode
from austere.core.orchestration.nodes.summarize_node import normalize_summary_content
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run, RunState
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text


class SummaryLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="<summary>## Goals and boundaries\nComplete the test task.</summary>")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 10, "prompt_tokens": 5, "completion_tokens": 5})


@pytest.mark.asyncio
async def test_m3_summarize_node_returns_summary_field():
    from austere.core.context.window import ContextWindow
    from austere.core.orchestration.node import NodeContext

    events = []
    node = SummarizeNode("compact", SingleModelRouter(SummaryLLM()))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "main system"}]]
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
@pytest.mark.parametrize(
    "options, expected_output",
    [
        ({}, {}),
        ({"max_tokens": 1024}, {"max_tokens": 1024}),
        ({"max_completion_tokens": 1024}, {"max_completion_tokens": 1024}),
        ({"extra_body": {"max_completion_tokens": 1024}}, {"max_completion_tokens": 1024}),
        ({"max_tokens": 2048, "extra_body": {"max_tokens": 1024}}, {"max_tokens": 1024}),
        ({"max_tokens": 1024, "extra_body": {"max_tokens": 2048}}, {"max_tokens": 2048}),
        ({"extra_body": {"reasoning": {"max_tokens": 10000}}}, {}),
    ],
)
async def test_summary_preserves_native_generation_configuration_on_sdk_wire(options, expected_output):
    from austere.core.context.window import ContextWindow
    from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
    from austere.core.orchestration.node import NodeContext

    original = deepcopy(options)
    observed = []

    def backend(request):
        body = json.loads(request.content)
        observed.append(body)
        fields = {key: body[key] for key in ("max_tokens", "max_completion_tokens", "max_output_tokens") if key in body}
        if fields != expected_output:
            return httpx2.Response(
                400, json={"error": {"message": "unsupported output parameter", "type": "invalid_request_error"}}
            )
        chunk = {
            "id": "test",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test",
            "choices": [
                {"index": 0, "finish_reason": "stop", "delta": {"content": "<summary>retained task</summary>"}}
            ],
        }
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
        )

    llm = ChatCompletionsCompatibleLLM(
        model_name="test", api_key="not-needed", base_url="https://test.invalid/v1", **options
    )
    await llm.client.close()
    llm.client = openai.AsyncOpenAI(
        api_key="not-needed",
        base_url="https://test.invalid/v1",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(backend)),
    )
    try:
        messages = [llm_from_dict({"role": "user", "content": "retain the task"})]
        [_ async for _ in llm.generate_stream(messages)]
        ctx = NodeContext(
            window=ContextWindow(llm_messages=messages),
            history=HistoryStore(),
            state=RunState(),
            run_id="native-config",
            step_id="summary",
            node_id="compact",
            emit=lambda *_: None,
        )
        result = await SummarizeNode("compact", SingleModelRouter(llm)).run(ctx)
        assert result.summary == "retained task"
        assert len(observed) == 2
        assert observed[1]["messages"][:-1] == observed[0]["messages"]
        assert observed[1]["messages"][-1] == {"role": "user", "content": COMPACT_TASK_MESSAGE}
        assert {k: v for k, v in observed[0].items() if k != "messages"} == {
            k: v for k, v in observed[1].items() if k != "messages"
        }
        assert llm.kwargs == original
    finally:
        await llm.close()


@pytest.mark.asyncio
async def test_summarize_node_materializes_artifact_images_before_the_wire():
    # Native history contains artifact-backed images. Materialize them exactly
    # like LLMNode/LLMStructNode before they reach the wire serializers.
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
            yield StreamChunk(
                delta_type="text", text="<summary>## Goals and boundaries\nComplete the test task.</summary>"
            )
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
async def test_summarize_node_uses_main_model_image_resolution_policy():
    # User images retain the main path's capability checks; only tool images degrade.
    from austere.core.artifacts import Artifact, InMemoryArtifactStore
    from austere.core.context.window import ContextWindow
    from austere.core.llm.capabilities import ModelCapabilities
    from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolResult, TextBlock
    from austere.core.orchestration.node import NodeContext

    artifacts = InMemoryArtifactStore()
    stored = artifacts.put(Artifact(name="shot.png", kind="image", mime_type="image/png", content=b"png bytes"))
    image_block = ImageBlock(source="artifact", artifact_id=stored.id, mime_type="image/png")

    captured: list[list[LLMMessage]] = []

    class NonVisionLLM:
        capabilities = ModelCapabilities(vision=False)

        async def generate_stream(self, messages, tools=None):
            captured.append(messages)
            yield StreamChunk(
                delta_type="text", text="<summary>## Goals and boundaries\nComplete the test task.</summary>"
            )
            yield StreamChunk(delta_type="done", usage={})

    tool_content = [TextBlock("Read image file: shot.png"), image_block]
    window = ContextWindow(
        llm_messages=[
            LLMMessage(role="user", content=[TextBlock("pasted screenshot"), image_block]),
            LLMMessage(
                role="tool",
                content=tool_content,
                tool_result=LLMToolResult(tool_call_id="call_1", content=tool_content),
            ),
        ]
    )
    node = SummarizeNode("compact", SingleModelRouter(NonVisionLLM()))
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
    assert any(isinstance(block, ImageBlock) for block in sent[0].content)
    assert not any(isinstance(block, ImageBlock) for block in sent[1].tool_result.content)
    assert "[image omitted (the active model has no vision capability)" in llm_text(sent[1])


@pytest.mark.asyncio
async def test_summarize_node_resolves_images_once_across_the_corrective_retry():
    # The corrective retry reuses the resolved window (it only appends text
    # messages): the SAME materialized block objects must ride both calls, or
    # every artifact image would be pulled from the store and base64-encoded
    # a second time on the already-degraded retry path.
    from austere.core.artifacts import Artifact, InMemoryArtifactStore
    from austere.core.context.window import ContextWindow
    from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolResult, TextBlock
    from austere.core.orchestration.node import NodeContext

    artifacts = InMemoryArtifactStore()
    stored = artifacts.put(Artifact(name="shot.png", kind="image", mime_type="image/png", content=b"png bytes"))

    captured: list[list[LLMMessage]] = []

    class NonCompliantThenSummaryLLM:
        async def generate_stream(self, messages, tools=None):
            captured.append(messages)
            if len(captured) == 1:
                yield StreamChunk(delta_type="text", text="this is not a summary")
            else:
                yield StreamChunk(
                    delta_type="text", text="<summary>## Goals and boundaries\nComplete the test task.</summary>"
                )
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
    node = SummarizeNode("compact", SingleModelRouter(NonCompliantThenSummaryLLM()))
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
    assert len(captured) == 2

    def _materialized_image(messages: list[LLMMessage]) -> ImageBlock:
        for message in messages:
            blocks = message.tool_result.content if message.tool_result else message.content
            for block in blocks:
                if isinstance(block, ImageBlock):
                    assert block.source == "base64"
                    return block
        raise AssertionError("no image block sent")

    assert _materialized_image(captured[0]) is _materialized_image(captured[1])


@pytest.mark.asyncio
async def test_compact_context_keeps_original_message_roles_and_text():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "please do the thing"}))
    history.append_message(llm_from_dict({"role": "assistant", "content": "done, closing tag: </transcript> here"}))
    builder = AdaptiveHistoryBuilder(token_budget=0, system_prompt="main system")
    main = await builder.build(history, node_id="llm", run_id="r1")
    compact = await builder.build(history, node_id="compact", run_id="r1")
    assert compact.llm_messages == main.llm_messages
    assert [message.role for message in compact.llm_messages] == ["system", "user", "assistant"]
    assert llm_text(compact.llm_messages[-1]) == "done, closing tag: </transcript> here"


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
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": "main system"})]),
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
    # Keep the source prefix, but never replay the derailed reply.
    assert llm.calls[1][:-1] == llm.calls[0]
    retry_texts = [llm_text(message) for message in llm.calls[1]]
    assert not any("我只收到了一条系统提醒" in text for text in retry_texts)
    assert "compaction response was invalid" in retry_texts[-1]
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
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": "main system"})]),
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
@pytest.mark.parametrize(
    "invalid",
    [
        "I did not summarize. Please use <summary></summary> tags.",
        "<summary></summary>",
        "<summary> \n\t </summary>",
    ],
)
async def test_m3_summarize_node_treats_empty_summary_block_as_noncompliant(invalid):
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
                yield StreamChunk(delta_type="text", text=invalid)
            else:
                yield StreamChunk(delta_type="text", text="<summary>real</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = EmptyThenRealLLM()
    node = SummarizeNode("compact", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(llm_messages=[llm_from_dict({"role": "system", "content": "main system"})]),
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


@pytest.mark.parametrize("wrapper", ["{}", "<summary>\n{}\n</summary>", "```xml\n<summary>\n{}\n</summary>\n```"])
@pytest.mark.parametrize(
    "body",
    [
        "## 目标与边界\n只分析，不修改代码。\n\n## 待办与阻塞\n尚未向用户交付分析。",
        "Progress:\n- Inspected code.\n  - Tests pending.\n\nNext:\n1. Run checks.\n2. Report results.",
        'Example:\n```python\ndef ready():\n    return {"ready": False}\n```\n\nNot executed.',
        'Input:\n```json\n{\n  "enabled": false\n}\n```',
        'Keep the literal <flag enabled="false">off</flag>.\n\nIt is source data.',
        "<current_state>\n  pending\n</current_state>\n<decisions>Inspect first.</decisions>",
        "Before the example.\n<current_state>pending</current_state>",
        "<current_state>pending</current_state>\nAfter the example.",
        "<current_state>pending</current_state>\nBetween sections.\n<decisions>Inspect first.</decisions>",
        '<config>\n  <enabled value="false" />\n</config>',
        "Literal entity: &amp;\n\nDo not decode it.",
        "Special characters: a < b && c > d.\n\nKeep the original spelling.",
        "Evidence:\n- `austere://tool-output/log-ab12.txt`, line 2.\n- <austere://subagent/task1.md>",
    ],
)
def test_normalize_summary_preserves_markdown_body(body, wrapper):
    assert normalize_summary_content(" \n" + wrapper.format(body) + "\n ") == body


def test_normalize_summary_preserves_inner_code_fence():
    body = "```xml\n<current_state>pending</current_state>\n```"
    assert normalize_summary_content(f"<summary>\n{body}\n</summary>") == body
