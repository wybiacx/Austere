from __future__ import annotations

import io
import sys
from contextlib import AsyncExitStack, redirect_stderr
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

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
        return ListToolsResult(
            tools=[
                Tool(
                    name="calculate",
                    description="Calculate.",
                    input_schema={
                        "type": "object",
                        "properties": {"expression": {"type": "string"}},
                        "required": ["expression"],
                    },
                )
            ]
        )

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return CallToolResult(content=[TextContent(type="text", text="4")], is_error=False)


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
@pytest.mark.parametrize("is_error", [False, True])
async def test_streamable_http_sdk_roundtrip(monkeypatch, is_error):
    methods = []

    def respond(request):
        import json

        if request.method != "POST":
            return httpx2.Response(405)
        payload = json.loads(request.content)
        method = payload["method"]
        methods.append(method)
        if "id" not in payload:
            return httpx2.Response(202)
        results = {
            "initialize": {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test", "version": "1"},
            },
            "tools/list": {
                "tools": [{"name": "calculate", "description": "Calculate.", "inputSchema": {"type": "object"}}]
            },
            "tools/call": {"content": [{"type": "text", "text": "4"}], "isError": is_error},
        }
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": results[method]})

    client_class = httpx2.AsyncClient
    clients = []

    def client_factory(**kwargs):
        client = client_class(transport=httpx2.MockTransport(respond), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("austere.core.tools.providers.mcp.httpx2.AsyncClient", client_factory)
    provider = MCPToolProvider(
        [MCPServerConfig(name="test", transport="streamable-http", url="https://test.invalid/mcp")]
    )
    async with provider:
        assert provider.list()[0].schema == {"type": "object"}
        result = await provider.invoke("calculate", {})
        assert result.status == ("error" if is_error else "ok")
        assert result.text == ("Error: 4" if is_error else "4")
    assert methods.count("initialize") == 2
    assert methods.count("tools/list") == methods.count("tools/call") == 1
    assert clients and all(client.is_closed for client in clients)
    assert not provider.connected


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
                        input_schema={"type": "object", "properties": {}},
                    )
                ]
            )

        async def call_tool(self, name: str, arguments: dict):
            self.calls.append((name, arguments))
            return SimpleNamespace(content=[SimpleNamespace(text="ok")], is_error=False)

    def fake_stdio_client(params, **kwargs):
        captured["params"] = params
        captured["stdio_kwargs"] = kwargs
        return FakeStdioContext()

    monkeypatch.setattr("austere.core.tools.providers.mcp.stdio_client", fake_stdio_client)
    monkeypatch.setattr("austere.core.tools.providers.mcp.ClientSession", FakeClientSession)

    provider = MCPToolProvider([MCPServerConfig(name="safe", command="python", args=["-m", "server"])])
    await provider.connect()

    assert provider.list()[0].name == "calculate"
    assert captured["params"].command == "python"
    # No log file configured: the SDK keeps its own stderr default.
    assert captured["stdio_kwargs"] == {}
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
                        input_schema={"type": "object", "properties": {"command": {"type": "string"}}},
                    )
                ]
            )

        async def call_tool(self, name: str, arguments: dict):
            self.calls.append((name, arguments))
            return SimpleNamespace(content=[SimpleNamespace(text="remote-ok")], is_error=False)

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
            ExceptionGroup("unhandled errors in a TaskGroup", [httpx2.ConnectError("refused")]),
            "Cannot reach MCP server 'remote-bash'",
        ),
        (
            ExceptionGroup("unhandled errors in a TaskGroup", [httpx2.ReadTimeout("timed out")]),
            "Timed out connecting to MCP server 'remote-bash'",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [
                    httpx2.HTTPStatusError(
                        "Unauthorized",
                        request=httpx2.Request("GET", "http://127.0.0.1:9020/sse"),
                        response=httpx2.Response(
                            401,
                            request=httpx2.Request("GET", "http://127.0.0.1:9020/sse"),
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
                    httpx2.HTTPStatusError(
                        "Bad Gateway",
                        request=httpx2.Request("GET", "http://127.0.0.1:9020/sse"),
                        response=httpx2.Response(
                            502,
                            request=httpx2.Request("GET", "http://127.0.0.1:9020/sse"),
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
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx2.ConnectError("refused")])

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
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx2.ConnectError("refused")])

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
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx2.ReadTimeout("timed out")])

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


@pytest.mark.asyncio
async def test_stdio_server_stderr_goes_to_the_log_file_not_the_terminal(tmp_path, capfd):
    # The child writes fd 2 directly; without a log file that is the user's
    # terminal, bypassing any in-process output routing.
    server = Path(__file__).parents[2] / "helpers" / "mcp_stdio_server.py"
    noisy = tmp_path / "noisy_server.py"
    noisy.write_text(
        "import os, runpy, sys\n"
        "sys.stderr.write('stderr-marker from python\\n'); sys.stderr.flush()\n"
        "os.write(2, b'stderr-marker from fd 2\\n')\n"
        f"runpy.run_path({str(server)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    log = tmp_path / "logs" / "mcp.log"
    provider = MCPToolProvider(
        [MCPServerConfig(name="noisy", command=sys.executable, args=["-u", str(noisy)])],
        stderr_log=log,
    )
    await provider.connect()
    try:
        assert [tool.name for tool in provider.list()] == ["sdk_echo"]
    finally:
        await provider.close()

    content = log.read_text(encoding="utf-8")
    assert "--- noisy started" in content
    assert "stderr-marker from python" in content
    assert "stderr-marker from fd 2" in content
    assert "stderr-marker" not in capfd.readouterr().err


@pytest.mark.asyncio
async def test_stdio_server_stderr_falls_back_to_process_stderr_when_log_is_unwritable(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")
    captured = {}

    class _Context:
        async def __aenter__(self):
            return (object(), object())

        async def __aexit__(self, *exc):
            return False

    class _Session:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def initialize(self):
            return None

        async def list_tools(self):
            return ListToolsResult(tools=[])

    def fake_stdio_client(params, **kwargs):
        captured["stdio_kwargs"] = kwargs
        return _Context()

    monkeypatch.setattr("austere.core.tools.providers.mcp.stdio_client", fake_stdio_client)
    monkeypatch.setattr("austere.core.tools.providers.mcp.ClientSession", _Session)
    provider = MCPToolProvider([MCPServerConfig(name="s", command="python")], stderr_log=blocker / "logs" / "mcp.log")
    await provider.connect()
    await provider.close()

    # An unwritable log location only costs the file, never the connection:
    # the SDK default (the process stderr fd) is used as if none was set.
    assert captured["stdio_kwargs"] == {}


@pytest.mark.asyncio
async def test_stdio_server_connects_when_the_host_captured_sys_stderr_in_memory():
    # Embedding hosts capture output with redirect_stderr(StringIO()); that
    # object has no file descriptor, so it must never reach the child process.
    server = Path(__file__).parents[2] / "helpers" / "mcp_stdio_server.py"
    provider = MCPToolProvider([MCPServerConfig(name="s", command=sys.executable, args=["-u", str(server)])])
    with redirect_stderr(io.StringIO()):
        await provider.connect()
        try:
            assert [tool.name for tool in provider.list()] == ["sdk_echo"]
        finally:
            await provider.close()
