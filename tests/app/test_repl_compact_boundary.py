from __future__ import annotations

import pytest

from austere.app.runtime import MANUAL_COMPACT_GRAPH, RESUME_GRAPH_KEY
from austere.core.context.history_store import HistoryItemKind
from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY
from austere.core.runtime.human import HumanStateKey, is_waiting_for_human
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.tools.contracts.call import ToolCall
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.repl_commands import CompactOnlyLLM, _install_compact_llm, _runtime, _session


@pytest.mark.asyncio
async def test_manual_compact_cancels_pending_tools_even_below_threshold(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text": "pending"}'},
                    }
                ],
            }
        )
    )
    runtime.run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"text": "pending"}')]
    runtime.run.state.current_node = "tools"
    runtime.run.state.data[COMPACT_COMPLETED_KEY] = True
    runtime.force_compact = True
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == ["compact"]
    assert runtime.run.state.pending_tool_calls == []
    observations = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(observations) == 1
    assert observations[0].content.result.status == "denied"
    assert "manual /compact" in observations[0].content.result.text
    assert "manual /compact" in llm.transcripts[0]
    assert runtime.can_resume() is False
    assert runtime.force_compact is False
    # The old completion flag was cleared before running; the new summary sets it again.
    assert runtime.run.state.data[COMPACT_COMPLETED_KEY] is True
    runtime.begin_turn("new input")
    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data


@pytest.mark.asyncio
@pytest.mark.parametrize("node", ["llm", "compact", "human"])
async def test_manual_compact_consumes_old_position_and_waits_for_human(tmp_path, node):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "small task"}))
    runtime.run.state.current_node = node
    if node == "compact":
        runtime.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    elif node == "human":
        runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    else:
        runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "user pressed Ctrl+C"
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == ["compact"]
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert RESUME_GRAPH_KEY not in runtime.run.state.data
    assert runtime.can_resume() is False
