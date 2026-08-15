from __future__ import annotations

import pytest

from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm.messages import (
    serialize_llm_message_to_openai_chat,
    tool_observation_to_llm_message,
)
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.run import Run, RunState
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text


def test_phase0_run_state_pending_tool_calls_contract():
    state = RunState(pending_tool_calls=[ToolCall(id="stale", name="old", arguments="{}")])
    engine = GraphEngine()
    call = ToolCall(id="call_1", name="echo", arguments='{"text":"hello"}')

    engine._update_pending_tools(NodeResult(tool_calls=[call]), state)
    assert state.pending_tool_calls == [call]

    engine._update_pending_tools(
        NodeResult(llm_messages=[llm_from_dict({"role": "assistant", "content": "final"})]), state
    )
    assert state.pending_tool_calls == [call]

    engine._update_pending_tools(
        NodeResult(
            tool_observations=[
                ToolObservation(
                    tool_call_id="call_1",
                    tool_name="echo",
                    arguments={"text": "hello"},
                    result=ToolResult(status="ok", text="hello"),
                )
            ]
        ),
        state,
    )
    assert state.pending_tool_calls == []


@pytest.mark.asyncio
async def test_phase0_tool_node_consumes_tool_call_arguments_as_json_string():
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo text.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        lambda text: text,
    )
    run = Run(id="run-tools", history=HistoryStore())
    run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"text":"hello"}')]
    node = ToolNode("tools", ToolExecutor(provider))

    result = await node.run(
        NodeContext(
            window=ContextWindow(),
            history=run.history,
            state=run.state,
            run_id=run.id,
            step_id="step-tools",
            node_id="tools",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.tool_observations[0].arguments == {"text": "hello"}
    assert serialize_llm_message_to_openai_chat(tool_observation_to_llm_message(result.tool_observations[0])) == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "hello",
    }


def test_phase0_node_result_message_metadata_is_indexed_by_message_position():
    run = Run(id="run-persist", history=HistoryStore())
    result = NodeResult(
        llm_messages=[
            llm_from_dict({"role": "assistant", "content": "first"}),
            llm_from_dict({"role": "assistant", "content": "second"}),
        ],
        message_metadata={1: HistoryMetadata(interrupted=True)},
    )

    GraphEngine()._persist_result(result, run, node_id="llm", step_id="step-1", emit=lambda kind, payload: None)

    messages = list(run.history.items())
    assert llm_text(messages[0].content) == "first"
    assert messages[0].metadata.node_id == "llm"
    assert messages[0].metadata.interrupted is False
    assert llm_text(messages[1].content) == "second"
    assert messages[1].metadata.interrupted is True
