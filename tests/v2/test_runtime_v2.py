from __future__ import annotations

from pathlib import Path

import pytest

from app.config import ROLE_PROMPT
from app.runners_v2 import resume_react_v2, run_react_v2
from app.runtime_v2 import AgentRuntimeV2
from core_v2.artifacts import Artifact
from core_v2.llm import StreamChunk
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.providers.local import LocalToolProvider


@pytest.mark.asyncio
async def test_runtime_v2_injects_role_prompt_once_before_summary():
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.memory.append_message({"role": "user", "content": "hello"})

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.memory, node_id="llm", run_id="run-1")

    system_messages = [message for message in window.messages if message.get("role") == "system"]
    assert system_messages == [{"role": "system", "content": ROLE_PROMPT}]
    assert window.messages[1] == {"role": "user", "content": "hello"}


@pytest.mark.asyncio
async def test_runtime_v2_keeps_role_prompt_after_summary_compaction():
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.memory.append_summary("<summary>older conversation</summary>")
    runtime.memory.append_message({"role": "user", "content": "continue"})

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.memory, node_id="llm", run_id="run-1")

    assert window.messages[0] == {"role": "system", "content": ROLE_PROMPT}
    assert "<summary>older conversation</summary>" in window.messages[1]["content"]
    assert window.messages[2] == {"role": "user", "content": "continue"}


class FinalOnlyLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


def test_runtime_v2_default_run_store_is_under_home_austere():
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
    )

    assert runtime.run_store.root == Path.home() / ".austere"


@pytest.mark.asyncio
async def test_runtime_v2_reuses_one_run_for_repl_session(monkeypatch):
    monkeypatch.setattr("app.runners_v2.on_event_v2", lambda event: None)
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
    )
    runtime.llm = FinalOnlyLLM()
    runtime.executor = ToolExecutor(LocalToolProvider())

    first = await run_react_v2(runtime, "first")
    artifact = Artifact(name="first.txt", content="content")
    first.artifacts.put(artifact)
    second = await run_react_v2(runtime, "second")

    assert first is second is runtime.run
    assert second.artifacts.get(artifact.id) is artifact
    assert [step.node_id for step in second.state.steps] == ["gate", "llm", "gate", "llm"]


def test_runtime_v2_saves_and_loads_run_snapshot(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.memory.append_message({"role": "user", "content": "persist me"})

    snapshot = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    loaded = restored.load_run(snapshot.run_id)

    assert loaded.run_id == snapshot.run_id
    assert restored.run.id == runtime.run.id
    assert list(restored.memory.items())[0].content == {"role": "user", "content": "persist me"}
    assert [item.run_id for item in restored.list_saved_runs()] == [snapshot.run_id]


def test_runtime_v2_loads_latest_run_snapshot(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    runtime.memory.append_message({"role": "user", "content": "older"})
    older = runtime.save_run()

    runtime.clear_memory()
    runtime.memory.append_message({"role": "user", "content": "newer"})
    newer = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == newer.run_id
    assert loaded.run_id != older.run_id
    assert list(restored.memory.items())[0].content == {"role": "user", "content": "newer"}


@pytest.mark.asyncio
async def test_runtime_v2_autosaves_checkpoints(monkeypatch, tmp_path):
    monkeypatch.setattr("app.runners_v2.on_event_v2", lambda event: None)
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        autosave=True,
        run_store_path=tmp_path / "runs",
    )
    runtime.llm = FinalOnlyLLM()
    runtime.executor = ToolExecutor(LocalToolProvider())

    await run_react_v2(runtime, "persist automatically")

    loaded = runtime.run_store.load(runtime.run.id)
    assert loaded.state["done"] is True
    assert loaded.state["current_node"] is None


@pytest.mark.asyncio
async def test_runtime_v2_resumes_loaded_incomplete_run(monkeypatch, tmp_path):
    monkeypatch.setattr("app.runners_v2.on_event_v2", lambda event: None)
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    runtime.llm = FinalOnlyLLM()
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.memory.append_message({"role": "user", "content": "resume this"})
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    restored.llm = FinalOnlyLLM()
    restored.executor = ToolExecutor(LocalToolProvider())
    restored.load_run(saved.run_id)

    assert restored.can_resume() is True
    await resume_react_v2(restored)

    assert restored.run.state.done is True
    assert [step.node_id for step in restored.run.state.steps] == ["llm"]
