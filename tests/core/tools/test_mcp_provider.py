from __future__ import annotations

from contextlib import AsyncExitStack
from types import SimpleNamespace

import httpx
import pytest

from austere.core.tools.providers import (
    MCPToolProvider,
    RiskLevel,
    ToolDefinition,
)
from austere.core.tools.providers.mcp import MCPServerConfig


class FakeMCPSession:
    def __init__(self):
        self.calls = []

    async def list_tools(self):
        return SimpleNamespace(
            tools=[
                SimpleNamespace(
                    name="calculate",
                    description="Calculate.",
                    inputSchema={
                        "type": "object",
                        "properties": {"expression": {"type": "string"}},
                        "required": ["expression"],
                    },
                )
            ]
        )

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return SimpleNamespace(content=[SimpleNamespace(text="4")], isError=False)


@pytest.mark.asyncio
async def test_m2_mcp_provider_discovers_tools_and_invokes_session():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="safe",
                command="unused",
                risk_overrides={"calculate": RiskLevel.SAFE},
            )
        ],
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["safe"] = session
    await provider._discover_tools(provider.server_configs[0], session)

    definitions = provider.list()
    result = await provider.invoke("calculate", {"expression": "2 + 2"})

    assert definitions[0].name == "calculate"
    assert definitions[0].provider == "mcp"
    assert definitions[0].description == "Calculate."
    assert definitions[0].schema == {
        "type": "object",
        "properties": {"expression": {"type": "string"}},
        "required": ["expression"],
    }
    assert provider.filtered_list(allowlist=["calculate"]) == definitions
    assert provider.filtered_list(exclude=["calculate"]) == []
    assert result.status == "ok"
    assert result.text == "4"
    assert session.calls == [("calculate", {"expression": "2 + 2"})]


def test_m2_mcp_provider_requires_connect_before_use():
    provider = MCPToolProvider([{"name": "safe", "command": "unused"}])

    with pytest.raises(RuntimeError, match="connect"):
        provider.list()


@pytest.mark.asyncio
async def test_m2_mcp_provider_uses_server_default_risk_for_discovered_tools():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote",
                command="unused",
                default_risk=RiskLevel.RUNS_CODE,
            )
        ],
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["remote"] = session

    await provider._discover_tools(provider.server_configs[0], session)

    assert provider.list()[0].risk == RiskLevel.RUNS_CODE


@pytest.mark.asyncio
async def test_m2_mcp_provider_uses_provider_default_risk_when_server_default_is_unset():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [MCPServerConfig(name="remote", command="unused")],
        default_risk=RiskLevel.DANGEROUS,
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["remote"] = session

    await provider._discover_tools(provider.server_configs[0], session)

    assert provider.list()[0].risk == RiskLevel.DANGEROUS


@pytest.mark.asyncio
async def test_m2_mcp_provider_risk_overrides_server_default_risk():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote",
                command="unused",
                default_risk=RiskLevel.DANGEROUS,
                risk_overrides={"calculate": RiskLevel.SAFE},
            )
        ],
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["remote"] = session

    await provider._discover_tools(provider.server_configs[0], session)

    assert provider.list()[0].risk == RiskLevel.SAFE


@pytest.mark.asyncio
async def test_m2_mcp_provider_rejects_duplicate_discovered_tool_names():
    provider = MCPToolProvider(
        [
            MCPServerConfig(name="first", command="unused"),
            MCPServerConfig(name="second", command="unused"),
        ],
    )
    provider._exit_stack = AsyncExitStack()

    await provider._discover_tools(provider.server_configs[0], FakeMCPSession())

    with pytest.raises(RuntimeError, match="Duplicate MCP tool name 'calculate'.*'first'.*'second'"):
        await provider._discover_tools(provider.server_configs[1], FakeMCPSession())


@pytest.mark.asyncio
async def test_m2_mcp_provider_connect_discovers_tools_and_closes(monkeypatch):
    captured = {}
    closed = {"stdio": False, "session": False}

    class FakeStdioContext:
        async def __aenter__(self):
            return "read", "write"

        async def __aexit__(self, exc_type, exc, tb):
            closed["stdio"] = True

    class FakeClientSession:
        def __init__(self, read, write):
            captured["session_args"] = (read, write)
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            closed["session"] = True

        async def initialize(self):
            captured["initialized"] = True

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="calculate",
                        description="Calculate.",
                        inputSchema={"type": "object", "properties": {}},
                    )
                ]
            )

        async def call_tool(self, name: str, arguments: dict):
            self.calls.append((name, arguments))
            return SimpleNamespace(content=[SimpleNamespace(text="ok")], isError=False)

    def fake_stdio_client(params):
        captured["params"] = params
        return FakeStdioContext()

    monkeypatch.setattr("austere.core.tools.providers.mcp.stdio_client", fake_stdio_client)
    monkeypatch.setattr("austere.core.tools.providers.mcp.ClientSession", FakeClientSession)

    provider = MCPToolProvider([MCPServerConfig(name="safe", command="python", args=["-m", "server"])])
    await provider.connect()

    assert provider.list()[0].name == "calculate"
    assert captured["params"].command == "python"
    assert captured["session_args"] == ("read", "write")
    assert captured["initialized"] is True
    result = await provider.invoke("calculate", {})
    assert result.status == "ok"

    await provider.close()
    assert closed == {"stdio": True, "session": True}


@pytest.mark.asyncio
async def test_m2_mcp_provider_connects_to_sse_server_and_discovers_tools(monkeypatch):
    captured = {}
    closed = {"sse": False, "session": False}

    class FakeSSEContext:
        async def __aenter__(self):
            return "sse-read", "sse-write"

        async def __aexit__(self, exc_type, exc, tb):
            closed["sse"] = True

    class FakeClientSession:
        def __init__(self, read, write):
            captured["session_args"] = (read, write)
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            closed["session"] = True

        async def initialize(self):
            captured["initialized"] = True

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="execute_command",
                        description="Execute command.",
                        inputSchema={"type": "object", "properties": {"command": {"type": "string"}}},
                    )
                ]
            )

        async def call_tool(self, name: str, arguments: dict):
            self.calls.append((name, arguments))
            return SimpleNamespace(content=[SimpleNamespace(text="remote-ok")], isError=False)

    def fake_sse_client(url, *, headers=None, httpx_client_factory=None):
        captured["sse_args"] = (url, headers)
        captured["httpx_client_factory"] = httpx_client_factory
        return FakeSSEContext()

    monkeypatch.setattr("austere.core.tools.providers.mcp.sse_client", fake_sse_client)
    monkeypatch.setattr("austere.core.tools.providers.mcp.ClientSession", FakeClientSession)

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-bash",
                transport="sse",
                url="http://127.0.0.1:9020/sse",
                headers={"Authorization": "Bearer test"},
                default_risk=RiskLevel.RUNS_CODE,
            )
        ]
    )
    await provider.connect()

    definitions = provider.list()
    assert definitions[0].name == "execute_command"
    assert definitions[0].risk == RiskLevel.RUNS_CODE
    assert captured["sse_args"] == ("http://127.0.0.1:9020/sse", {"Authorization": "Bearer test"})
    assert captured["session_args"] == ("sse-read", "sse-write")
    assert captured["initialized"] is True
    client = captured["httpx_client_factory"](headers={"Authorization": "Bearer test"})
    try:
        assert client.trust_env is False
    finally:
        await client.aclose()
    result = await provider.invoke("execute_command", {"command": "echo ok"})
    assert result.status == "ok"
    assert result.text == "remote-ok"

    await provider.close()
    assert closed == {"sse": True, "session": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (
            ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectError("refused")]),
            "Cannot reach MCP server 'remote-bash'",
        ),
        (
            ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ReadTimeout("timed out")]),
            "Timed out connecting to MCP server 'remote-bash'",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [
                    httpx.HTTPStatusError(
                        "Unauthorized",
                        request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        response=httpx.Response(
                            401,
                            request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        ),
                    )
                ],
            ),
            "requires authentication",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [
                    httpx.HTTPStatusError(
                        "Bad Gateway",
                        request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        response=httpx.Response(
                            502,
                            request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        ),
                    )
                ],
            ),
            "returned HTTP 502",
        ),
    ],
)
async def test_m2_mcp_provider_normalizes_sse_connect_errors(monkeypatch, exc, message):
    class FailingSSEContext:
        async def __aenter__(self):
            raise exc

        async def __aexit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.sse_client",
        lambda *args, **kwargs: FailingSSEContext(),
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-bash",
                transport="sse",
                url="http://127.0.0.1:9020/sse",
            )
        ]
    )

    with pytest.raises(RuntimeError, match=message):
        await provider.connect()

    assert provider.connected is False


@pytest.mark.asyncio
async def test_m2_mcp_provider_streamable_http_honors_trust_env(monkeypatch):
    captured = {}

    class FailingHTTPContext:
        async def __aenter__(self):
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectError("refused")])

        async def __aexit__(self, exc_type, exc, tb):
            return None

    def fake_streamable_http_client(url, *, http_client=None):
        captured["url"] = url
        captured["trust_env"] = http_client.trust_env
        return FailingHTTPContext()

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.streamable_http_client",
        fake_streamable_http_client,
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-filesystem",
                transport="streamable-http",
                url="http://127.0.0.1:59999/mcp",
                trust_env=True,
            )
        ]
    )

    with pytest.raises(RuntimeError, match="Cannot reach MCP server 'remote-filesystem'"):
        await provider.connect()

    assert captured == {
        "url": "http://127.0.0.1:59999/mcp",
        "trust_env": True,
    }


@pytest.mark.asyncio
async def test_m2_mcp_provider_unwraps_http_connect_error_from_exception_group(monkeypatch):
    class FailingHTTPContext:
        async def __aenter__(self):
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectError("refused")])

        async def __aexit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.streamable_http_client",
        lambda *args, **kwargs: FailingHTTPContext(),
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-filesystem",
                transport="streamable-http",
                url="http://127.0.0.1:59999/mcp",
            )
        ]
    )

    with pytest.raises(RuntimeError, match="Cannot reach MCP server 'remote-filesystem'"):
        await provider.connect()

    assert provider.connected is False


@pytest.mark.asyncio
async def test_m2_mcp_provider_unwraps_http_timeout_from_exception_group(monkeypatch):
    class FailingHTTPContext:
        async def __aenter__(self):
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ReadTimeout("timed out")])

        async def __aexit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.streamable_http_client",
        lambda *args, **kwargs: FailingHTTPContext(),
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-filesystem",
                transport="streamable-http",
                url="http://127.0.0.1:59999/mcp",
            )
        ]
    )

    with pytest.raises(RuntimeError, match="Timed out connecting to MCP server 'remote-filesystem'"):
        await provider.connect()

    assert provider.connected is False


@pytest.mark.asyncio
async def test_m2_mcp_provider_close_resets_state_even_when_aclose_raises():
    provider = MCPToolProvider([MCPServerConfig(name="safe", command="python")])

    class FailingStack:
        async def aclose(self):
            raise RuntimeError("boom")

    provider._exit_stack = FailingStack()
    provider._sessions["safe"] = object()
    provider._tool_map["t"] = "safe"
    provider._definitions["t"] = ToolDefinition(name="t", description="", schema={})

    with pytest.raises(RuntimeError, match="boom"):
        await provider.close()

    assert provider._exit_stack is None
    assert provider._sessions == {}
    assert provider._tool_map == {}
    assert provider._definitions == {}

    # Second close on a now-reset provider is a no-op (not a double exception).
    await provider.close()
