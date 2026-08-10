from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    LLMToolSchema,
    TextBlock,
    serialize_llm_message_to_openai_chat,
)
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall
from tests.helpers.llm_messages import llm_from_dict, llm_text


@pytest.mark.asyncio
async def test_phase0_llm_node_aggregates_tool_call_contract_and_preserves_active_reasoning():
    node = LLMNode("llm", SingleModelRouter(_ToolCallDeltaLLM()))
    run = Run(id="run-phase0", history=HistoryStore())
    events = []
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "use a tool"}]]
        ),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-llm",
        node_id="llm",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    result = await node.run(ctx)

    assert result.output_text == ""
    assert result.reasoning == "need echo"
    assert result.reasoning_details == [{"type": "summary", "text": "tool needed"}]
    assert result.tool_calls == [
        ToolCall(
            id="call_1",
            name="echo",
            arguments='{"text":"hello"}',
        )
    ]
    assert result.llm_messages[0].tool_calls[0].wire_arguments == '{"text":"hello"}'
    assert [serialize_llm_message_to_openai_chat(message) for message in result.llm_messages] == [
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "need echo",
            "reasoning_details": [{"type": "summary", "text": "tool needed"}],
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text":"hello"}'},
                }
            ],
        }
    ]
    assert events == [
        (EventKind.THINKING_DELTA, {"text": "need "}),
        (EventKind.THINKING_DELTA, {"text": "echo"}),
    ]


@pytest.mark.asyncio
async def test_phase1_llm_node_preserves_anthropic_usage_and_reasoning_details():
    node = LLMNode("llm", SingleModelRouter(_AnthropicLikeLLM()))
    run = Run(id="run-phase1", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "hello"}]]
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.usage.prompt_tokens == 5
    assert result.usage.completion_tokens == 7
    assert result.usage.total_tokens == 12
    assert result.reasoning_details == [{"type": "signature", "signature": "sig_1"}]
    assert [message.role for message in result.llm_messages] == ["assistant"]
    assert [llm_text(message) for message in result.llm_messages] == ["answer"]
    assert result.llm_messages[0].reasoning is not None
    assert result.llm_messages[0].reasoning.details == [{"type": "signature", "signature": "sig_1"}]
    assert result.llm_messages[0].reasoning.metadata == {"wire_format": "anthropic_messages"}


@pytest.mark.asyncio
async def test_phase2_llm_node_calls_llm_with_neutral_context_messages():
    llm = _CaptureNeutralLLM()
    node = LLMNode("llm", SingleModelRouter(llm))
    run = Run(id="run-phase2", history=HistoryStore())
    tool = LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[tool],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.output_text == "ok"
    assert llm.messages == [LLMMessage(role="user", content=[TextBlock("hello")])]
    assert llm.tools == [tool]


@pytest.mark.asyncio
async def test_phase4_llm_node_prefers_stream_done_message_for_history_and_pending_tool_calls():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(id="call_1", name="echo", arguments={"text": "final"}, wire_arguments='{"text":"final"}')
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final"}],
                },
                {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"final"}'},
            ]
        },
    )
    node = LLMNode("llm", SingleModelRouter(_DoneMessageLLM(done_message)))
    run = Run(id="run-done-message", history=HistoryStore())
    events = []

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda kind, payload: events.append((kind, payload)),
        )
    )

    assert result.output_text == "adapter final"
    assert result.llm_messages == [done_message]
    assert (EventKind.CONTENT, {"text": "adapter final"}) not in events
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", '{"text":"final"}')
    ]


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_for_final_content_and_outcome():
    done_message = LLMMessage(role="assistant", content=[TextBlock("adapter final")])
    node = LLMNode(
        "llm",
        SingleModelRouter(_DoneMessageLLM(done_message, emit_tool_delta=False)),
        outcome_extractor=lambda text: "final" if text == "adapter final" else "delta",
    )
    run = Run(id="run-done-message", history=HistoryStore())
    events = []

    result = await node.run(
        NodeContext(
            window=ContextWindow(llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])]),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda kind, payload: events.append((kind, payload)),
        )
    )

    assert result.output_text == "adapter final"
    assert result.outcome == "final"
    assert result.llm_messages == [done_message]
    assert (EventKind.CONTENT, {"text": "adapter final"}) in events


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_tool_calls_without_stream_delta():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="echo",
                arguments={"text": "hi"},
                wire_arguments='{"text":"hi"}',
                raw={"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'},
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final"}],
                },
                {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'},
            ]
        },
    )
    node = LLMNode("llm", SingleModelRouter(_DoneMessageLLM(done_message, emit_tool_delta=False)))
    run = Run(id="run-done-message", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", '{"text":"hi"}')
    ]


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_arguments_over_empty_stream_delta():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="echo",
                arguments={"text": "hi"},
                wire_arguments='{"text":"hi"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final"}],
                },
                {"type": "function_call", "call_id": "call_1", "name": "echo", "arguments": '{"text":"hi"}'},
            ]
        },
    )
    node = LLMNode("llm", SingleModelRouter(_DoneMessageLLM(done_message, emit_tool_args=False)))
    run = Run(id="run-done-message", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", '{"text":"hi"}')
    ]


@pytest.mark.asyncio
async def test_phase4_llm_node_uses_done_message_wire_arguments_for_invalid_json():
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="echo",
                arguments={"_raw": "{bad json"},
                wire_arguments="{bad json",
            )
        ],
    )
    node = LLMNode(
        "llm",
        SingleModelRouter(
            _DoneMessageLLM(
                done_message,
                tool_args_delta="{bad json",
            )
        ),
    )
    run = Run(id="run-done-message", history=HistoryStore())

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
                llm_tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
            ),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-llm",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "echo", "{bad json")
    ]


class _ToolCallDeltaLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(
            delta_type="reasoning",
            text="need ",
            reasoning_metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning_content",
            },
        )
        yield StreamChunk(
            delta_type="reasoning",
            text="echo",
            reasoning_metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning_content",
            },
        )
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="1")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="ec")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="ho")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text"')
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=':"hello"}')
        yield StreamChunk(
            delta_type="done",
            usage={"total_tokens": 5},
            finish_reason="tool_calls",
            reasoning_details=[{"type": "summary", "text": "tool needed"}],
        )


class _AnthropicLikeLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="answer")
        yield StreamChunk(
            delta_type="done",
            usage={"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
            reasoning_metadata={"wire_format": "anthropic_messages"},
            reasoning_details=[{"type": "signature", "signature": "sig_1"}],
            finish_reason="stop",
        )


class _CaptureNeutralLLM:
    def __init__(self):
        self.messages = None
        self.tools = None

    async def generate_stream(self, messages, tools=None):
        self.messages = messages
        self.tools = tools
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class _DoneMessageLLM:
    def __init__(
        self,
        message: LLMMessage,
        *,
        emit_tool_delta: bool = True,
        emit_tool_args: bool = True,
        tool_args_delta: str = '{"text":"hi"}',
    ):
        self.message = message
        self.emit_tool_delta = emit_tool_delta
        self.emit_tool_args = emit_tool_args
        self.tool_args_delta = tool_args_delta

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="delta text")
        if self.emit_tool_delta:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
            if self.emit_tool_args:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=self.tool_args_delta)
        yield StreamChunk(
            delta_type="done",
            usage={"total_tokens": 5},
            message=self.message,
        )
