from __future__ import annotations

import pytest

from app.config import ROLE_PROMPT
from app.runners_v2 import run_react_v2
from app.runtime_v2 import AgentRuntimeV2
from core.llm.base import StreamChunk
from core_v2.artifacts import Artifact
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


@pytest.mark.asyncio
async def test_runtime_v2_reuses_one_run_for_repl_session(monkeypatch):
    monkeypatch.setattr("app.runners_v2.on_event_v2", lambda event: None)
    monkeypatch.setattr("app.runners_v2.flush_markdown_stream", lambda: None)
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
