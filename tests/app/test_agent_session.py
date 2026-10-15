from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.context.history_store import HistoryItemKind
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import llm_message_text
from austere.core.persistence import restore_run
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.step import Step, StepOutput
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import ApprovalMode, PolicyDecision, PolicyRule, PolicySet
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.runtime import FinalOnlyLLM


class _BlockingLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        await asyncio.sleep(30)
        if False:
            yield StreamChunk(delta_type="done")


class _GatedLLM:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.stopping = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.stopping.set()
            await self.release.wait()
            raise
        yield StreamChunk(delta_type="text", text="original turn answer")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class _ExplodingLLM:
    async def generate_stream(self, messages, tools=None):
        raise RuntimeError("boom")
        if False:
            yield StreamChunk(delta_type="done")


class _RecordingSink:
    def __init__(self):
        self.events = []
        self.calls = []

    def on_event(self, event):
        self.events.append(event)
        self.calls.append(("event", event.kind))

    def reset_run_events(self):
        self.calls.append(("reset", None))

    def flush_run_events(self):
        self.calls.append(("flush", None))


def _turn_finished_events(run):
    return [event for event in run.events if event.kind is EventKind.TURN_FINISHED]


def _runtime(tmp_path) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    runtime.models.router = SingleModelRouter(FinalOnlyLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    return runtime


@pytest.mark.asyncio
async def test_submit_message_runs_turn(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)

    result = await session.submit_message("hello")

    assert result.status == "ok"
    assert result.run is runtime.run
    assert runtime.run.state.current_node == "human"


def test_status_and_approval_mode_use_shared_policy(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(
                estimated_tokens=75,
                truncation_report=TruncationReport(original_tokens=90, final_tokens=75, overflow_tokens=15),
            ),
            output=StepOutput(text="ok"),
            usage=None,
        )
    )
    session = AgentSession(runtime, model="model-x", reasoning="high", mcp_enabled=True)

    assert session.status().model == "model-x"
    assert session.status().context_tokens == 75
    assert session.status().context_overflow_tokens == 15
    # status() derives these from context_status(), the same query the TUI
    # status row polls live — pin them together so they cannot drift.
    assert session.context_status().context_tokens == 75
    assert session.context_status().context_overflow_tokens == 15
    assert session.context_status().compact_at_tokens == session.status().context_limit_tokens
    assert session.cycle_approval_mode() == ApprovalMode.AUTO_EDITS
    assert runtime.policy.approval_mode == ApprovalMode.AUTO_EDITS
    session.set_approval_mode(ApprovalMode.AUTO)
    assert runtime.policy.approval_mode == ApprovalMode.AUTO


def test_approval_queries_answer_from_the_policy_the_executor_consults(tmp_path):
    """The approval panel asks the session, never the runtime's policy object.

    Two readers of the mode would drift from the one `ToolExecutor` actually
    uses, so these queries must stay a passthrough to the same `PolicySet`.
    """
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    write = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "x.py", "content": "print(1)"},
        run_id=runtime.run.id,
        node_id="tools",
        risk=RiskLevel.WRITES_FS,
    )
    bash = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi"},
        run_id=runtime.run.id,
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
    )

    session.set_approval_mode(ApprovalMode.MANUAL)
    assert session.should_auto_approve(write) is False
    assert session.auto_approve is False

    session.set_approval_mode(ApprovalMode.AUTO_EDITS)
    assert session.should_auto_approve(write) is True
    # auto_edits stops at code execution; it is not full auto.
    assert session.should_auto_approve(bash) is False
    assert session.auto_approve is False

    session.set_approval_mode(ApprovalMode.AUTO)
    assert session.auto_approve is True
    assert session.should_auto_approve(bash) is True


@pytest.mark.asyncio
async def test_landed_user_input_count_tracks_whether_the_user_message_landed(tmp_path):
    """Frontends bind pasted attachments to a message; this is how they know
    the message entered history and the attachments were consumed."""
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    before = session.landed_user_input_count

    await session.submit_message("hello")

    assert session.landed_user_input_count == before + 1


@pytest.mark.asyncio
async def test_landed_user_input_count_ignores_items_appended_before_a_failed_ingest(tmp_path):
    # Opening the turn closes the previous turn's unfinished tool calls first,
    # so history grows even though the user message never lands.
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    runtime.run.state.pending_tool_calls = [ToolCall(id="c1", name="read_file", arguments="{}")]
    history_before = len(runtime.history)
    before = session.landed_user_input_count

    with pytest.raises(Exception, match="attachment not found"):
        await session.submit_message("look", attachments=[tmp_path / "gone.png"])

    assert len(runtime.history) > history_before
    assert session.landed_user_input_count == before


def test_run_and_resume_queries_do_not_hand_out_runtime_internals(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)

    assert session.current_run is runtime.run
    assert session.can_resume() == runtime.can_resume()
    # No checkpoints yet — the id query answers None rather than raising.
    assert session.latest_turn_checkpoint_id() is None

    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    # The id, not the RunCheckpointRecord — the frontend contract must not
    # grow a persistence type just to reach one string.
    assert session.latest_turn_checkpoint_id() == checkpoint.checkpoint_id


@pytest.mark.asyncio
async def test_request_stop_cancels_active_turn(tmp_path):
    runtime = _runtime(tmp_path)
    blocking = _BlockingLLM()
    runtime.models.router = SingleModelRouter(blocking)
    session = AgentSession(runtime)

    task = asyncio.create_task(session.submit_message("stop me"))
    await blocking.started.wait()
    session.request_stop("test stop")
    result = await task

    assert result.status == "stopped"
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop"
    assert [event.payload["outcome"] for event in _turn_finished_events(runtime.run)] == ["stopped"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["clear", "load", "rollback"])
@pytest.mark.parametrize("stopping", [False, True])
async def test_run_replacement_is_blocked_until_active_turn_settles(tmp_path, operation, stopping):
    runtime = _runtime(tmp_path)
    saved_run_id = runtime.save_run().run_id
    runtime.clear_history()
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    original_run = runtime.run
    llm = _GatedLLM()
    runtime.models.router = SingleModelRouter(llm)
    session = AgentSession(runtime)
    pending = asyncio.create_task(session.submit_message("original turn input"))
    await asyncio.wait_for(llm.started.wait(), 2)
    try:
        if stopping:
            assert session.request_stop("stop before replacement") is True
            await asyncio.wait_for(llm.stopping.wait(), 2)
        original_history = tuple(runtime.history.items())
        original_snapshot = runtime.run_store.load(original_run.id)
        original_checkpoints = runtime.run_store.list_run_checkpoints(original_run.id)
        if operation == "clear":
            result = session.clear_conversation()
        elif operation == "load":
            result = await session.load_run(saved_run_id)
        else:
            result = session.rollback(checkpoint.checkpoint_id, restore_workspace=False)
        assert result.status == "blocked"
        assert result.run is original_run
        assert runtime.run is original_run
        assert tuple(runtime.history.items()) == original_history
        assert runtime.run_store.load(original_run.id) == original_snapshot
        assert runtime.run_store.list_run_checkpoints(original_run.id) == original_checkpoints
    finally:
        llm.release.set()
        completed = await asyncio.wait_for(pending, 2)
    assert completed.status == ("stopped" if stopping else "ok")
    assert completed.run is original_run
    expected_outcome = "stopped" if stopping else "ok"
    assert [event.payload["outcome"] for event in _turn_finished_events(original_run)] == [expected_outcome]
    restored = restore_run(runtime.run_store.load(original_run.id))
    assert [event.payload["outcome"] for event in _turn_finished_events(restored)] == [expected_outcome]
    assert not _turn_finished_events(restore_run(runtime.run_store.load(saved_run_id)))
    if stopping:
        assert original_run.state.data[InterruptStateKey.CANCEL_REASON.value] == "stop before replacement"
    assert session.clear_conversation().status == "ok"


@pytest.mark.asyncio
async def test_run_replacement_is_blocked_during_sink_reset_finish_and_flush(tmp_path):
    runtime = _runtime(tmp_path)
    original_run = runtime.run
    attempted = []

    class ReentrantSink(_RecordingSink):
        def reset_run_events(self):
            attempted.append(("reset", session.clear_conversation().status))
            super().reset_run_events()

        def on_event(self, event):
            if event.kind is EventKind.TURN_FINISHED:
                attempted.append(("finish", session.clear_conversation().status))
            super().on_event(event)

        def flush_run_events(self):
            attempted.append(("flush", session.clear_conversation().status))
            super().flush_run_events()

    session = AgentSession(runtime, events=ReentrantSink())
    result = await session.submit_message("hello")

    assert attempted == [("reset", "blocked"), ("finish", "blocked"), ("flush", "blocked")]
    assert result.run is runtime.run is original_run
    assert session.clear_conversation().status == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_phase", ["reset", "flush"])
async def test_sink_failure_releases_turn_ownership(tmp_path, failure_phase):
    class FailingSink(_RecordingSink):
        def reset_run_events(self):
            if failure_phase == "reset":
                raise RuntimeError("sink reset failed")

        def flush_run_events(self):
            if failure_phase == "flush":
                raise RuntimeError("sink flush failed")

    session = AgentSession(_runtime(tmp_path), events=FailingSink())
    with pytest.raises(RuntimeError, match=f"sink {failure_phase} failed"):
        await session.submit_message("hello")
    assert session.clear_conversation().status == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["clear", "load", "rollback"])
@pytest.mark.parametrize("paused_state", ["pending_tools", "interrupted"])
async def test_run_replacement_remains_available_for_inactive_paused_run(tmp_path, operation, paused_state):
    runtime = _runtime(tmp_path)
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    original_run = runtime.run
    if paused_state == "pending_tools":
        original_run.state.pending_tool_calls = [ToolCall(id="call", name="read_file", arguments={})]
    else:
        original_run.state.current_node = "llm"
        original_run.state.data[InterruptStateKey.CANCEL_REASON.value] = "user stop"
    session = AgentSession(runtime)
    if operation == "clear":
        result = session.clear_conversation()
    elif operation == "load":
        result = await session.load_run(original_run.id)
    else:
        result = session.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.status in {"ok", "noop"}
    assert runtime.run is not original_run


@pytest.mark.asyncio
async def test_user_kill_remains_available_during_active_turn(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    llm = _GatedLLM()
    runtime.models.router = SingleModelRouter(llm)
    monkeypatch.setattr(
        shell_background,
        "kill_task_for_user",
        lambda *args, **kwargs: shell_background.UserKillResult(status="killed", command="sleep 30", exit_code=-9),
    )
    session = AgentSession(runtime, background_wake=True)
    pending = asyncio.create_task(session.submit_message("hello"))
    try:
        await asyncio.wait_for(llm.started.wait(), 2)
        killed = await session.kill_background_task("shell", "abc123def456")
        assert killed.status == "ok" and killed.notice_expected
        assert runtime.notices.user_kills
        assert not session.has_pending_background_wake()
    finally:
        llm.release.set()
        await asyncio.wait_for(pending, 2)
    assert session.has_pending_background_wake()


@pytest.mark.asyncio
async def test_turn_finished_event_emitted_and_persisted_on_ok_turn(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    sink = _RecordingSink()
    session = AgentSession(runtime, events=sink)

    result = await session.submit_message("hello")

    assert result.status == "ok"
    turn_events = _turn_finished_events(runtime.run)
    assert len(turn_events) == 1
    event = turn_events[0]
    assert event.step_id == ""
    assert event.node_id == ""
    assert event.payload["outcome"] == "ok"
    assert isinstance(event.payload["duration_ms"], int)
    assert event.payload["duration_ms"] >= 0
    # 事件走 sink（live 渲染入口），且落在 reset→flush 生命周期窗口内：
    # TURN_FINISHED 是本 turn 的最后一个事件，flush 是最后一次调用。
    # 次数各恰好一次——session 是 sink 生命周期的唯一驱动方（runner 收的是
    # on_event 回调，类型上拿不到 sink），谁把 reset/flush 加回 runner 这里就会红。
    assert sink.calls[0] == ("reset", None)
    assert sink.calls[-1] == ("flush", None)
    assert sink.calls[-2] == ("event", EventKind.TURN_FINISHED)
    assert sink.calls.count(("reset", None)) == 1
    assert sink.calls.count(("flush", None)) == 1
    # 事件在 engine.run 返回之后 append，_finish_turn 的 checkpoint 负责入库。
    restored = restore_run(runtime.run_store.load(runtime.run.id))
    assert [e.payload["outcome"] for e in _turn_finished_events(restored)] == ["ok"]


@pytest.mark.asyncio
async def test_turn_finished_records_background_work_still_running(tmp_path, monkeypatch):
    # D51: the marker's "N in background" clause must read the same after a
    # resume, so the session records the counts in the persisted event — from
    # the same pure peeks the chips use.
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    monkeypatch.setattr(shell_background, "running_task_count", lambda run_id: 2)

    class _Registry:
        def rows_for_display(self):
            running = SimpleNamespace(status="running")
            return (running, SimpleNamespace(status="completed"), running)

    runtime.resources.subagent_registry = _Registry()
    session = AgentSession(runtime, events=_RecordingSink())

    await session.submit_message("hello")

    restored = restore_run(runtime.run_store.load(runtime.run.id))
    (event,) = _turn_finished_events(restored)
    assert event.payload["background_explorations"] == 2
    assert event.payload["background_commands"] == 2


@pytest.mark.asyncio
async def test_turn_finished_event_marks_error_outcome(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.models.router = SingleModelRouter(_ExplodingLLM())
    session = AgentSession(runtime)

    with pytest.raises(RuntimeError, match="boom"):
        await session.submit_message("hello")

    assert [event.payload["outcome"] for event in _turn_finished_events(runtime.run)] == ["error"]


def test_classify_outcome_sees_cancel_behind_real_human_pause_outcome(tmp_path):
    # 真实序列：approval-cancel 的 tools step 后面跟的 human pause step 带
    # outcome="await_human"（非空！），"逆序找第一个非空 outcome"会误判 ok，
    # 分类必须是本 turn 内 approval_canceled 的存在性检查。
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    run = runtime.run
    steps_before = len(run.state.steps)
    run.state.steps.append(
        Step(
            id="s1",
            node_id="tools",
            inputs=ContextWindow(),
            output=StepOutput(outcome="approval_canceled"),
            usage=None,
        )
    )
    run.state.steps.append(
        Step(
            id="s2",
            node_id="human",
            inputs=ContextWindow(),
            output=StepOutput(outcome="await_human"),
            usage=None,
        )
    )

    assert session._classify_outcome(run, steps_before) == "canceled"
    # turn 开始前就存在的 steps 不参与分类。
    assert session._classify_outcome(run, len(run.state.steps)) == "ok"


class _ToolThenFinalLLM:
    """第一轮发一个 echo 工具调用，之后输出普通文本。"""

    def __init__(self):
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "hi"}')
        else:
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_turn_finished_marks_canceled_through_real_approval_cancel(tmp_path):
    # 走真实 react 图的回归：审批 cancel-to-human 后图路由到 human 并 pause，
    # 持久化的 TURN_FINISHED 必须是 canceled 而不是被 await_human 掩盖成 ok。
    runtime = _runtime(tmp_path)
    runtime.models.router = SingleModelRouter(_ToolThenFinalLLM())
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo text.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        lambda text: text,
        risk=RiskLevel.SAFE,
    )
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                tool_names=frozenset({"echo"}),
                reason="echo approval",
                name="echo_approval",
            )
        ]
    )

    def cancel_to_human(_invocation):
        return ToolApprovalResult(
            approved=False,
            reason=BASH_APPROVAL_CANCEL_REASON,
            continue_batch=False,
            continue_graph=True,
        )

    runtime.tooling.executor = ToolExecutor(provider, policy=policy, approval_callback=cancel_to_human)
    session = AgentSession(runtime)

    result = await session.submit_message("run echo")

    assert result.status == "ok"
    assert runtime.run.state.current_node == "human"
    # 真实图确实产生了带非空 outcome 的 human pause step。
    turn_outcomes = [step.output.outcome for step in runtime.run.state.steps if step.output.outcome]
    assert "approval_canceled" in turn_outcomes
    assert "await_human" in turn_outcomes
    assert [event.payload["outcome"] for event in _turn_finished_events(runtime.run)] == ["canceled"]


# ---------------------------------------------------------------------------
# background wake


class _FakeBackgroundExits:
    def __init__(self, entries):
        self.entries = list(entries)
        self.marked: list[str] = []

    def pending(self, run_id: str):
        return tuple(entry for entry in self.entries if entry.task_id not in self.marked)

    def mark(self, task_ids):
        self.marked.extend(task_ids)


def _install_background_exits(monkeypatch, entries) -> _FakeBackgroundExits:
    fake = _FakeBackgroundExits(entries)
    monkeypatch.setattr(shell_background, "pending_exit_notifications", fake.pending)
    monkeypatch.setattr(shell_background, "mark_exit_notified", fake.mark)
    return fake


def _task_exit(task_id: str = "abc123") -> shell_background.BackgroundTaskExit:
    return shell_background.BackgroundTaskExit(
        task_id=task_id, command="sleep 5", pid=4242, exit_code=0, explanation="let the fixture settle"
    )


def _background_notice_texts(runtime):
    return [
        llm_message_text(item.content)
        for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)
        if item.metadata.runtime_reminder and "Background task(s) finished:" in llm_message_text(item.content)
    ]


@pytest.mark.asyncio
async def test_submit_background_wake_runs_turn(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])
    session = AgentSession(runtime, background_wake=True)

    result = await session.submit_background_wake()

    assert result.status == "ok"
    assert fake.marked == ["abc123"]
    assert runtime.run.state.current_node == "human"
    assert [event.payload["outcome"] for event in _turn_finished_events(runtime.run)] == ["ok"]


@pytest.mark.asyncio
async def test_background_notified_event_reaches_sink_and_persists(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    _install_background_exits(monkeypatch, [_task_exit()])
    sink = _RecordingSink()
    session = AgentSession(runtime, background_wake=True, events=sink)

    result = await session.submit_background_wake()

    assert result.status == "ok"
    # The wake bubble travels the run event stream: emitted inside the turn
    # (after reset, before flush), so the live sink renders it.
    kinds = [kind for call, kind in sink.calls if call == "event"]
    assert EventKind.BACKGROUND_TASK_NOTIFIED in kinds
    notified = [event for event in sink.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert [event.payload for event in notified] == [
        {
            "tasks": [
                {
                    "task_id": "abc123",
                    "command": "sleep 5",
                    "explanation": "let the fixture settle",
                    "exit_code": 0,
                }
            ]
        }
    ]
    # Durable: the event survives the store round trip for resume replay.
    restored = restore_run(runtime.run_store.load(runtime.run.id))
    persisted = [event for event in restored.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert [event.payload for event in persisted] == [event.payload for event in notified]


@pytest.mark.asyncio
async def test_submit_background_wake_noop_without_pending(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    session = AgentSession(runtime, background_wake=True)

    result = await session.submit_background_wake()

    assert result.status == "noop"
    assert _turn_finished_events(runtime.run) == []


@pytest.mark.asyncio
async def test_submit_background_wake_noop_when_disabled_or_already_delivered(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])

    disabled = AgentSession(runtime)
    assert disabled.has_pending_background_wake() is False
    assert (await disabled.submit_background_wake()).status == "noop"
    assert fake.marked == []
    assert len(fake.pending(runtime.run.id)) == 1

    session = AgentSession(runtime, background_wake=True)
    runtime.begin_plan_turn("plan something")
    # Entry delivers the existing notification, so a separate wake is empty.
    assert fake.marked == ["abc123"]
    assert fake.pending(runtime.run.id) == ()
    assert len(_background_notice_texts(runtime)) == 1
    assert "task 'abc123'" in _background_notice_texts(runtime)[0]
    assert session.has_pending_background_wake() is False
    assert (await session.submit_background_wake()).status == "noop"
    assert len(_background_notice_texts(runtime)) == 1


@pytest.mark.asyncio
async def test_wait_for_background_wake_checks_before_waiting(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_task_exit()])
    session = AgentSession(runtime, background_wake=True)

    # Pending already set: must return without ever touching the doorbell
    # (lost-wakeup guard).
    await asyncio.wait_for(session.wait_for_background_wake(), timeout=1)


@pytest.mark.asyncio
async def test_wait_for_background_wake_wakes_on_doorbell(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [])
    session = AgentSession(runtime, background_wake=True)

    waiter = asyncio.create_task(session.wait_for_background_wake())
    await asyncio.sleep(0.05)
    assert not waiter.done()

    fake.entries.append(_task_exit())
    session.notify_wake()
    await asyncio.wait_for(waiter, timeout=1)


@pytest.mark.asyncio
async def test_enable_background_wake_arms_exit_listener(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [])
    session = AgentSession(runtime, background_wake=True)

    captured: list[object] = []
    monkeypatch.setattr(shell_background, "set_task_exit_listener", captured.append)
    session.enable_background_wake()
    session.enable_background_wake()  # idempotent
    assert len(captured) == 1
    listener = captured[0]
    assert callable(listener)

    waiter = asyncio.create_task(session.wait_for_background_wake())
    await asyncio.sleep(0.05)
    fake.entries.append(_task_exit())
    # Simulate the waiter thread firing the listener.
    await asyncio.to_thread(listener, _task_exit())
    await asyncio.wait_for(waiter, timeout=1)

    disabled = AgentSession(runtime)
    captured.clear()
    disabled.enable_background_wake()
    assert captured == []


# ---------------------------------------------------------------------------
# subagent completion wake (second doorbell producer)


def _install_subagent_completions(runtime, *entries):
    from austere.core.tools.implementations.subagent import outcome_to_text
    from austere.core.tools.implementations.subagent.background import (
        SubagentTaskRegistry,
        _SubagentTask,
    )

    async def _never_spawned(request, *, on_event=None):  # pragma: no cover
        raise AssertionError("these tests never spawn")

    registry = SubagentTaskRegistry(
        executor=_never_spawned,
        output_store=runtime.subagent_output_store,
        max_concurrent=4,
    )
    for task_id, brief, outcome in entries:
        record = _SubagentTask(task_id=task_id, task_brief=brief, owner_run_id=runtime.run.id)
        record.status = "completed"
        record.outcome = outcome
        registry.tasks[task_id] = record
        runtime.subagent_output_store.write_text(runtime.run.id, task_id, outcome_to_text(outcome))
    runtime.resources.subagent_registry = registry
    return registry


def _sub_outcome(answer: str = "paths.py:88 resolves"):
    from austere.core.tools.implementations.subagent import SubagentOutcome

    return SubagentOutcome(status="completed", answer=answer, model="mini", steps=9)


def _stub_user_kill(monkeypatch):
    monkeypatch.setattr(
        shell_background,
        "kill_task_for_user",
        lambda task_id, *, caller_run_id: shell_background.UserKillResult(
            status="killed", command="sleep 30", exit_code=-9
        ),
    )


@pytest.mark.asyncio
async def test_kill_background_task_command_maps_outcomes(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    _stub_user_kill(monkeypatch)

    result = await session.kill_background_task("shell", "abc123def456")
    assert result.status == "ok"
    assert "killed background task 'abc123def456'" in result.message
    assert runtime.notices.user_kills
    # Wake is off in this session: nothing drains the notice until the user
    # speaks again, so no bubble is promised and the frontend must echo.
    assert result.notice_expected is False

    # No registry in this session: an unknown subagent id is a not_found.
    result = await session.kill_background_task("subagent", "feedfeedfeed")
    assert result.status == "not_found"


@pytest.mark.asyncio
async def test_run_reset_reports_kill_notices_it_drops(tmp_path, monkeypatch):
    # The frontend stayed quiet at keypress time because a bubble was promised;
    # /clear, /load and /rollback drop the mailbox and break that promise after
    # the fact, so the command that did it has to say so.
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime, background_wake=True)
    _stub_user_kill(monkeypatch)
    kill = await session.kill_background_task("shell", "abc123def456")
    assert kill.notice_expected is True

    result = session.clear_conversation()

    assert result.status == "ok"
    assert "conversation cleared." in result.message
    assert "'abc123def456'" in result.message
    assert "the agent was never told" in result.message
    assert "'abc123def456'" in result.notice
    assert "the agent was never told" in result.notice
    assert "conversation cleared." not in result.notice
    # Mailbox empty now: a second reset has nothing left to report.
    again = session.clear_conversation()
    assert "abc123def456" not in again.message
    assert again.notice == ""


@pytest.mark.asyncio
async def test_kill_background_task_command_wraps_failures(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)

    async def boom(kind, task_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(runtime, "kill_background_task", boom)

    result = await session.kill_background_task("shell", "abc123def456")

    assert result.status == "error"
    assert "kill failed: boom" in result.message


@pytest.mark.asyncio
async def test_kill_rings_the_wake_doorbell(tmp_path, monkeypatch):
    # The kill suppressed the task's completion notification forever; without
    # its own doorbell an agent idle-waiting on the result would deadlock
    # until the next user message.
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    session = AgentSession(runtime, background_wake=True)
    _stub_user_kill(monkeypatch)
    assert session.has_pending_background_wake() is False

    session._wake_event.clear()
    result = await session.kill_background_task("shell", "abc123def456")

    assert result.status == "ok"
    assert session._wake_event.is_set()
    assert session.has_pending_background_wake() is True
    wake = await session.submit_background_wake()
    assert wake.status == "ok"
    assert runtime.notices.user_kills == {}
    assert session.has_pending_background_wake() is False


@pytest.mark.asyncio
async def test_kill_promises_a_bubble_only_when_the_notice_can_be_delivered(tmp_path, monkeypatch):
    # `notice_expected` is the frontend's licence to stay quiet, so it may only
    # be true when the notice was stashed AND something will drain it: with
    # wake on, the doorbell rung above opens a wake turn; the run-switch case
    # stashed nothing at all.
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    session = AgentSession(runtime, background_wake=True)
    _stub_user_kill(monkeypatch)

    result = await session.kill_background_task("shell", "abc123def456")
    assert result.notice_expected is True

    async def dropped_stash(kind, task_id):
        from austere.app.runtime.task_control import UserKillCommandOutcome

        return UserKillCommandOutcome("ok", "killed background task 'abc'", notice_stashed=False)

    monkeypatch.setattr(runtime, "kill_background_task", dropped_stash)
    result = await session.kill_background_task("shell", "abc123def456")
    assert result.status == "ok"
    assert result.notice_expected is False


@pytest.mark.asyncio
async def test_kill_wakes_during_plan_mode(tmp_path, monkeypatch):
    # Entry drains existing completions; a later kill creates a new wake.
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    runtime.begin_plan_turn("plan something")
    assert fake.marked == ["abc123"]
    assert fake.pending(runtime.run.id) == ()
    assert "task 'abc123'" in _background_notice_texts(runtime)[0]
    assert session.has_pending_background_wake() is False  # already delivered

    _stub_user_kill(monkeypatch)
    result = await session.kill_background_task("shell", "abc123def456")

    assert result.status == "ok"
    assert session.has_pending_background_wake() is True


@pytest.mark.asyncio
async def test_subagent_completion_counts_as_pending_wake(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _install_subagent_completions(runtime, ("aaaabbbbcccc", "recon", _sub_outcome()))
    session = AgentSession(runtime, background_wake=True)

    assert session.has_pending_background_wake() is True

    result = await session.submit_background_wake()
    assert result.status == "ok"
    assert runtime.subagent_registry.tasks["aaaabbbbcccc"].notified is True
    assert session.has_pending_background_wake() is False


@pytest.mark.asyncio
async def test_bash_and_subagent_completions_wake_during_plan_mode(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [])
    session = AgentSession(runtime, background_wake=True)
    runtime.begin_plan_turn("plan something")

    assert session.has_pending_background_wake() is False
    # Arrivals after entry must trigger wakes, rather than being consumed by
    # begin_plan_turn before the test exercises the session's wake decision.
    fake.entries.append(_task_exit())
    assert session.has_pending_background_wake() is True
    result = await session.submit_background_wake()
    assert result.status == "ok"
    assert fake.marked == ["abc123"]
    assert "task 'abc123'" in _background_notice_texts(runtime)[0]
    assert session.has_pending_background_wake() is False
    assert session.plan_mode_active() is True

    registry = _install_subagent_completions(runtime, ("aaaabbbbcccc", "recon", _sub_outcome()))
    assert session.has_pending_background_wake() is True
    result = await session.submit_background_wake()
    assert result.status == "ok"
    assert registry.tasks["aaaabbbbcccc"].notified is True
    assert session.has_pending_background_wake() is False
    assert session.plan_mode_active() is True


@pytest.mark.asyncio
async def test_enable_background_wake_arms_subagent_completion_listener(tmp_path, monkeypatch):
    from austere.core.tools.implementations.subagent.background import SubagentTaskCompletion

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    registry = _install_subagent_completions(runtime)
    session = AgentSession(runtime, background_wake=True)

    async def _arm():
        session.enable_background_wake()

    await _arm()
    listener = registry._completion_listener
    assert callable(listener)

    # The listener rings the shared doorbell (same loop, no thread hop).
    session._wake_event.clear()
    listener(SubagentTaskCompletion(task_id="aaaabbbbcccc", task_brief="recon", outcome=_sub_outcome()))
    assert session._wake_event.is_set()
