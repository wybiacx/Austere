from __future__ import annotations

import asyncio

import pytest

from austere.app import repl as repl_module
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession, SessionCommandResult, StopSignal
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.repl_commands import (
    PromptingReplUI,
    StopReplUI,
    _handle_command,
    _message_texts,
    _runtime,
)


class BlockingReactLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        await asyncio.sleep(30)
        yield StreamChunk(delta_type="text", text="unreachable")


class CleanupReplUI:
    def __init__(self):
        self.cleaned_up = asyncio.Event()

    async def wait_for_stop_signal(self) -> None:
        try:
            await asyncio.sleep(30)
        finally:
            self.cleaned_up.set()


class FailingStopReplUI:
    async def wait_for_stop_signal(self) -> None:
        raise RuntimeError("stop listener failed")


class StopPromptingReplUI(PromptingReplUI):
    def __init__(self, answers: list[str], started: asyncio.Event):
        super().__init__(answers)
        self.started = started

    async def wait_for_stop_signal(self) -> StopSignal:
        await self.started.wait()
        return StopSignal(reason="test stop signal")


@pytest.mark.asyncio
async def test_run_with_stop_marks_user_stop_and_cancels_turn(tmp_path):
    runtime = _runtime(tmp_path)
    llm = BlockingReactLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    session = AgentSession(runtime)
    frontend = StopReplUI(llm.started)

    result = await repl_module._run_with_stop(session, frontend, lambda: session.submit_message("hello"))

    assert result is not None
    assert result.status == "stopped"
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"


@pytest.mark.asyncio
async def test_run_with_stop_autosave_clears_transient_user_stop(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    llm = BlockingReactLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    session = AgentSession(runtime)
    frontend = StopReplUI(llm.started)

    result = await repl_module._run_with_stop(session, frontend, lambda: session.submit_message("hello"))

    assert result is not None
    assert result.status == "stopped"
    restored = _runtime(tmp_path)
    restored.load_run(runtime.run.id)

    assert InterruptStateKey.USER_STOP_REQUESTED.value not in restored.run.state.data
    assert restored.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"


@pytest.mark.asyncio
async def test_run_with_stop_waits_for_stop_listener_cleanup(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    frontend = CleanupReplUI()

    async def short_turn():
        return SessionCommandResult("ok", "done", runtime.run)

    result = await repl_module._run_with_stop(session, frontend, short_turn)

    assert result == SessionCommandResult("ok", "done", runtime.run)
    assert frontend.cleaned_up.is_set()


@pytest.mark.asyncio
async def test_run_with_stop_propagates_stop_listener_failure(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    frontend = FailingStopReplUI()
    turn_cancelled = asyncio.Event()

    async def long_turn():
        try:
            await asyncio.sleep(30)
        finally:
            turn_cancelled.set()
        return SessionCommandResult("ok", run=runtime.run)

    with pytest.raises(RuntimeError, match="stop listener failed"):
        await repl_module._run_with_stop(session, frontend, long_turn)

    assert turn_cancelled.is_set()
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data


@pytest.mark.asyncio
async def test_repl_message_stop_prints_no_extra_line(tmp_path):
    # 停止的用户反馈由 TUI 的 turn done 标记（"✕ stopped"）承担，app 层不再
    # 额外打一行——只剩退出提示。
    runtime = _runtime(tmp_path)
    llm = BlockingReactLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    session = AgentSession(runtime)
    frontend = StopPromptingReplUI(["hello", "/exit"], llm.started)

    await repl_module.repl_v2(session, frontend)

    assert not any("stopped" in message for message in frontend.info_messages)
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"


@pytest.mark.asyncio
async def test_plan_command_stop_prints_no_extra_line(tmp_path):
    runtime = _runtime(tmp_path)
    llm = BlockingReactLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    frontend = StopReplUI(llm.started)

    await _handle_command("@planner make a plan", runtime, frontend)

    assert frontend.info_messages == []
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"


@pytest.mark.asyncio
async def test_skill_command_can_be_stopped(tmp_path):
    skill_dir = tmp_path / ".austere" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\ndescription: demo skill\n---\nFollow these steps.",
        encoding="utf-8",
    )
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=tmp_path,
        instructions=InstructionBundle(),
    )
    llm = BlockingReactLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    frontend = StopReplUI(llm.started)

    await _handle_command("/skill demo do it", runtime, frontend)

    assert frontend.info_messages == []
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data
    assert _message_texts(runtime.history)
