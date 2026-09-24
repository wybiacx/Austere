from __future__ import annotations

from copy import deepcopy

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import LLMMessage, LLMToolCall, LLMToolSchema, TextBlock
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.summarize_node import SummarizeNode, SummaryComplianceError
from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE
from austere.core.runtime.run import RunState


def _context():
    return NodeContext(
        window=ContextWindow(
            llm_messages=[
                LLMMessage(role="system", content=[TextBlock("Stable system and project instructions")]),
                LLMMessage(role="user", content=[TextBlock("Pending work")]),
            ],
            llm_tools=[LLMToolSchema(name="read_file", description="Read", input_schema={"type": "object"})],
        ),
        history=HistoryStore(),
        state=RunState(),
        run_id="run",
        step_id="step",
        node_id="compact",
        emit=lambda *_: None,
    )


@pytest.mark.asyncio
async def test_compact_only_appends_task_and_preserves_tools_and_source():
    ctx = _context()
    before = deepcopy(ctx.window)
    captured = []

    class Model:
        async def generate_stream(self, messages, tools=None, **kwargs):
            captured.append((messages, tools, kwargs))
            yield StreamChunk(delta_type="text", text="<summary>Pending work</summary>")
            yield StreamChunk(delta_type="done", usage={})

    result = await SummarizeNode("compact", SingleModelRouter(Model())).run(ctx)
    messages, tools, kwargs = captured[0]
    assert messages[:-1] == before.llm_messages
    assert messages[-1] == LLMMessage(role="user", content=[TextBlock(COMPACT_TASK_MESSAGE)])
    assert tools == before.llm_tools
    assert kwargs == {}
    assert ctx.window == before
    assert list(ctx.history.items()) == []
    assert result.summary == "Pending work"
    assert result.tool_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", ["delta", "final"])
@pytest.mark.parametrize("with_summary", [False, True])
@pytest.mark.parametrize("recover", [False, True])
async def test_compact_rejects_tool_calls_even_with_valid_summary(wire, with_summary, recover):
    ctx = _context()
    captured = []

    class Model:
        async def generate_stream(self, messages, tools=None):
            captured.append(messages)
            invalid = len(captured) == 1 or not recover
            if invalid and wire == "delta":
                yield StreamChunk(delta_type="tool_call", tool_id="call", tool_name="read_file", tool_args="{}")
            if not invalid or with_summary:
                yield StreamChunk(delta_type="text", text="<summary>Pending work</summary>")
            message = None
            if invalid and wire == "final":
                message = LLMMessage(role="assistant", tool_calls=[LLMToolCall("call", "read_file", {})])
            yield StreamChunk(delta_type="done", message=message, usage={"total_tokens": 5})

    node = SummarizeNode("compact", SingleModelRouter(Model()))
    if recover:
        result = await node.run(ctx)
        assert result.summary == "Pending work"
        assert result.tool_calls == []
        assert result.usage.total_tokens == 10
    else:
        with pytest.raises(SummaryComplianceError) as error:
            await node.run(ctx)
        assert error.value.usage.total_tokens == 10
    assert len(captured) == 2
    assert captured[1][:-1] == captured[0]
    assert not any(message.tool_calls for message in captured[1])
    assert list(ctx.history.items()) == []
    assert ctx.state.pending_tool_calls == []


@pytest.mark.asyncio
async def test_retry_reset_discards_tool_call_state():
    import ssl

    ctx = _context()

    class Model:
        calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(delta_type="tool_call", tool_id="partial", tool_name="read_file")
                raise ssl.SSLError("record layer failure")
            yield StreamChunk(delta_type="text", text="<summary>clean</summary>")
            yield StreamChunk(delta_type="done", usage={})

    model = Model()
    result = await SummarizeNode("compact", SingleModelRouter(model), retry_delays=(0,)).run(ctx)
    assert model.calls == 2
    assert result.summary == "clean"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["chat", "responses", "anthropic"])
async def test_compaction_preserves_serialized_provider_prefix_and_configuration(provider):
    from austere.core.llm.anthropic_messages import build_anthropic_messages_request
    from austere.core.llm.chat_completions_compatible import build_chat_completion_kwargs
    from austere.core.llm.messages import (
        ImageBlock,
        LLMToolResult,
        ReasoningContent,
        serialize_llm_messages_to_openai_chat,
        serialize_llm_tools_to_openai_chat,
    )
    from austere.core.llm.openai_responses import build_openai_responses_request

    ctx = _context()
    ctx.window.llm_messages.extend(
        [
            LLMMessage(role="assistant", tool_calls=[LLMToolCall("call", "read_file", {})]),
            LLMMessage(role="tool", tool_result=LLMToolResult("call", [TextBlock("entire tool output")])),
            LLMMessage(role="user", content=[ImageBlock(source="base64", data="aW1hZ2U=", mime_type="image/png")]),
            LLMMessage(
                role="assistant", content=[TextBlock("Pending review")], reasoning=ReasoningContent(text="reasoning")
            ),
        ]
    )
    captured = []

    def serialize(messages, tools):
        if provider == "chat":
            return build_chat_completion_kwargs(
                model_name="test",
                default_kwargs={"tool_choice": "auto", "temperature": 0.2},
                messages=serialize_llm_messages_to_openai_chat(messages),
                tools=serialize_llm_tools_to_openai_chat(tools),
                stream=True,
            )
        if provider == "responses":
            return build_openai_responses_request(
                model_name="test",
                default_kwargs={"tool_choice": "auto", "reasoning": {"effort": "medium"}},
                messages=messages,
                tools=tools,
                stream=True,
                prompt_cache_run_id="run",
            ).payload
        return build_anthropic_messages_request(
            model_name="test",
            default_kwargs={"tool_choice": {"type": "auto"}, "thinking": {"type": "enabled", "budget_tokens": 1024}},
            messages=messages,
            tools=tools,
            stream=True,
        ).payload

    class Model:
        async def generate_stream(self, messages, tools=None):
            captured.append(serialize(messages, tools))
            yield StreamChunk(delta_type="text", text="<summary>retained</summary>")
            yield StreamChunk(delta_type="done", usage={})

    main = serialize(ctx.window.llm_messages, ctx.window.llm_tools)
    await SummarizeNode("compact", SingleModelRouter(Model())).run(ctx)
    compact = captured[0]
    field = "input" if provider == "responses" else "messages"
    assert {k: v for k, v in main.items() if k != field} == {k: v for k, v in compact.items() if k != field}

    def without_cache_markers(value):
        if isinstance(value, dict):
            return {k: without_cache_markers(v) for k, v in value.items() if k != "cache_control"}
        if isinstance(value, list):
            return [without_cache_markers(v) for v in value]
        return value

    # Anthropic moves its existing tail breakpoint onto the appended task.
    assert without_cache_markers(compact[field][:-1]) == without_cache_markers(main[field])
    task_content = compact[field][-1]["content"]
    assert (task_content if isinstance(task_content, str) else task_content[0]["text"]) == COMPACT_TASK_MESSAGE
