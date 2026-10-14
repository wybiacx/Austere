from __future__ import annotations

import asyncio

import pytest

from austere.app.repl import _handle_command
from austere.app.runtime import REMOVED_PLAN_NODES, AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.context.history_store import HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter
from austere.core.runtime.plan import (
    activate_plan_mode,
    get_plan_task,
    is_plan_active,
    normalize_plan_state,
)
from austere.core.runtime.run import Run
from austere.core.tools.implementations.plan_mode import (
    EXIT_PLAN_MODE_TOOL,
    WRITE_PLAN_TOOL,
)
from tests.helpers.plan_mode import (
    PlanFlowLLM,
    _plan_executor,
    _plan_provider,
    _runtime,
    _SilentReplUI,
)


def test_normalize_plan_state_clears_legacy_review_loop_state():
    run = Run(id="run_legacy", history=HistoryStore())
    run.state.data["plan"] = {
        "active": True,
        "status": "drafting",
        "plan_id": "abc",
        "request": "old task",
        "current": "Plan v1",
        "version": 1,
    }
    normalize_plan_state(run.state)
    assert is_plan_active(run.state) is False

    # The new shape passes through untouched.
    activate_plan_mode(run.state, "new task")
    normalize_plan_state(run.state)
    assert is_plan_active(run.state) is True
    assert get_plan_task(run.state) == "new task"


def test_can_resume_degrades_for_removed_plan_nodes(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.done = False
    for node in sorted(REMOVED_PLAN_NODES):
        runtime.run.state.current_node = node
        assert runtime.can_resume() is False
    runtime.run.state.current_node = "tools"
    assert runtime.can_resume() is True


def test_load_run_normalizes_legacy_plan_state(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("hello")
    runtime.run.state.data["plan"] = {"active": True, "status": "drafting", "current": "Plan v1"}
    runtime.run.state.current_node = "plan_draft"
    snapshot = runtime.save_run()

    runtime.load_run(snapshot.run_id)

    assert is_plan_active(runtime.run.state) is False
    assert runtime.can_resume() is False


def test_resume_warnings_flag_removed_plan_nodes(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    runtime.begin_turn("hello")
    runtime.run.state.current_node = "plan_review"
    snapshot = runtime.save_run()

    warnings = session._resume_warnings(snapshot)

    assert any("removed plan-mode subgraph" in warning for warning in warnings)


def test_plan_flow_works_with_memory_run_store(tmp_path):
    # An in-memory run store keeps run data off disk; the plan draft lands in
    # a lazily created temp root instead, so the flow is identical.
    from austere.core.persistence import InMemoryRunStore

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=InMemoryRunStore(),
        instructions=InstructionBundle(),
    )
    provider = _plan_provider(
        lambda: runtime.run.state.data,
        plan_files=runtime.plan_file_store,
        run_id=runtime.run.id,
    )
    activate_plan_mode(runtime.run.state, "task")

    wrote = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan v1"}))
    assert wrote.status == "ok"
    assert runtime.plan_file_store.read_text(runtime.run.id, "plan-1.md") == "Plan v1"
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert is_plan_active(runtime.run.state) is False


def test_bare_plan_exit_persists_across_reload(tmp_path):
    def make_runtime() -> AgentRuntimeV2:
        runtime = AgentRuntimeV2(
            llm_config={
                "provider": "chat_completions",
                "model_name": "test",
                "api_key": "not-needed",
                "base_url": "http://127.0.0.1/v1",
            },
            run_store_path=tmp_path / "runs",
            instructions=InstructionBundle(),
            autosave=True,
        )
        runtime.models.router = SingleModelRouter(PlanFlowLLM())
        runtime.tooling.executor = _plan_executor(runtime.run, plan_files=runtime.plan_file_store)
        return runtime

    runtime = make_runtime()
    session = AgentSession(runtime)
    runtime.begin_plan_turn("plan something")
    runtime.checkpoint_run(runtime.run)  # node-boundary autosave persisted active=True
    run_id = runtime.run.id

    result = session.exit_plan_mode()
    assert result.status == "ok"

    reloaded = make_runtime()
    reloaded.load_run(run_id)
    assert is_plan_active(reloaded.run.state) is False


@pytest.mark.asyncio
async def test_bare_plan_command_toggles_plan_mode_off(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    activate_plan_mode(runtime.run.state, "task")

    await _handle_command("/plan", session, _SilentReplUI())
    assert is_plan_active(runtime.run.state) is False

    # A second bare /plan is a harmless no-op.
    await _handle_command("/plan", session, _SilentReplUI())
    assert is_plan_active(runtime.run.state) is False


def test_session_status_reports_plan_mode(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    assert session.status().plan_active is False
    activate_plan_mode(runtime.run.state, "task")
    assert session.status().plan_active is True
    assert session.plan_mode_active() is True
