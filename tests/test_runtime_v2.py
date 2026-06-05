from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from austere.app.config import ROLE_PROMPT
from austere.app.runners import resume_react_v2, run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.agents import build_react_graph
from austere.core.artifacts import Artifact
from austere.core.context.memory_store import ItemKind
from austere.core.context.window import ContextWindow
from austere.core.instructions import InstructionBundle
from austere.core.llm import StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.orchestration.nodes.llm_struct_node import LLMStructNode
from austere.core.prompts.catalog import REACT_FINAL_ANSWER_PROMPT, REACT_IDENTITY_PROMPT
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import HumanStateKey, is_awaiting_human
from austere.core.runtime.interrupts import (
    InterruptMessage,
    InterruptReason,
    InterruptStateKey,
)
from austere.core.tools.call import ToolCall
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.providers.mcp import MCPServerConfig


@pytest.mark.asyncio
async def test_runtime_v2_injects_role_prompt_once_before_summary():
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        instructions=InstructionBundle(),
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
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.memory.append_summary("<summary>older conversation</summary>")
    runtime.memory.append_message({"role": "user", "content": "continue"})

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.memory, node_id="llm", run_id="run-1")

    assert window.messages[0] == {"role": "system", "content": ROLE_PROMPT}
    assert "<summary>older conversation</summary>" in window.messages[1]["content"]
    assert window.messages[2] == {"role": "user", "content": "continue"}


@pytest.mark.asyncio
async def test_runtime_v2_injects_environment_and_project_instructions(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Project rule: keep CLI stable.", encoding="utf-8")
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.memory.append_message({"role": "user", "content": "hello"})

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.memory, node_id="llm", run_id="run-1")

    system_messages = [message for message in window.messages if message.get("role") == "system"]
    assert len(system_messages) == 1
    system = system_messages[0]["content"]
    assert REACT_IDENTITY_PROMPT in system
    assert REACT_FINAL_ANSWER_PROMPT in system
    assert "Environment:" in system
    assert f"cwd: {tmp_path.resolve(strict=False)}" in system
    assert "Project rule: keep CLI stable." in system
    assert "not-needed" not in system
    assert window.messages[1] == {"role": "user", "content": "hello"}


def test_runtime_v2_marks_execution_tools_only_when_configured(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=True,
        mcp_mode="sandbox",
        mcp_servers=["safe"],
        instruction_cwd=tmp_path,
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert "mcp: enabled (sandbox)" in rendered
    assert "shell env:" not in rendered


def test_runtime_v2_marks_shell_env_when_execution_server_configured(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=True,
        mcp_mode="host",
        mcp_servers=["safe", "bash"],
        minimal_env=True,
        env_allow=["PATH"],
        instruction_cwd=tmp_path,
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert "mcp: enabled (host)" in rendered
    assert "shell env: minimal" in rendered
    assert "shell env allowlist additions: PATH" in rendered


def test_runtime_v2_execution_trust_active_reflects_server_args(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=True,
        mcp_mode="host",
        instruction_cwd=tmp_path,
    )

    # No configs resolved yet (pre-start) → not trusted.
    assert runtime.execution_trust_active() is False

    base = {"command": "python", "default_risk": RiskLevel.RUNS_CODE}
    # Derived from the actual --trust arg on the execution server, not any flag.
    runtime._active_configs = [
        MCPServerConfig(name="safe", args=["-m", "safe"], **base),
        MCPServerConfig(name="bash", args=["-m", "bash", "--mode", "host"], **base),
    ]
    assert runtime.execution_trust_active() is False

    runtime._active_configs = [
        MCPServerConfig(name="bash", args=["-m", "bash", "--mode", "host", "--trust"], **base),
    ]
    assert runtime.execution_trust_active() is True

    # --trust on a non-execution server must not flip the indicator.
    runtime._active_configs = [
        MCPServerConfig(name="safe", args=["-m", "safe", "--trust"], **base),
    ]
    assert runtime.execution_trust_active() is False


class FinalOnlyLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class SlowStreamingLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="partial")
        self.started.set()
        await asyncio.sleep(30)


class SlowNoTextLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        await asyncio.sleep(30)
        if False:
            yield StreamChunk(delta_type="done")


class RecordingStructLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls.append((messages, tools, kwargs))
        yield StreamChunk(delta_type="text", text='{"ok":true}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


def test_runtime_v2_default_run_store_is_under_home_austere():
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
    )

    assert runtime.run_store.root == Path.home() / ".austere"


@pytest.mark.asyncio
async def test_llm_node_user_stop_suppresses_partial_message():
    runtime = _make_runtime()
    llm = SlowStreamingLLM()
    node = LLMNode("llm", llm)
    events = []
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.memory, node_id="llm", run_id=runtime.run.id),
        memory=runtime.memory,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    task = asyncio.create_task(node.run(ctx))
    await llm.started.wait()
    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    task.cancel()

    result = await task

    assert result.stop is True
    assert len(result.messages) == 1
    message = result.messages[0]
    assert message["role"] == "assistant"
    assert message["content"] == f"partial\n\n{InterruptMessage.USER_STOP.value}"
    assert result.message_metadata == {
        0: {
            "interrupted": True,
            "partial": True,
            "reason": InterruptReason.USER_STOP.value,
            "canceled_by": "user",
        }
    }
    assert result.output_text == "partial"


@pytest.mark.asyncio
async def test_llm_struct_node_requests_json_object_response_format():
    runtime = _make_runtime()
    llm = RecordingStructLLM()
    node = LLMStructNode("plan_draft", llm)
    events = []
    ctx = NodeContext(
        window=ContextWindow(messages=[{"role": "system", "content": "Return JSON."}]),
        memory=runtime.memory,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    result = await node.run(ctx)

    assert result.output_text == '{"ok":true}'
    assert llm.calls[0][2]["response_format"] == {"type": "json_object"}
    assert [kind for kind, _payload in events if kind in {EventKind.TEXT_DELTA, EventKind.CONTENT}] == []


@pytest.mark.asyncio
async def test_llm_node_user_stop_without_text_records_interruption_message():
    runtime = _make_runtime()
    llm = SlowNoTextLLM()
    node = LLMNode("llm", llm)
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.memory, node_id="llm", run_id=runtime.run.id),
        memory=runtime.memory,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    task = asyncio.create_task(node.run(ctx))
    await llm.started.wait()
    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    task.cancel()

    result = await task

    assert result.stop is True
    assert result.messages == [{"role": "assistant", "content": InterruptMessage.USER_STOP.value}]
    assert result.message_metadata == {
        0: {
            "interrupted": True,
            "partial": False,
            "reason": InterruptReason.USER_STOP.value,
            "canceled_by": "user",
        }
    }
    assert result.output_text == ""


@pytest.mark.asyncio
async def test_interrupted_message_metadata_is_persisted():
    runtime = _make_runtime()
    llm = SlowStreamingLLM()
    runtime.llm = llm
    runtime.begin_turn("start")
    graph = build_react_graph(runtime.llm, runtime.executor)
    engine = GraphEngine(max_auto_steps=runtime.max_auto_steps)

    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "frontend stop signal"
    task = asyncio.create_task(engine.run(graph, runtime.run))
    await llm.started.wait()
    task.cancel()
    await task

    messages = [item for item in runtime.memory.items(kind=ItemKind.MESSAGE)]
    interrupted = messages[-1]

    assert interrupted.content["role"] == "assistant"
    assert interrupted.metadata["interrupted"] is True
    assert interrupted.metadata["partial"] is True
    assert interrupted.metadata["reason"] == "frontend stop signal"
    assert interrupted.metadata["canceled_by"] == "user"


@pytest.mark.asyncio
async def test_runtime_v2_uses_explicit_mcp_server_configs(monkeypatch):
    captured = {}
    explicit_configs = [
        MCPServerConfig(name="filesystem", transport="streamable-http", url="http://fs/mcp"),
        MCPServerConfig(name="bash", transport="streamable-http", url="http://bash/mcp"),
    ]

    async def fake_build_provider(configs):
        captured["configs"] = configs
        return LocalToolProvider()

    monkeypatch.setattr(
        "austere.app.runtime.create_default_mcp_server_configs",
        lambda **kwargs: pytest.fail("unexpected"),
    )
    monkeypatch.setattr("austere.app.runtime.build_mcp_provider", fake_build_provider)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())

    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=True,
        mcp_server_configs=explicit_configs,
    )
    await runtime.start(approval_callback=None)

    assert captured["configs"] is explicit_configs


@pytest.mark.asyncio
async def test_runtime_v2_falls_back_to_default_mcp_configs(monkeypatch):
    captured = {}

    def fake_default_configs(**kwargs):
        captured["default_kwargs"] = kwargs
        return [MCPServerConfig(name="safe", command="python")]

    async def fake_build_provider(configs):
        captured["configs"] = configs
        return LocalToolProvider()

    monkeypatch.setattr("austere.app.runtime.create_default_mcp_server_configs", fake_default_configs)
    monkeypatch.setattr("austere.app.runtime.build_mcp_provider", fake_build_provider)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())

    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=True,
        mcp_mode="host",
        mcp_workspace=["/tmp/work"],
    )
    await runtime.start(approval_callback=None)

    assert captured["default_kwargs"]["mode"] == "host"
    assert captured["default_kwargs"]["workspace"] == ["/tmp/work"]
    assert [config.name for config in captured["configs"]] == ["safe"]


@pytest.mark.asyncio
async def test_runtime_v2_reuses_one_run_for_repl_session(monkeypatch):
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
    assert loaded.state["done"] is False
    assert loaded.state["current_node"] == "human"
    assert loaded.state["data"][HumanStateKey.AWAITING_HUMAN.value] is True


@pytest.mark.asyncio
async def test_runtime_v2_resumes_loaded_incomplete_run(monkeypatch, tmp_path):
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

    assert restored.run.state.done is False
    assert restored.run.state.current_node == "human"
    assert is_awaiting_human(restored.run.state) is True
    assert [step.node_id for step in restored.run.state.steps] == ["llm", "human"]


def _make_runtime() -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    return runtime


def test_begin_turn_synthesizes_denied_observation_with_cancel_reason():
    runtime = _make_runtime()
    runtime.memory.append_message({"role": "user", "content": "build it"})
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="bash", arguments='{"command": "cmake ."}'),
    ]
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
        "reached the max_auto_steps limit (30) before the tool ran"
    )

    runtime.begin_turn("try a smaller scope instead")

    items = list(runtime.memory.items())
    tool_items = [item for item in items if item.kind == ItemKind.TOOL_RESULT]
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.tool_call_id == "call_1"
    assert observation.tool_name == "bash"
    assert observation.arguments == {"command": "cmake ."}
    assert observation.result.status == "denied"
    assert "max_auto_steps limit (30)" in observation.result.text
    assert observation.result.metadata["canceled_by"] == "runtime"

    # New user message must follow the synthetic tool result, so OpenAI-shaped
    # APIs see a legal assistant(tool_calls) -> tool -> user chain.
    assert items[-1].content == {"role": "user", "content": "try a smaller scope instead"}
    # pending_tool_calls and cancel_reason are consumed.
    assert runtime.run.state.pending_tool_calls == []
    assert InterruptStateKey.CANCEL_REASON.value not in runtime.run.state.data
    # current_node is reset so the graph re-plans from the entry node.
    assert runtime.run.state.current_node is None


def test_begin_turn_marks_human_input_ready_when_awaiting_human():
    runtime = _make_runtime()
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True

    runtime.begin_turn("continue")

    assert list(runtime.memory.items())[-1].content == {"role": "user", "content": "continue"}
    assert runtime.run.state.done is False
    assert runtime.run.state.current_node == "human"
    assert runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] is True
    assert runtime.run.state.data[HumanStateKey.HUMAN_INPUT_READY.value] is True
    assert runtime.can_resume() is True


def test_begin_turn_falls_back_to_default_reason_when_unrecorded():
    runtime = _make_runtime()
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_x", name="bash", arguments="not-json"),
    ]

    runtime.begin_turn("ok stop")

    tool_items = [item for item in runtime.memory.items() if item.kind == ItemKind.TOOL_RESULT]
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.result.status == "denied"
    assert "interrupted before execution" in observation.result.text
    # Invalid JSON arguments are preserved verbatim so the model still sees
    # what its previous plan tried to do.
    assert observation.arguments == {"_raw": "not-json"}


def test_begin_turn_consumes_cancel_reason_even_without_pending_calls():
    runtime = _make_runtime()
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "stale reason from earlier failure"

    runtime.begin_turn("fresh task")

    tool_items = [item for item in runtime.memory.items() if item.kind == ItemKind.TOOL_RESULT]
    assert tool_items == []
    # Stale cancel_reason is dropped so it can't leak into a future turn.
    assert InterruptStateKey.CANCEL_REASON.value not in runtime.run.state.data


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
async def test_run_react_v2_writes_cancel_reason_on_max_auto_steps(monkeypatch):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        max_auto_steps=4,
    )
    runtime.llm = CalculatorLoopLLM()
    runtime.executor = ToolExecutor(LocalToolProvider())

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await run_react_v2(runtime, "go")

    reason = runtime.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
    assert reason is not None
    assert "max_auto_steps limit (4)" in reason


@pytest.mark.asyncio
async def test_run_react_v2_autosaves_cancel_reason_on_max_auto_steps(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        max_auto_steps=4,
        autosave=True,
        run_store_path=tmp_path / "runs",
    )
    runtime.llm = CalculatorLoopLLM()
    runtime.executor = ToolExecutor(LocalToolProvider())

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await run_react_v2(runtime, "go")

    restored = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )
    restored.load_run(runtime.run.id)

    reason = restored.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
    assert reason is not None
    assert "max_auto_steps limit (4)" in reason
    assert "paused, stopped, or completed" in reason
