from __future__ import annotations

import asyncio

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.step import Step, StepOutput
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import ApprovalMode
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
    assert session.cycle_approval_mode() == ApprovalMode.FS_AUTO
    assert runtime.policy.approval_mode == ApprovalMode.FS_AUTO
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
