from __future__ import annotations

import asyncio
import time

import pytest

from austere.app.frontend import NullFrontend, StopSignal
from austere.app.repl import _handle_command, _run_with_stop
from austere.app.runtime import AgentRuntimeV2
from austere.core.context.memory_store import MemoryStore
from austere.core.instructions import InstructionBundle
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.run import Run


def _runtime(tmp_path) -> AgentRuntimeV2:
    return AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )


class StopFrontend(NullFrontend):
    def __init__(self, started: asyncio.Event):
        self.started = started
        self.info_messages: list[str] = []

    async def wait_for_stop_signal(self) -> StopSignal:
        await self.started.wait()
        return StopSignal(reason="test stop signal")

    def print_info(self, message: str) -> None:
        self.info_messages.append(message)


class CleanupFrontend(NullFrontend):
    def __init__(self):
        self.cleaned_up = asyncio.Event()

    async def wait_for_stop_signal(self) -> None:
        try:
            await asyncio.sleep(30)
        finally:
            self.cleaned_up.set()


class FailingStopFrontend(NullFrontend):
    async def wait_for_stop_signal(self) -> None:
        raise RuntimeError("stop listener failed")


@pytest.mark.asyncio
async def test_run_with_stop_marks_user_stop_and_cancels_turn(tmp_path):
    runtime = _runtime(tmp_path)
    started = asyncio.Event()
    frontend = StopFrontend(started)

    async def long_turn():
        started.set()
        await asyncio.sleep(30)

    await _run_with_stop(runtime, frontend, long_turn)

    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"
    assert "stopped current turn." in frontend.info_messages


@pytest.mark.asyncio
async def test_run_with_stop_autosave_clears_transient_user_stop(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    started = asyncio.Event()
    frontend = StopFrontend(started)

    async def long_turn():
        started.set()
        await asyncio.sleep(30)

    await _run_with_stop(runtime, frontend, long_turn)

    restored = _runtime(tmp_path)
    restored.load_run(runtime.run.id)

    assert InterruptStateKey.USER_STOP_REQUESTED.value not in restored.run.state.data
    assert restored.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"


@pytest.mark.asyncio
async def test_run_with_stop_waits_for_stop_listener_cleanup(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = CleanupFrontend()

    async def short_turn():
        return "done"

    result = await _run_with_stop(runtime, frontend, short_turn)

    assert result == "done"
    assert frontend.cleaned_up.is_set()


@pytest.mark.asyncio
async def test_run_with_stop_propagates_stop_listener_failure(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = FailingStopFrontend()
    turn_cancelled = asyncio.Event()

    async def long_turn():
        try:
            await asyncio.sleep(30)
        finally:
            turn_cancelled.set()

    with pytest.raises(RuntimeError, match="stop listener failed"):
        await _run_with_stop(runtime, frontend, long_turn)

    assert turn_cancelled.is_set()
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data


@pytest.mark.asyncio
async def test_resume_command_with_run_id_loads_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.memory.append_message({"role": "user", "content": "saved"})
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command(f"/resume {snapshot.run_id}", runtime, NullFrontend())

    assert runtime.run.id == snapshot.run_id
    assert list(runtime.memory.items())[0].content == {"role": "user", "content": "saved"}


@pytest.mark.asyncio
async def test_resume_command_latest_loads_latest_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.memory.append_message({"role": "user", "content": "older"})
    saved_runtime.save_run()
    time.sleep(0.001)
    saved_runtime.run = Run(id="newer-run", memory=MemoryStore())
    saved_runtime.memory = saved_runtime.run.memory
    saved_runtime.memory.append_message({"role": "user", "content": "newer"})
    newer = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command("/resume latest", runtime, NullFrontend())

    assert runtime.run.id == newer.run_id
    assert list(runtime.memory.items())[0].content == {"role": "user", "content": "newer"}
