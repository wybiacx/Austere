from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import httpx
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from austere.core.tools.providers.base import RiskLevel, ToolDefinition, ToolProvider
from austere.core.tools.result import ToolResult


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    cwd: str | None = None
    transport: str = "stdio"
    url: str = ""
    headers: dict[str, str] | None = None
    default_risk: RiskLevel | None = None
    risk_overrides: dict[str, RiskLevel] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)

    @classmethod
    def from_mapping(
        cls,
        config: dict[str, Any],
        *,
        default_risk: RiskLevel = RiskLevel.SAFE,
    ) -> MCPServerConfig:
        return cls(
            name=config["name"],
            command=config.get("command", ""),
            args=list(config.get("args", [])),
            env=config.get("env"),
            cwd=config.get("cwd"),
            transport=config.get("transport", "stdio"),
            url=config.get("url", ""),
            headers=config.get("headers"),
            default_risk=_coerce_risk(config.get("default_risk", default_risk)),
            risk_overrides={name: _coerce_risk(risk) for name, risk in config.get("risk_overrides", {}).items()},
            metadata=dict(config.get("metadata", {})),
            minimal_env=bool(config.get("minimal_env", False)),
            env_allow=list(config.get("env_allow", [])),
        )


def _coerce_risk(value: RiskLevel | str) -> RiskLevel:
    return value if isinstance(value, RiskLevel) else RiskLevel(value)


def _find_http_error(exc: BaseException) -> httpx.HTTPStatusError | None:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc
    if isinstance(exc, (BaseExceptionGroup, ExceptionGroup)):
        for sub in list(exc.exceptions):
            found = _find_http_error(sub)
            if found is not None:
                return found
    if exc.__cause__ is not None:
        return _find_http_error(exc.__cause__)
    return None


def _find_connect_error(exc: BaseException) -> httpx.ConnectError | None:
    if isinstance(exc, httpx.ConnectError):
        return exc
    if isinstance(exc, (BaseExceptionGroup, ExceptionGroup)):
        for sub in list(exc.exceptions):
            found = _find_connect_error(sub)
            if found is not None:
                return found
    if exc.__cause__ is not None:
        return _find_connect_error(exc.__cause__)
    return None


def _find_timeout_error(exc: BaseException) -> httpx.TimeoutException | None:
    if isinstance(exc, httpx.TimeoutException):
        return exc
    if isinstance(exc, (BaseExceptionGroup, ExceptionGroup)):
        for sub in list(exc.exceptions):
            found = _find_timeout_error(sub)
            if found is not None:
                return found
    if exc.__cause__ is not None:
        return _find_timeout_error(exc.__cause__)
    return None


def _raise_http_error(exc: Exception, config: MCPServerConfig) -> None:
    http_err = _find_http_error(exc)
    if http_err is None:
        connect_err = _find_connect_error(exc)
        if connect_err is not None:
            raise RuntimeError(
                f"Cannot reach MCP server '{config.name}' at {config.url}. "
                "Is the server running and reachable?"
            ) from connect_err
        timeout_err = _find_timeout_error(exc)
        if timeout_err is not None:
            raise RuntimeError(
                f"Timed out connecting to MCP server '{config.name}' at {config.url}. "
                "Check the server address, proxy settings, and server logs."
            ) from timeout_err
        raise
    if http_err.response.status_code == 401:
        raise RuntimeError(
            f"MCP server '{config.name}' requires authentication. "
            "Set the configured auth token environment variable or headers."
        ) from exc
    raise RuntimeError(
        f"MCP server '{config.name}' returned HTTP {http_err.response.status_code}"
    ) from exc


def _extract_text(content: list[Any]) -> str:
    parts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
    return "\n".join(parts)


class MCPToolProvider(ToolProvider):
    def __init__(
        self,
        servers: list[MCPServerConfig | dict[str, Any]],
        *,
        default_risk: RiskLevel = RiskLevel.SAFE,
        risk_overrides: dict[str, RiskLevel] | None = None,
        provider_name: str = "mcp",
    ):
        self.default_risk = default_risk
        self.risk_overrides = risk_overrides or {}
        self.server_configs = [
            config
            if isinstance(config, MCPServerConfig)
            else MCPServerConfig.from_mapping(config, default_risk=default_risk)
            for config in servers
        ]
        self.provider_name = provider_name
        self._exit_stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._http_clients: list[httpx.AsyncClient] = []
        self._tool_map: dict[str, str] = {}
        self._definitions: dict[str, ToolDefinition] = {}
        self._schemas: list[dict[str, Any]] = []

    async def __aenter__(self) -> MCPToolProvider:
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    @property
    def connected(self) -> bool:
        return self._exit_stack is not None

    async def connect(self) -> None:
        if self.connected:
            return
        self._exit_stack = AsyncExitStack()
        try:
            for config in self.server_configs:
                if config.transport == "streamable-http":
                    http_client = httpx.AsyncClient(headers=config.headers, trust_env=False)
                    self._http_clients.append(http_client)

                    # Pre-flight: connect outside the exit stack so HTTP errors
                    # (401, connection refused) surface directly instead of
                    # through background-task cleanup inside streamable_http_client.
                    try:
                        async with streamable_http_client(config.url, http_client=http_client) as (_r, _w, _):
                            async with ClientSession(_r, _w) as _pre:
                                await _pre.initialize()
                    except Exception as exc:
                        _raise_http_error(exc, config)

                    # Pre-flight passed — register the real connection with the exit stack.
                    read, write, _ = await self._exit_stack.enter_async_context(
                        streamable_http_client(config.url, http_client=http_client)
                    )
                    session = await self._exit_stack.enter_async_context(ClientSession(read, write))
                    await session.initialize()
                else:
                    server_params = StdioServerParameters(
                        command=config.command,
                        args=config.args,
                        env=config.env,
                        cwd=config.cwd,
                    )
                    read, write = await self._exit_stack.enter_async_context(stdio_client(server_params))
                    session = await self._exit_stack.enter_async_context(ClientSession(read, write))
                    await session.initialize()
                self._sessions[config.name] = session
                await self._discover_tools(config, session)
        except Exception:
            await self.close()
            raise

    async def close(self) -> None:
        if self._exit_stack is None:
            return
        try:
            await self._exit_stack.aclose()
        finally:
            for client in self._http_clients:
                try:
                    await client.aclose()
                except Exception:
                    pass
            self._http_clients.clear()
            self._exit_stack = None
            self._sessions.clear()
            self._tool_map.clear()
            self._definitions.clear()
            self._schemas.clear()

    def list(self) -> list[ToolDefinition]:
        self._ensure_connected()
        return list(self._definitions.values())

    def schemas(
        self,
        allowlist: list[str] | None = None,
        exclude: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        self._ensure_connected()
        schemas = self._schemas
        if allowlist is not None:
            allowed = frozenset(allowlist)
            schemas = [schema for schema in schemas if schema["function"]["name"] in allowed]
        if exclude is not None:
            omitted = frozenset(exclude)
            schemas = [schema for schema in schemas if schema["function"]["name"] not in omitted]
        return schemas

    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self._ensure_connected()
        if name not in self._tool_map:
            return ToolResult(status="error", text=f"unknown MCP tool '{name}'")

        server_name = self._tool_map[name]
        session = self._sessions[server_name]
        try:
            result = await session.call_tool(name, arguments)
        except Exception as exc:
            return ToolResult(status="error", text=f"Error executing {name}: {exc}", error=str(exc))

        text = _extract_text(result.content)
        if result.isError:
            return ToolResult(status="error", text=f"Error: {text}", error=text)
        return ToolResult(status="ok", text=text)

    async def _discover_tools(self, config: MCPServerConfig, session: ClientSession) -> None:
        tools_result = await session.list_tools()
        for tool in tools_result.tools:
            if tool.name in self._tool_map:
                existing_server = self._tool_map[tool.name]
                raise RuntimeError(
                    f"Duplicate MCP tool name '{tool.name}' discovered from servers "
                    f"'{existing_server}' and '{config.name}'."
                )
            self._tool_map[tool.name] = config.name
            schema = {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": tool.inputSchema,
                },
            }
            risk = self.risk_overrides.get(
                tool.name,
                config.risk_overrides.get(tool.name, config.default_risk or self.default_risk),
            )
            self._schemas.append(schema)
            self._definitions[tool.name] = ToolDefinition(
                name=tool.name,
                description=tool.description or "",
                schema=tool.inputSchema,
                risk=risk,
                provider=self.provider_name,
                metadata={
                    **config.metadata,
                    "server": config.name,
                    "source": "mcp",
                },
            )

    def _ensure_connected(self) -> None:
        if not self.connected:
            raise RuntimeError("MCPToolProvider.connect() must be called before use.")
