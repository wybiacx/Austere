from __future__ import annotations

import os

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import PolicyDecision
from austere.core.tools.implementations.builtins import ALL_BUILTIN_TOOL_NAMES
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.providers.mcp import MCPServerConfig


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

    monkeypatch.setattr("austere.app.runtime.assembly.build_mcp_provider", fake_build_provider)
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


@pytest.mark.asyncio
async def test_runtime_v2_defaults_to_first_party_tools_without_mcp(monkeypatch, tmp_path):
    async def fail_build_provider(configs):
        pytest.fail("MCP provider should only be built from explicit configs")

    monkeypatch.setattr("austere.app.runtime.assembly.build_mcp_provider", fail_build_provider)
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
    )
    await runtime.start(approval_callback=None)

    names = {definition.name for definition in runtime.provider.list()}
    exec_tool = "shell" if os.name == "nt" else "bash"
    assert {"web_search", "web_fetch", "read_file", "write_file", exec_tool} <= names
    assert not (ALL_BUILTIN_TOOL_NAMES & names)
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
