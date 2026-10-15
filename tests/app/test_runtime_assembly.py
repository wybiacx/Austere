from __future__ import annotations

import asyncio
import inspect
import os

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.options import RuntimeOptions
from austere.core.prompts.profiles import custom_profile
from austere.core.tools.assembly.instructions import GIT_TOOL_NAMES
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import PolicyDecision
from austere.core.tools.implementations.builtins import ALL_BUILTIN_TOOL_NAMES
from austere.core.tools.providers.filtered import ToolSelection
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.providers.mcp import MCPServerConfig


def test_runtime_constructor_signature_mirrors_runtime_options():
    signature = inspect.signature(AgentRuntimeV2)

    assert signature == inspect.signature(RuntimeOptions)
    assert next(iter(signature.parameters)) == "llm_config"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_site", ["FilteredToolProvider", "ToolExecutor"])
@pytest.mark.parametrize("cleanup_failure", [False, True])
async def test_runtime_startup_releases_acquired_providers_if_later_construction_fails(
    monkeypatch, tmp_path, failure_site, cleanup_failure
):
    from austere.app.runtime import tooling as assembly

    closed = []
    owner = asyncio.current_task()

    class FirstParty(LocalToolProvider):
        def close(self):
            assert asyncio.current_task() is owner
            closed.append("first_party")

    class MCP(LocalToolProvider):
        async def close(self):
            assert asyncio.current_task() is owner
            closed.append("mcp")
            if cleanup_failure:
                raise RuntimeError("secondary cleanup failure")

    async def build_mcp(configs, stderr_log=None):
        return MCP()

    failure = RuntimeError("post-connection construction failure")

    def fail_construction(*args, **kwargs):
        raise failure

    monkeypatch.setattr(assembly, "build_first_party_provider", lambda config: FirstParty())
    monkeypatch.setattr(assembly, "build_mcp_provider", build_mcp)
    monkeypatch.setattr(assembly, failure_site, fail_construction)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())
    runtime = AgentRuntimeV2(
        llm_config={},
        memory_enabled=False,
        instruction_cwd=tmp_path,
        run_store_path=tmp_path / "runs",
        mcp_server_configs=[MCPServerConfig(name="test")],
        tool_selection=ToolSelection(deny_names=frozenset({"unused"})),
    )

    with pytest.raises(RuntimeError) as error:
        await runtime.start(approval_callback=None)
    assert error.value is failure
    assert runtime.provider is None
    assert runtime.executor is None
    assert closed == ["mcp", "first_party"]
    await runtime.close()
    assert closed == ["mcp", "first_party"]


@pytest.mark.asyncio
async def test_runtime_v2_uses_explicit_mcp_server_configs(monkeypatch):
    captured = {}
    explicit_configs = [
        MCPServerConfig(name="filesystem", transport="streamable-http", url="http://fs/mcp"),
        MCPServerConfig(name="bash", transport="streamable-http", url="http://bash/mcp"),
    ]

    async def fake_build_provider(configs, stderr_log=None):
        captured["configs"] = configs
        captured["stderr_log"] = stderr_log
        return LocalToolProvider()

    monkeypatch.setattr("austere.app.runtime.tooling.build_mcp_provider", fake_build_provider)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_server_configs=explicit_configs,
    )
    await runtime.start(approval_callback=None)

    assert captured["configs"] is explicit_configs
    # Embedded runtimes keep inheriting the process stderr unless told otherwise.
    assert captured["stderr_log"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["react", custom_profile("You are a careful technical writer.", name="writer")])
async def test_runtime_v2_defaults_to_first_party_tools_without_mcp(monkeypatch, tmp_path, profile):
    async def fail_build_provider(configs, stderr_log=None):
        pytest.fail("MCP provider should only be built from explicit configs")

    monkeypatch.setattr("austere.app.runtime.tooling.build_mcp_provider", fail_build_provider)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        tool_mode="host",
        mcp_workspace=[str(tmp_path)],
        instruction_cwd=tmp_path,
        prompt_profile=profile,
    )
    await runtime.start(approval_callback=None)

    names = {definition.name for definition in runtime.provider.list()}
    exec_tool = "shell" if os.name == "nt" else "bash"
    assert {"web_search", "web_fetch", "read_file", "write_file", exec_tool} <= names
    assert not (ALL_BUILTIN_TOOL_NAMES & names)
    assert not (GIT_TOOL_NAMES & names)
    for phase in ("initial", "planning", "execution"):
        if phase == "planning":
            runtime.begin_plan_turn("Inspect the implementation")
        elif phase == "execution":
            assert runtime.exit_plan_mode()
        context, _ = runtime.build_context_builders()
        assert {tool.name for tool in context.tools} == names
        guidance = {layer.name for layer in context.instruction_layers}
        assert "instructions.git_tools" not in guidance
        assert "instructions.shell_execution" in guidance
    decision = runtime.executor.evaluate_policy(
        ToolInvocation(
            run_id=runtime.run.id,
            tool_name="web_fetch",
            arguments={"url": "https://example.com"},
            node_id="tools",
        )
    )
    assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
    assert decision.rule_name == "manual_approval_for_risky_tools"
    await runtime.close()


@pytest.mark.asyncio
async def test_runtime_v2_wires_read_file_vision_gate_from_live_model_capabilities(monkeypatch, tmp_path):
    from austere.app.runtime import tooling as assembly_mod

    class _FakeCapabilities:
        def __init__(self) -> None:
            self.vision = True

    class _FakeLLM:
        def __init__(self) -> None:
            self.capabilities = _FakeCapabilities()

    fake_llm = _FakeLLM()
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: fake_llm)
    captured = {}
    real_build = assembly_mod.build_first_party_provider

    def capture(config):
        captured["config"] = config
        return real_build(config)

    monkeypatch.setattr(assembly_mod, "build_first_party_provider", capture)

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        tool_mode="host",
        mcp_workspace=[str(tmp_path)],
    )
    await runtime.start(approval_callback=None)

    gate = captured["config"].vision_capability
    assert gate is not None
    assert gate() is True
    # The closure reads the resolved capability at call time, not an assembly
    # snapshot — and only an explicit True opens the gate.
    fake_llm.capabilities.vision = None
    assert gate() is False
    fake_llm.capabilities.vision = False
    assert gate() is False


@pytest.mark.asyncio
async def test_runtime_v2_tool_vision_false_leaves_gate_unwired(monkeypatch, tmp_path):
    from austere.app.runtime import tooling as assembly_mod

    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())
    captured = {}
    real_build = assembly_mod.build_first_party_provider

    def capture(config):
        captured["config"] = config
        return real_build(config)

    monkeypatch.setattr(assembly_mod, "build_first_party_provider", capture)

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        tool_mode="host",
        mcp_workspace=[str(tmp_path)],
        tool_vision=False,
    )
    await runtime.start(approval_callback=None)

    assert captured["config"].vision_capability is None
