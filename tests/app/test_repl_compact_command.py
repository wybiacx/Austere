from __future__ import annotations

import asyncio

import pytest

from austere.app.runtime import MANUAL_COMPACT_GRAPH
from austere.app.session import AgentSession
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE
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


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False], ids=["manual", "automatic"])
@pytest.mark.parametrize("calibrated", [False, True], ids=["local", "calibrated"])
async def test_compact_completion_immediately_updates_context_status(tmp_path, manual, calibrated):
    from austere.app.runners import run_manual_compact_v2 as compact_runner
    from austere.app.runners import run_react_v2
    from austere.core.context.history_store import HistoryStore
    from austere.core.runtime.event import EventKind
    from austere.core.runtime.step import Step, StepOutput, Usage

    runtime = _runtime(tmp_path)
    _install_compact_llm(runtime, CompactOnlyLLM("short summary"))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "long history " * 4000}))
    _, builder = runtime.build_context_builders()
    before = await builder.build(runtime.history, node_id="gate", run_id=runtime.run.id)
    runtime.run.state.steps.append(
        Step(
            "old",
            "llm" if calibrated else "gate",
            before,
            StepOutput(),
            Usage(prompt_tokens=before.estimated_tokens * 2 if calibrated else 0),
        )
    )
    session = _session(runtime)
    observations = []

    def on_event(event):
        if event.node_id == "compact" and event.kind is EventKind.NODE_COMPLETED:
            history = HistoryStore()
            for item in runtime.history.items():
                history.append(item)
            observations.append(
                (session.context_status(), session.stats_view(), history, list(runtime.run.state.steps))
            )

    if manual:
        await compact_runner(runtime, on_event=on_event)
    else:
        runtime.turns.force_compact = True
        await run_react_v2(runtime, "continue", on_event=on_event)

    assert len(observations) == 1
    status, stats, history, steps = observations[0]
    expected = await builder.build(history, node_id="compact", run_id=runtime.run.id)
    assert expected.estimated_tokens < before.estimated_tokens
    assert status.context_tokens == (expected.calibrated_tokens if calibrated else expected.estimated_tokens)
    assert stats.calibration_ratio == (2.0 if calibrated else None)
    assert stats.context_tokens == status.context_tokens
    assert steps[-1].node_id == "compact"
    assert steps[-1].inputs.estimated_tokens > expected.estimated_tokens
    assert [step.node_id for step in steps[1:]] == (["compact"] if manual else ["gate", "compact"])


@pytest.mark.asyncio
async def test_compact_usage_survives_sqlite_load_rollback_and_repeated_compaction(tmp_path):
    from austere.app.runners import run_manual_compact_v2 as compact_runner
    from austere.core.runtime.step import Step, StepOutput, Usage

    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    llm = CompactOnlyLLM("short summary")
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "history " * 4000}))
    _, builder = runtime.build_context_builders()
    before = await builder.build(runtime.history, node_id="gate")
    runtime.run.state.steps.append(Step("before", "gate", before, StepOutput(), Usage()))
    session = _session(runtime)
    before_checkpoint = runtime.create_run_checkpoint(kind="turn_start")

    await compact_runner(runtime)
    first_status = session.context_status()
    first_snapshot = runtime.run.state.steps[-2].output.post_summary_context
    first_checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert first_snapshot is not None
    assert first_status.context_tokens < before.estimated_tokens

    # A larger second summary must report its real size, not force a decrease.
    llm.summary = "larger summary " * 500
    await compact_runner(runtime)
    second_status = session.context_status()
    assert second_status.context_tokens > first_status.context_tokens
    runtime.save_run()
    runtime.load_run(runtime.run.id)
    assert session.context_status() == second_status
    assert runtime.run.state.steps[-2].inputs.llm_messages == []

    assert runtime.rollback(first_checkpoint.checkpoint_id, restore_workspace=False).applied
    assert session.context_status() == first_status
    assert runtime.run.state.steps[-2].output.post_summary_context == first_snapshot
    runtime.load_run(runtime.run.id)
    assert session.context_status() == first_status

    assert runtime.rollback(before_checkpoint.checkpoint_id, restore_workspace=False).applied
    assert session.context_status().context_tokens == before.estimated_tokens
    assert all(step.output.post_summary_context is None for step in runtime.run.state.steps)
    runtime.clear_history()
    assert session.context_status().context_tokens == 0


class BlockingCompactLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None, **kwargs):
        if messages and llm_text(messages[-1]) == COMPACT_TASK_MESSAGE:
            self.started.set()
            await asyncio.sleep(30)
            yield StreamChunk(delta_type="text", text="<summary>unreachable</summary>")


@pytest.mark.asyncio
async def test_compact_blocked_while_run_active_leaves_state_untouched(tmp_path):
    """运行中的 /compact 必须被拒绝,不能作废在跑 turn 的 pending 与执行位置。"""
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
    assert not list(runtime.history.items(kind=HistoryItemKind.SUMMARY))


@pytest.mark.asyncio
@pytest.mark.parametrize("argument", ["force", "hard", "force extra", "extra force"])
async def test_compact_rejects_all_arguments_without_changing_state(tmp_path, argument):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    frontend = RecordingReplUI()

    runtime.run.state.current_node = "tools"
    runtime.run.state.pending_tool_calls = [ToolCall(id="pending", name="echo", arguments="{}")]
    before = list(runtime.history.items())

    await _handle_command(f"/compact {argument}", runtime, frontend)

    assert frontend.error_messages == ["usage: /compact"]
    assert llm.modes == []
    assert runtime.run.state.current_node == "tools"
    assert runtime.run.state.pending_tool_calls[0].id == "pending"
    assert list(runtime.history.items()) == before


@pytest.mark.asyncio
async def test_compact_command_runs_immediately_and_waits_for_human(tmp_path):
    runtime = _runtime(tmp_path)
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
    from austere.core.runtime.compaction_state import COMPACT_COMPLETED_KEY

    runtime = _runtime(tmp_path)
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

    async def fake_manual_compact(self):
        assert self.runtime is runtime
        self._active_task = asyncio.current_task()
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(AgentSession, "compact", fake_manual_compact)

    await _handle_command("/compact", runtime, frontend)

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
    runtime.turns.force_compact = True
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
