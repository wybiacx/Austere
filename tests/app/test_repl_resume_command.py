from __future__ import annotations

import time

import pytest

from austere.app import repl as repl_module
from austere.app.runtime import MANUAL_COMPACT_GRAPH, RESUME_GRAPH_KEY, AgentRuntimeV2
from austere.app.session import AgentSession, SessionCommandResult
from austere.app.views import RunsView
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.runtime.human import HumanStateKey, is_waiting_for_human
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.repl_commands import (
    CompactOnlyLLM,
    RecordingReplUI,
    SinglePromptReplUI,
    _handle_command,
    _install_compact_llm,
    _message_texts,
    _runtime,
)


class SelectingReplUI(RecordingReplUI):
    def __init__(self, selected_run_id: str | None):
        super().__init__()
        self.selected_run_id = selected_run_id
        self.selection_view: RunsView | None = None

    async def select_run(self, view: RunsView) -> str | None:
        self.selection_view = view
        return self.selected_run_id


@pytest.mark.asyncio
async def test_resume_command_with_run_id_loads_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command(f"/resume {snapshot.run_id}", runtime, RecordingReplUI())

    assert runtime.run.id == snapshot.run_id
    assert _message_texts(runtime.history) == ["saved"]


@pytest.mark.asyncio
async def test_resume_command_with_run_id_continues_resumable_run(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    saved_runtime.run.state.current_node = "llm"
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    resumed = False

    async def fake_resume_current(self):
        nonlocal resumed
        resumed = True
        assert self.runtime.run.id == snapshot.run_id
        return SessionCommandResult("ok", "resumed", self.runtime.run)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume_current)

    frontend = RecordingReplUI()
    await _handle_command(f"/resume {snapshot.run_id}", runtime, frontend)

    assert runtime.run.id == snapshot.run_id
    assert resumed is True
    assert frontend.info_messages == ["resumed"]


@pytest.mark.asyncio
async def test_resume_command_waiting_run_prints_no_status_lines(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()

    await _handle_command(f"/resume {snapshot.run_id}", runtime, frontend)

    assert runtime.run.id == snapshot.run_id
    assert is_waiting_for_human(runtime.run.state) is True
    assert frontend.info_messages == []
    assert frontend.error_messages == []


@pytest.mark.asyncio
async def test_repl_resume_startup_continues_resumable_run(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    saved_runtime.run.state.current_node = "llm"
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    resumed = False

    async def fake_resume_current(self):
        nonlocal resumed
        resumed = True
        assert self.runtime.run.id == snapshot.run_id
        return SessionCommandResult("ok", "resumed", self.runtime.run)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume_current)

    await repl_module.repl_v2(session, SinglePromptReplUI("/exit"), resume_run_id=snapshot.run_id)

    assert runtime.run.id == snapshot.run_id
    assert resumed is True


@pytest.mark.asyncio
async def test_resume_command_latest_loads_latest_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "older"}))
    saved_runtime.save_run()
    time.sleep(0.001)
    saved_runtime.slot.replace(Run(id="newer-run", history=HistoryStore()))
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "newer"}))
    newer = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command("/resume latest", runtime, RecordingReplUI())

    assert runtime.run.id == newer.run_id
    assert _message_texts(runtime.history) == ["newer"]


@pytest.mark.asyncio
async def test_resume_command_without_id_resumes_current_run_before_saved_selection(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    saved = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "llm"
    frontend = SelectingReplUI(saved.run_id)
    resumed = False

    async def fake_resume(self):
        nonlocal resumed
        resumed = True
        assert self.runtime is runtime
        return SessionCommandResult("ok", run=self.runtime.run)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume)

    await _handle_command("/resume", runtime, frontend)

    assert resumed is True
    assert frontend.selection_view is None
    assert runtime.run.id != saved.run_id


@pytest.mark.asyncio
async def test_resume_command_dispatches_manual_compact_run(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "compact"
    runtime.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    frontend = RecordingReplUI()
    manual_resumed = False
    react_resumed = False

    async def fake_manual_resume(self):
        nonlocal manual_resumed
        manual_resumed = True
        assert self.runtime is runtime
        return SessionCommandResult("ok", run=self.runtime.run)

    async def fake_react_resume(self):
        nonlocal react_resumed
        react_resumed = True
        return SessionCommandResult("ok", run=self.runtime.run)

    async def fake_resume_current(self):
        if self.runtime.is_resume_graph(MANUAL_COMPACT_GRAPH):
            return await fake_manual_resume(self)
        return await fake_react_resume(self)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume_current)

    await _handle_command("/resume", runtime, frontend)

    assert manual_resumed is True
    assert react_resumed is False


@pytest.mark.asyncio
async def test_resume_command_continues_manual_compact_to_human(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing"}))
    runtime.run.state.current_node = "compact"
    runtime.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    llm = CompactOnlyLLM("resumed manual compact")
    _install_compact_llm(runtime, llm)

    await _handle_command("/resume", runtime, RecordingReplUI())

    assert [step.node_id for step in runtime.run.state.steps] == ["compact", "human"]
    assert [item.content for item in runtime.history.items(kind=HistoryItemKind.SUMMARY)] == ["resumed manual compact"]
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is False
    assert llm.modes == ["compact"]


@pytest.mark.asyncio
async def test_resume_command_without_id_selects_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "older"}))
    older = saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.slot.replace(Run(id="unresumable-run", history=HistoryStore()))
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved without node"}))
    saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.slot.replace(Run(id="done-run", history=HistoryStore()))
    saved_runtime.run.state.done = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "done"}))
    saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.slot.replace(Run(id="newer-run", history=HistoryStore()))
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "newer"}))
    newer = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    frontend = SelectingReplUI(newer.run_id)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == [
        newer.run_id,
        "done-run",
        "unresumable-run",
        older.run_id,
    ]
    assert runtime.run.id == newer.run_id
    assert _message_texts(runtime.history) == ["newer"]


@pytest.mark.asyncio
async def test_resume_command_without_id_lists_more_than_one_page(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_ids: list[str] = []
    for index in range(7):
        saved_runtime.slot.replace(Run(id=f"run-{index}", history=HistoryStore()))
        saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": f"run {index}"}))
        saved_ids.append(saved_runtime.save_run().run_id)

    runtime = _runtime(tmp_path)
    frontend = SelectingReplUI("run-6")

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == list(reversed(saved_ids))
    assert runtime.run.id == "run-6"


@pytest.mark.asyncio
async def test_resume_command_without_id_loads_done_run_without_resuming(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.slot.replace(Run(id="done-run", history=HistoryStore()))
    saved_runtime.run.state.done = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "done"}))
    saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    async def fail_resume_current(self):
        raise AssertionError("done run should load without auto-resume")

    monkeypatch.setattr(AgentSession, "resume_current", fail_resume_current)
    frontend = SelectingReplUI("done-run")

    await _handle_command("/resume", runtime, frontend)

    assert runtime.run.id == "done-run"
    assert _message_texts(runtime.history) == ["done"]


@pytest.mark.asyncio
async def test_resume_command_without_id_shows_only_current_workspace_runs(tmp_path):
    saved_workspace = tmp_path / "saved"
    current_workspace = tmp_path / "current"
    saved_workspace.mkdir()
    current_workspace.mkdir()
    other_runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
        instructions=InstructionBundle(),
    )
    other_runtime.run.state.current_node = "human"
    other_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    other_runtime.history.append_message(llm_from_dict({"role": "user", "content": "elsewhere"}))
    other_runtime.save_run()

    current_runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    current_runtime.run.state.current_node = "human"
    current_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    current_runtime.history.append_message(llm_from_dict({"role": "user", "content": "current"}))
    current = current_runtime.save_run()

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    frontend = SelectingReplUI(current.run_id)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == [current.run_id]
    assert runtime.run.id == current.run_id


@pytest.mark.asyncio
async def test_resume_command_without_saved_runs_reports_empty(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = SelectingReplUI(None)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is None
    assert "no saved runs to load or resume. Use /resume <run_id> if you know the id." in frontend.info_messages


@pytest.mark.asyncio
async def test_resume_latest_reports_workspace_fallback(tmp_path):
    saved_workspace = tmp_path / "saved"
    current_workspace = tmp_path / "current"
    saved_workspace.mkdir()
    current_workspace.mkdir()
    saved_runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
        instructions=InstructionBundle(),
    )
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved elsewhere"}))
    saved = saved_runtime.save_run()

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    frontend = RecordingReplUI()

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
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    frontend = RecordingReplUI()

    await _handle_command(f"/resume {snapshot.run_id}", runtime, frontend)

    assert any("missing_tool" in message for message in frontend.info_messages)
