from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryItemKind
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.runtime.human import HumanStateKey
from austere.core.runtime.interrupts import (
    InterruptStateKey,
)
from austere.core.runtime.tool_recovery import RECOVERED_TOOL_STOP_AFTER_BATCH_KEY
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.runtime import _make_runtime


def test_begin_turn_synthesizes_denied_observation_with_cancel_reason():
    runtime = _make_runtime()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "build it"}))
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="bash", arguments='{"command": "cmake ."}'),
    ]
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
        "reached the max_auto_steps limit (30) before the tool ran"
    )

    runtime.begin_turn("try a smaller scope instead")

    items = list(runtime.history.items())
    tool_items = [item for item in items if item.kind == HistoryItemKind.TOOL_RESULT]
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.tool_call_id == "call_1"
    assert observation.tool_name == "bash"
    assert observation.arguments == {"command": "cmake ."}
    assert observation.result.status == "denied"
    assert "max_auto_steps limit (30)" in observation.result.text
    assert observation.result.termination is not None
    assert observation.result.termination.canceled_by == "runtime"

    # New user message must follow the synthetic tool result, so OpenAI-shaped
    # APIs see a legal assistant(tool_calls) -> tool -> user chain. The
    # interrupt reminder rides behind the user message.
    assert items[-2].content.role == "user"
    assert llm_text(items[-2].content) == "try a smaller scope instead"
    assert items[-1].metadata.runtime_reminder is True
    assert "max_auto_steps limit (30)" in llm_text(items[-1].content)
    # pending_tool_calls and cancel_reason are consumed.
    assert runtime.run.state.pending_tool_calls == []
    assert InterruptStateKey.CANCEL_REASON.value not in runtime.run.state.data
    # current_node is reset so the graph re-plans from the entry node.
    assert runtime.run.state.current_node is None


@pytest.mark.asyncio
async def test_begin_turn_clears_recovered_stop_after_batch_marker_before_new_task():
    runtime = _make_runtime()
    runtime.run.state.current_node = "tools"
    runtime.run.state.pending_tool_calls = [ToolCall(id="old_call", name="echo", arguments='{"command": "old"}')]
    runtime.run.state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = ["tools"]

    runtime.begin_turn("new unrelated task")

    assert RECOVERED_TOOL_STOP_AFTER_BATCH_KEY not in runtime.run.state.data
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: command,
    )
    runtime.tooling.executor = ToolExecutor(provider)
    runtime.run.state.current_node = "tools"
    runtime.run.state.pending_tool_calls = [ToolCall(id="new_call", name="echo", arguments='{"command": "new"}')]
    node = ToolNode("tools", runtime.executor)
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(runtime.history, node_id="tools", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="new_step",
        node_id="tools",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.stop is False
    assert [(observation.tool_call_id, observation.result.status) for observation in result.tool_observations] == [
        ("new_call", "ok")
    ]


def test_begin_turn_marks_human_input_ready_when_awaiting_human():
    runtime = _make_runtime()
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True

    runtime.begin_turn("continue")

    assert list(runtime.history.items())[-1].content.role == "user"
    assert llm_text(list(runtime.history.items())[-1].content) == "continue"
    assert runtime.run.state.done is False
    assert runtime.run.state.current_node == "human"
    assert runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] is True
    assert runtime.run.state.data[HumanStateKey.HUMAN_INPUT_READY.value] is True
    assert runtime.can_resume() is True


def test_begin_turn_falls_back_to_default_reason_when_unrecorded():
    runtime = _make_runtime()
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_x", name="bash", arguments="not-json"),
    ]

    runtime.begin_turn("ok stop")

    tool_items = [item for item in runtime.history.items() if item.kind == HistoryItemKind.TOOL_RESULT]
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.result.status == "denied"
    assert "interrupted before execution" in observation.result.text
    # Invalid JSON arguments are preserved verbatim so the model still sees
    # what its previous plan tried to do.
    assert observation.arguments == {"_raw": "not-json"}


def test_begin_turn_consumes_cancel_reason_even_without_pending_calls():
    runtime = _make_runtime()
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "stale reason from earlier failure"

    runtime.begin_turn("fresh task")

    tool_items = [item for item in runtime.history.items() if item.kind == HistoryItemKind.TOOL_RESULT]
    assert tool_items == []
    # Stale cancel_reason is dropped so it can't leak into a future turn.
    assert InterruptStateKey.CANCEL_REASON.value not in runtime.run.state.data
