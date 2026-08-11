from __future__ import annotations

import asyncio

import pytest

from austere.core.artifacts import Artifact
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.window import ContextWindow
from austere.core.llm import ModelCapabilities, SingleModelRouter, StreamChunk
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolSchema,
    TextBlock,
    serialize_llm_message_to_openai_chat,
)
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_struct_node import LLMStructNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import (
    InterruptReason,
    InterruptStateKey,
)
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.llm_node_fakes import DetailsOnlyReasoningLLM, ReasoningOnlyLLM
from tests.helpers.runtime import _make_runtime


class RecordingStructLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls.append((messages, tools, kwargs))
        yield StreamChunk(delta_type="text", text='{"ok":true}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class PromptOnlyStructLLM(RecordingStructLLM):
    capabilities = ModelCapabilities(json_mode=False)


class DoneMessageStructLLM:
    def __init__(
        self,
        message: LLMMessage,
        *,
        emit_tool_delta: bool = True,
        emit_tool_args: bool = True,
    ):
        self.message = message
        self.emit_tool_delta = emit_tool_delta
        self.emit_tool_args = emit_tool_args

    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="delta plan")
        if self.emit_tool_delta:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="read_file")
            if self.emit_tool_args:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"path":"AGENTS.md"}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3}, message=self.message)


class CancelingRouter:
    def __init__(self, state):
        self.state = state

    async def acquire(self, node_id: str, purpose: str):
        self.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
        self.state.data[InterruptStateKey.CANCEL_REASON.value] = InterruptReason.USER_STOP.value
        raise asyncio.CancelledError


@pytest.mark.asyncio
async def test_llm_struct_node_buffers_text_without_json_response_format():
    runtime = _make_runtime()
    llm = RecordingStructLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    events = []
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    result = await node.run(ctx)

    assert result.output_text == '{"ok":true}'
    assert "response_format" not in llm.calls[0][2]
    assert [kind for kind, _payload in events if kind in {EventKind.TEXT_DELTA, EventKind.CONTENT}] == []


@pytest.mark.asyncio
async def test_llm_struct_node_prefers_stream_done_message_for_history_output_and_pending_tool_calls():
    runtime = _make_runtime()
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final plan")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="read_file",
                arguments={"path": "FINAL.md"},
                wire_arguments='{"path":"FINAL.md"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final plan"}],
                },
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": '{"path":"FINAL.md"}',
                },
            ]
        },
    )
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DoneMessageStructLLM(done_message)),
        outcome_extractor=lambda text: "final" if text == "adapter final plan" else "delta",
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[LLMMessage(role="user", content=[TextBlock("draft a plan")])],
            llm_tools=[LLMToolSchema(name="read_file", description="Read file.", input_schema={"type": "object"})],
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.output_text == "adapter final plan"
    assert result.outcome == "final"
    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "read_file", '{"path":"FINAL.md"}')
    ]


@pytest.mark.asyncio
async def test_llm_struct_node_uses_done_message_tool_calls_without_stream_delta():
    runtime = _make_runtime()
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final plan")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="read_file",
                arguments={"path": "AGENTS.md"},
                wire_arguments='{"path":"AGENTS.md"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final plan"}],
                },
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": '{"path":"AGENTS.md"}',
                },
            ]
        },
    )
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DoneMessageStructLLM(done_message, emit_tool_delta=False)),
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[LLMMessage(role="user", content=[TextBlock("draft a plan")])],
            llm_tools=[LLMToolSchema(name="read_file", description="Read file.", input_schema={"type": "object"})],
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "read_file", '{"path":"AGENTS.md"}')
    ]


@pytest.mark.asyncio
async def test_llm_struct_node_uses_done_message_arguments_over_empty_stream_delta():
    runtime = _make_runtime()
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final plan")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="read_file",
                arguments={"path": "AGENTS.md"},
                wire_arguments='{"path":"AGENTS.md"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final plan"}],
                },
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": '{"path":"AGENTS.md"}',
                },
            ]
        },
    )
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DoneMessageStructLLM(done_message, emit_tool_args=False)),
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[LLMMessage(role="user", content=[TextBlock("draft a plan")])],
            llm_tools=[LLMToolSchema(name="read_file", description="Read file.", input_schema={"type": "object"})],
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "read_file", '{"path":"AGENTS.md"}')
    ]


@pytest.mark.asyncio
async def test_llm_struct_node_materializes_artifact_images_before_provider_call():
    runtime = _make_runtime()
    artifact = runtime.run.artifacts.put(
        Artifact(id="image_1", name="image.png", mime_type="image/png", content=b"png bytes")
    )
    llm = RecordingStructLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[
                LLMMessage(
                    role="user",
                    content=[ImageBlock(source="artifact", artifact_id=artifact.id, mime_type=artifact.mime_type)],
                )
            ]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
        artifacts=runtime.run.artifacts,
    )

    await node.run(ctx)

    image_block = next(block for block in llm.calls[0][0][0].content if isinstance(block, ImageBlock))
    assert image_block.source == "base64"
    assert image_block.artifact_id == artifact.id


@pytest.mark.asyncio
async def test_llm_struct_node_does_not_emit_structured_output_metadata_without_json_mode():
    runtime = _make_runtime()
    llm = PromptOnlyStructLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.output_text == '{"ok":true}'
    assert "response_format" not in llm.calls[0][2]
    assert result.message_metadata == {}


@pytest.mark.asyncio
async def test_llm_struct_node_user_stop_during_acquire_does_not_mask_cancel():
    runtime = _make_runtime()
    node = LLMStructNode("plan_draft", CancelingRouter(runtime.run.state))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.stop is True
    assert result.output_text == ""
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=False,
            reason=InterruptReason.USER_STOP.value,
            canceled_by="user",
        )
    }


@pytest.mark.asyncio
async def test_llm_struct_node_reasoning_only_response_does_not_persist_empty_assistant_message():
    runtime = _make_runtime()
    llm = ReasoningOnlyLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == []
    assert result.reasoning == "hidden plan"
    assert result.output_text == ""


@pytest.mark.asyncio
async def test_llm_struct_node_preserves_done_chunk_reasoning_metadata_for_details_only_stream():
    runtime = _make_runtime()
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DetailsOnlyReasoningLLM(text='{"ok":true}', wire_format="anthropic_messages")),
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert len(result.llm_messages) == 1
    reasoning = result.llm_messages[0].reasoning
    assert reasoning is not None
    assert reasoning.details == [{"type": "reasoning_item", "text": "hidden detail"}]
    assert reasoning.metadata == {"wire_format": "anthropic_messages"}
    assert serialize_llm_message_to_openai_chat(result.llm_messages[0]) == {
        "role": "assistant",
        "content": '{"ok":true}',
    }
