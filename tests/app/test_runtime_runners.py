from __future__ import annotations

import pytest

from austere.app.runners import resume_react_v2, run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.artifacts import Artifact
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.runtime.human import HumanStateKey, is_awaiting_human
from austere.core.runtime.interrupts import (
    InterruptStateKey,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.runtime import FinalOnlyLLM


class CalculatorLoopLLM:
    """Always emits a calculator tool_call so the gate->llm->tools->gate loop
    never pauses. With a tight max_auto_steps this trips RuntimeError after
    a few graph steps."""

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_loop")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="calculator")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"expression": "1+1"}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_runtime_v2_reuses_one_run_for_repl_session(monkeypatch):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
    )
    runtime.models.router = SingleModelRouter(FinalOnlyLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())

    first = await run_react_v2(runtime, "first")
    artifact = Artifact(name="first.txt", content="content")
    first.artifacts.put(artifact)
    second = await run_react_v2(runtime, "second")

    assert first is second is runtime.run
    assert second.artifacts.get(artifact.id) is artifact
    assert [step.node_id for step in second.state.steps] == [
        "gate",
        "llm",
        "human",
        "human",
        "gate",
        "llm",
        "human",
    ]
    assert second.state.current_node == "human"
    assert is_awaiting_human(second.state) is True


@pytest.mark.asyncio
async def test_runtime_v2_autosaves_checkpoints(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        autosave=True,
        run_store_path=tmp_path / "runs",
    )
    runtime.models.router = SingleModelRouter(FinalOnlyLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())

    await run_react_v2(runtime, "persist automatically")

    loaded = runtime.run_store.load(runtime.run.id)
    assert loaded.state["done"] is False
    assert loaded.state["current_node"] == "human"
    assert loaded.state["data"][HumanStateKey.AWAITING_HUMAN.value] is True


@pytest.mark.asyncio
async def test_runtime_v2_resumes_loaded_incomplete_run(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.models.router = SingleModelRouter(FinalOnlyLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "resume this"}))
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    restored.models.router = SingleModelRouter(FinalOnlyLLM())
    restored.tooling.executor = ToolExecutor(LocalToolProvider())
    restored.load_run(saved.run_id)

    assert restored.can_resume() is True
    await resume_react_v2(restored)

    assert restored.run.state.done is False
    assert restored.run.state.current_node == "human"
    assert is_awaiting_human(restored.run.state) is True
    assert [step.node_id for step in restored.run.state.steps] == ["llm", "human"]


@pytest.mark.asyncio
async def test_run_react_v2_writes_cancel_reason_on_max_auto_steps(monkeypatch):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        max_auto_steps=4,
    )
    runtime.models.router = SingleModelRouter(CalculatorLoopLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await run_react_v2(runtime, "go")

    reason = runtime.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
    assert reason is not None
    assert "max_auto_steps limit (4)" in reason


@pytest.mark.asyncio
async def test_run_react_v2_autosaves_cancel_reason_on_max_auto_steps(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        max_auto_steps=4,
        autosave=True,
        run_store_path=tmp_path / "runs",
    )
    runtime.models.router = SingleModelRouter(CalculatorLoopLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await run_react_v2(runtime, "go")

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    restored.load_run(runtime.run.id)

    reason = restored.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
    assert reason is not None
    assert "max_auto_steps limit (4)" in reason
    assert "paused, stopped, or completed" in reason
