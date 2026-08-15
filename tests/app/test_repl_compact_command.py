from __future__ import annotations

import asyncio

import pytest

from austere.app.runtime import MANUAL_COMPACT_GRAPH
from austere.app.session import AgentSession
from austere.core.context.builders.adaptive import COMPACT_SYSTEM_PROMPT
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import StreamChunk
from austere.core.runtime.human import is_waiting_for_human
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.tools.contracts.call import ToolCall
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.repl_commands import (
    CompactOnlyLLM,
    RecordingReplUI,
    StopReplUI,
    _handle_command,
    _install_compact_llm,
    _message_texts,
    _runtime,
    _session,
    run_manual_compact_v2,
)


class BlockingCompactLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
            self.started.set()
            await asyncio.sleep(30)
            yield StreamChunk(delta_type="text", text="<summary>unreachable</summary>")


@pytest.mark.asyncio
async def test_compact_blocked_while_run_active_leaves_state_untouched(tmp_path):
    """第一级也在 _run_turn 的并发守卫之内:一次运行进行中的 /compact
    必须先被 blocked,不能先作废在跑 turn 的 pending 与执行位置。"""
    runtime = _runtime(tmp_path)
    runtime.run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments="{}")]
    runtime.run.state.current_node = "tools"
    session = _session(runtime)

    async def never_finishes():
        await asyncio.sleep(30)

    task = asyncio.create_task(never_finishes())
    session._active_task = task
    try:
        result = await session.compact()
    finally:
        task.cancel()

    assert result.status == "blocked"
    assert runtime.run.state.pending_tool_calls  # 未被作废
    assert runtime.run.state.current_node == "tools"
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))


@pytest.mark.asyncio
async def test_compact_force_command_parses_and_runs_full_compaction(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))
    frontend = RecordingReplUI()

    await _handle_command("/compact force", runtime, frontend)

    assert llm.modes == ["compact"]
    assert "conversation compacted." in frontend.info_messages


@pytest.mark.asyncio
async def test_compact_rejects_unknown_argument(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    frontend = RecordingReplUI()

    await _handle_command("/compact hard", runtime, frontend)

    assert any("usage: /compact" in message for message in frontend.error_messages)
    assert llm.modes == []


@pytest.mark.asyncio
async def test_compact_command_runs_immediately_and_waits_for_human(tmp_path):
    runtime = _runtime(tmp_path)
    # 计数关闭 → 分级不可用,小上下文也直接跑全量压缩(旧语义);
    # 这里验证的是 compact 图本身的行为,分级判定有自己的测试。
    runtime.token_budget = 0
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing request"}))
    llm = CompactOnlyLLM("manual compacted")
    _install_compact_llm(runtime, llm)
    frontend = RecordingReplUI()

    await _handle_command("/compact", runtime, frontend)

    texts = _message_texts(runtime.history)
    # The engine appends its compaction notice behind the summary.
    assert texts[0] == "existing request"
    assert len(texts) == 2 and "not a transcript" in texts[1]
    assert [item.content for item in runtime.history.items(kind=HistoryItemKind.SUMMARY)] == ["manual compacted"]
    assert [step.node_id for step in runtime.run.state.steps] == ["compact", "human"]
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert llm.modes == ["compact"]
    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is False
    assert "conversation compacted." in frontend.info_messages


@pytest.mark.asyncio
async def test_manual_compact_completion_flag_cleared_by_next_user_turn(tmp_path):
    from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY

    runtime = _runtime(tmp_path)
    runtime.token_budget = 0  # 关闭分级,保证 compact 图实际运行
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing request"}))
    _install_compact_llm(runtime, CompactOnlyLLM("manual compacted"))

    await _handle_command("/compact", runtime, RecordingReplUI())

    # The manual compact graph has no gate to consume the completion flag.
    assert runtime.run.state.data.get(COMPACT_COMPLETED_KEY) is True

    # New user input brings new compactable material; a lingering flag would
    # make the gate skip a needed compaction and ship the oversized context.
    runtime.begin_turn("huge new message")
    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data


@pytest.mark.asyncio
async def test_compact_command_stop_does_not_print_compacted(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    started = asyncio.Event()
    frontend = StopReplUI(started)

    async def fake_manual_compact(self, *, force=False):
        assert self.runtime is runtime
        self._active_task = asyncio.current_task()
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(AgentSession, "compact", fake_manual_compact)

    await _handle_command("/compact", runtime, frontend)

    assert "stopped current turn." in frontend.info_messages
    assert "conversation compacted." not in frontend.info_messages
    assert list(runtime.history.items(kind=HistoryItemKind.SUMMARY)) == []


@pytest.mark.asyncio
async def test_manual_compact_cancels_pending_tools_before_summary(tmp_path):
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
    llm = CompactOnlyLLM("pending canceled")
    _install_compact_llm(runtime, llm)

    await run_manual_compact_v2(runtime, RecordingReplUI())

    observations = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(observations) == 1
    assert observations[0].content.result.status == "denied"
    assert (
        observations[0].content.result.text
        == "Tool execution was canceled: manual /compact requested before pending tool execution completed"
    )
    assert runtime.run.state.pending_tool_calls == []
    assert [item.content for item in runtime.history.items(kind=HistoryItemKind.SUMMARY)] == ["pending canceled"]
    assert "manual /compact requested before pending tool execution completed" in llm.transcripts[0]


@pytest.mark.asyncio
async def test_manual_compact_clears_deferred_force_compact(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing"}))
    runtime.force_compact = True
    llm = CompactOnlyLLM("forced flag cleared")
    _install_compact_llm(runtime, llm)

    await run_manual_compact_v2(runtime, RecordingReplUI())

    assert runtime.force_compact is False
    assert runtime.run.state.data.get("force_compact") is None
    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is False
    assert [step.node_id for step in runtime.run.state.steps] == ["compact", "human"]


@pytest.mark.asyncio
async def test_manual_compact_cancel_preserves_resume_graph(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing"}))
    llm = BlockingCompactLLM()
    _install_compact_llm(runtime, llm)

    task = asyncio.create_task(run_manual_compact_v2(runtime, RecordingReplUI()))
    await llm.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is True
    assert runtime.run.state.current_node == "compact"
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == (
        "execution was canceled before the pending tool call received a result"
    )
    assert list(runtime.history.items(kind=HistoryItemKind.SUMMARY)) == []
