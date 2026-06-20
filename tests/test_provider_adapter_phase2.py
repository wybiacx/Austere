from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.context.token_counter import TiktokenCounter
from austere.core.context.window import ContextWindow
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolResult,
    LLMToolSchema,
    TextBlock,
    serialize_llm_messages_to_openai_chat,
)
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.runtime.run import Run
from tests.llm_helpers import llm_messages_from_dicts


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
async def test_phase2_openai_adapter_serializes_neutral_messages_to_chat_request():
    llm = ChatCompletionsCompatibleLLM(
        model_name="test-model",
        api_key="not-needed",
        base_url="http://127.0.0.1/v1",
        temperature=0.2,
    )
    client = _CaptureOpenAIClient()
    llm.client = client

    await llm.generate(
        [LLMMessage(role="user", content=[TextBlock("hello")])],
        tools=[LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})],
    )

    assert client.calls == [
        {
            "model": "test-model",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.2,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "echo",
                        "description": "Echo text.",
                        "parameters": {"type": "object"},
                    },
                }
            ],
        }
    ]


def test_phase2_openai_serializer_preserves_wire_reasoning_field():
    [message] = llm_messages_from_dicts(
        [
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "need a tool",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                    }
                ],
            }
        ]
    )

    assert serialize_llm_messages_to_openai_chat([message]) == [
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "need a tool",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                }
            ],
        }
    ]


def test_phase2_token_counter_counts_tool_result_content_once():
    counter = TiktokenCounter()
    content = [TextBlock("tool result text")]
    message = LLMMessage(
        role="tool",
        content=content,
        tool_result=LLMToolResult(tool_call_id="call_1", content=content),
    )

    assert counter.count([message]) == counter.count([LLMMessage(role="user", content=content)])


class _CaptureNeutralLLM:
    def __init__(self):
        self.messages = None
        self.tools = None

    async def generate_stream(self, messages, tools=None):
        self.messages = messages
        self.tools = tools
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class _CaptureOpenAIClient:
    def __init__(self):
        self.calls = []
        self.chat = _CaptureChat(self)


class _CaptureChat:
    def __init__(self, outer):
        self.completions = _CaptureCompletions(outer)


class _CaptureCompletions:
    def __init__(self, outer):
        self.outer = outer

    async def create(self, **kwargs):
        self.outer.calls.append(kwargs)
        return _FakeOpenAIResponse()


class _FakeOpenAIResponse:
    def model_dump(self):
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}}
