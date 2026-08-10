from __future__ import annotations

import pytest

from austere.app.runtime import MANUAL_COMPACT_GRAPH, RESUME_GRAPH_KEY
from austere.core.context.history_store import HistoryItemKind
from austere.core.runtime.human import HumanStateKey, is_waiting_for_human
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.tools.contracts.call import ToolCall
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.repl_commands import (
    CompactOnlyLLM,
    _install_compact_llm,
    _runtime,
    _session,
)


@pytest.mark.asyncio
async def test_manual_compact_skip_path_still_cancels_pending_tools(tmp_path):
    """skip 路径也是用户输入边界:被中断 turn 的 pending 工具调用必须取消,
    不能活过一次"成功"的 /compact 再被裸 /resume 真正执行。"""
    from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY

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
    assert llm.modes == []  # 小上下文 → skip 路径,无 LLM 调用
    assert runtime.run.state.pending_tool_calls == []
    observations = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(observations) == 1
    assert observations[0].content.result.status == "denied"
    assert "manual /compact" in observations[0].content.result.text
    # 被裁的 turn 不可再 resume,/resume 不会执行已取消的调用
    assert runtime.can_resume() is False
    # 陈旧压缩标志按 /compact 的既有约定重置
    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data
    assert runtime.force_compact is False


@pytest.mark.asyncio
async def test_manual_compact_skip_path_consumes_interrupted_execution_position(tmp_path):
    """无 pending 但停在可恢复非 human 节点:skip 路径同样消费执行位置,
    裸 /resume 不会继续用户以为已被 /compact 替代的旧轮次。"""
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "small task"}))
    runtime.run.state.current_node = "llm"  # Ctrl+C 停在 llm,无 pending
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "user pressed Ctrl+C"
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == []
    # 终态与图路径统一:human 等待,/runs 显示 waiting,不可 resume
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert runtime.can_resume() is False


@pytest.mark.asyncio
async def test_manual_compact_skip_path_clears_stale_manual_compact_resume_graph(tmp_path):
    """被中断的 manual compact 留下的 resume graph 指针也被消费:
    否则 /resume 会去跑一次刚被告知已跳过的全量压缩。"""
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "small task"}))
    runtime.run.state.current_node = "compact"
    runtime.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == []
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert RESUME_GRAPH_KEY not in runtime.run.state.data
    assert runtime.can_resume() is False


@pytest.mark.asyncio
async def test_manual_compact_skip_path_preserves_waiting_human_state(tmp_path):
    """常见场景(运行停在 human 等输入)下 skip 路径不动运行状态:
    终态与全量压缩跑完后一致,仍在 human 等待。"""
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == []
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
