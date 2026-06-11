from __future__ import annotations

import asyncio
import time

import pytest

from austere.app import repl as repl_module
from austere.app.frontend import NullFrontend, StopSignal
from austere.app.repl import _handle_command, _print_exit_resume_hint, _refresh_context_status, _run_with_stop
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import RunsView
from austere.core.context.memory_store import MemoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.runtime.human import HumanStateKey
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput
from austere.core.tools.call import ToolCall
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


def _runtime(tmp_path) -> AgentRuntimeV2:
    return AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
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


class RecordingFrontend(NullFrontend):
    def __init__(self):
        self.info_messages: list[str] = []
        self.error_messages: list[str] = []
        self.status: dict[str, object] = {}

    def print_info(self, message: str) -> None:
        self.info_messages.append(message)

    def print_error(self, message: str) -> None:
        self.error_messages.append(message)

    def set_status(self, **kwargs) -> None:
        self.status.update(kwargs)


class SelectingFrontend(RecordingFrontend):
    def __init__(self, selected_run_id: str | None):
        super().__init__()
        self.selected_run_id = selected_run_id
        self.selection_view: RunsView | None = None

    async def request_run_selection(self, view: RunsView) -> str | None:
        self.selection_view = view
        return self.selected_run_id


def test_print_exit_resume_hint_includes_runtime_resume_command_base(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.id = "run-hint"
    runtime.resume_command_base = ("austere", "--run-store", "sqlite", "--run-store-path", str(tmp_path / "runs"))
    frontend = RecordingFrontend()

    _print_exit_resume_hint(runtime, frontend)

    expected_resume = f"austere --run-store sqlite --run-store-path {tmp_path / 'runs'} --resume run-hint"
    assert frontend.info_messages == [
        "Goodbye. You can resume this run with:",
        expected_resume,
    ]


def test_refresh_context_status_uses_stats_view_values(tmp_path):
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
    frontend = RecordingFrontend()

    _refresh_context_status(runtime, frontend)

    assert frontend.status == {
        "context_tokens": 75,
        "context_limit_tokens": 160000,
        "context_overflow_tokens": 15,
    }


@pytest.mark.asyncio
async def test_bare_exit_command_exits(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingFrontend()

    result = await _handle_command("exit", runtime, frontend)

    assert result == "exit"
    assert frontend.info_messages[0] == "Goodbye. You can resume this run with:"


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


@pytest.mark.asyncio
async def test_resume_command_without_id_resumes_current_run_before_saved_selection(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.memory.append_message({"role": "user", "content": "saved"})
    saved = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "llm"
    frontend = SelectingFrontend(saved.run_id)
    resumed = False

    async def fake_resume(runtime_arg, frontend_arg):
        nonlocal resumed
        resumed = True
        assert runtime_arg is runtime
        assert frontend_arg is frontend

    monkeypatch.setattr(repl_module, "resume_react_v2", fake_resume)

    await _handle_command("/resume", runtime, frontend)

    assert resumed is True
    assert frontend.selection_view is None
    assert runtime.run.id != saved.run_id


@pytest.mark.asyncio
async def test_resume_command_without_id_selects_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.memory.append_message({"role": "user", "content": "older"})
    older = saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.run = Run(id="unresumable-run", memory=MemoryStore())
    saved_runtime.memory = saved_runtime.run.memory
    saved_runtime.memory.append_message({"role": "user", "content": "saved without node"})
    saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.run = Run(id="done-run", memory=MemoryStore())
    saved_runtime.memory = saved_runtime.run.memory
    saved_runtime.run.state.done = True
    saved_runtime.memory.append_message({"role": "user", "content": "done"})
    saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.run = Run(id="newer-run", memory=MemoryStore())
    saved_runtime.memory = saved_runtime.run.memory
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.memory.append_message({"role": "user", "content": "newer"})
    newer = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    frontend = SelectingFrontend(newer.run_id)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == [newer.run_id, older.run_id]
    assert runtime.run.id == newer.run_id
    assert list(runtime.memory.items())[0].content == {"role": "user", "content": "newer"}


@pytest.mark.asyncio
async def test_resume_command_without_id_shows_only_current_workspace_runs(tmp_path):
    saved_workspace = tmp_path / "saved"
    current_workspace = tmp_path / "current"
    saved_workspace.mkdir()
    current_workspace.mkdir()
    other_runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
        instructions=InstructionBundle(),
    )
    other_runtime.run.state.current_node = "human"
    other_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    other_runtime.memory.append_message({"role": "user", "content": "elsewhere"})
    other_runtime.save_run()

    current_runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    current_runtime.run.state.current_node = "human"
    current_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    current_runtime.memory.append_message({"role": "user", "content": "current"})
    current = current_runtime.save_run()

    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    frontend = SelectingFrontend(current.run_id)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == [current.run_id]
    assert runtime.run.id == current.run_id


@pytest.mark.asyncio
async def test_resume_command_without_resumable_runs_reports_empty(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.done = True
    saved_runtime.memory.append_message({"role": "user", "content": "done"})
    saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    frontend = SelectingFrontend(None)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is None
    assert (
        "no saved incomplete or waiting runs to resume. Use /resume <run_id> or /resume latest."
        in frontend.info_messages
    )


@pytest.mark.asyncio
async def test_resume_latest_reports_workspace_fallback(tmp_path):
    saved_workspace = tmp_path / "saved"
    current_workspace = tmp_path / "current"
    saved_workspace.mkdir()
    current_workspace.mkdir()
    saved_runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
        instructions=InstructionBundle(),
    )
    saved_runtime.memory.append_message({"role": "user", "content": "saved elsewhere"})
    saved = saved_runtime.save_run()

    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    frontend = RecordingFrontend()

    await _handle_command("/resume latest", runtime, frontend)

    assert runtime.run.id == saved.run_id
    assert any("no saved run matched the current workspace" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_resume_command_reports_pending_tool_availability_warning(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "tools"
    saved_runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_missing", name="missing_tool", arguments="{}"),
    ]
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    runtime.executor = ToolExecutor(LocalToolProvider())
    frontend = RecordingFrontend()

    await _handle_command(f"/resume {snapshot.run_id}", runtime, frontend)

    assert any("missing_tool" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_delete_run_command_deletes_specific_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.memory.append_message({"role": "user", "content": "delete me"})
    snapshot = saved_runtime.save_run()
    frontend = RecordingFrontend()

    await _handle_command(f"/delete-run {snapshot.run_id}", saved_runtime, frontend)

    with pytest.raises(FileNotFoundError):
        saved_runtime.load_run(snapshot.run_id)
    assert f"deleted run: {snapshot.run_id}" in frontend.info_messages


@pytest.mark.asyncio
async def test_delete_run_command_rejects_latest_alias(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingFrontend()

    await _handle_command("/delete-run latest", runtime, frontend)

    assert "usage: /delete-run <run_id>" in frontend.info_messages


@pytest.mark.asyncio
async def test_prune_runs_done_deletes_only_completed_runs(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.done = True
    done = runtime.save_run()
    runtime.run = Run(id="waiting-run", memory=MemoryStore())
    runtime.memory = runtime.run.memory
    runtime.run.state.current_node = "human"
    waiting = runtime.save_run()
    frontend = RecordingFrontend()

    await _handle_command("/prune-runs --done", runtime, frontend)

    assert [record.run_id for record in runtime.list_saved_run_records()] == [waiting.run_id]
    assert "deleted 1 completed run(s)." in frontend.info_messages
    with pytest.raises(FileNotFoundError):
        runtime.load_run(done.run_id)
