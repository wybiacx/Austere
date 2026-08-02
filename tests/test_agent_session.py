from __future__ import annotations

import asyncio

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.persistence import restore_run
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.step import Step, StepOutput
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import ApprovalMode, PolicyDecision, PolicyRule, PolicySet
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.core.tools.providers.local import LocalToolProvider


class _FinalOnlyLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class _BlockingLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        await asyncio.sleep(30)
        if False:
            yield StreamChunk(delta_type="done")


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
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    runtime.model_router = SingleModelRouter(_FinalOnlyLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())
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
    assert session.cycle_approval_mode() == ApprovalMode.AUTO_EDITS
    assert runtime.policy.approval_mode == ApprovalMode.AUTO_EDITS
    session.set_approval_mode(ApprovalMode.AUTO)
    assert runtime.policy.approval_mode == ApprovalMode.AUTO


@pytest.mark.asyncio
async def test_request_stop_cancels_active_turn(tmp_path):
    runtime = _runtime(tmp_path)
    blocking = _BlockingLLM()
    runtime.model_router = SingleModelRouter(blocking)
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
async def test_turn_finished_event_emitted_and_persisted_on_ok_turn(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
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
async def test_turn_finished_event_marks_error_outcome(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.model_router = SingleModelRouter(_ExplodingLLM())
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
    runtime.model_router = SingleModelRouter(_ToolThenFinalLLM())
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

    runtime.executor = ToolExecutor(provider, policy=policy, approval_callback=cancel_to_human)
    session = AgentSession(runtime)

    result = await session.submit_message("run echo")

    assert result.status == "ok"
    assert runtime.run.state.current_node == "human"
    # 真实图确实产生了带非空 outcome 的 human pause step。
    turn_outcomes = [step.output.outcome for step in runtime.run.state.steps if step.output.outcome]
    assert "approval_canceled" in turn_outcomes
    assert "await_human" in turn_outcomes
    assert [event.payload["outcome"] for event in _turn_finished_events(runtime.run)] == ["canceled"]
