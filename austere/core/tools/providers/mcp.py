from __future__ import annotations

import logging
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, TextIO, TypeVar

import httpx2
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from austere.core.tools.contracts.provider import (
    RiskLevel,
    ToolCategory,
    ToolDefinition,
    ToolProvider,
    ToolProviderInfo,
)
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.providers.mcp_server_config import MCPServerConfig

E = TypeVar("E", bound=BaseException)
logger = logging.getLogger(__name__)


def _find_error(exc: BaseException, error_type: type[E]) -> E | None:  # noqa: UP047
    """Recursively unwrap ExceptionGroups and __cause__ chains for error_type."""
    if isinstance(exc, error_type):
        return exc
    if isinstance(exc, (BaseExceptionGroup, ExceptionGroup)):
        for sub in list(exc.exceptions):
            found = _find_error(sub, error_type)
            if found is not None:
                return found
    if exc.__cause__ is not None:
        return _find_error(exc.__cause__, error_type)
    return None


def _raise_http_error(exc: Exception, config: MCPServerConfig) -> None:
    http_err = _find_error(exc, httpx2.HTTPStatusError)
    if http_err is None:
        connect_err = _find_error(exc, httpx2.ConnectError)
        if connect_err is not None:
            raise RuntimeError(
                f"Cannot reach MCP server '{config.name}' at {config.url}. Is the server running and reachable?"
            ) from connect_err
        timeout_err = _find_error(exc, httpx2.TimeoutException)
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
    raise RuntimeError(f"MCP server '{config.name}' returned HTTP {http_err.response.status_code}") from exc


def _extract_text(content: list[Any]) -> str:
    parts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
    return "\n".join(parts)


def _create_sse_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
    trust_env: bool = False,
) -> httpx2.AsyncClient:
    kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "trust_env": trust_env,
    }
    if headers is not None:
        kwargs["headers"] = headers
    if timeout is not None:
        kwargs["timeout"] = timeout
    if auth is not None:
        kwargs["auth"] = auth
    return httpx2.AsyncClient(**kwargs)


def _sse_http_client_factory(config: MCPServerConfig):
    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
    ) -> httpx2.AsyncClient:
        return _create_sse_http_client(
            headers=headers,
            timeout=timeout,
            auth=auth,
            trust_env=config.trust_env,
        )

    return factory


class MCPToolProvider(ToolProvider):
    def __init__(
        self,
        servers: list[MCPServerConfig | dict[str, Any]],
        *,
        default_risk: RiskLevel = RiskLevel.SAFE,
        risk_overrides: dict[str, RiskLevel] | None = None,
        provider_name: str = "mcp",
        stderr_log: str | Path | None = None,
    ):
        self.default_risk = default_risk
        self.stderr_log = Path(stderr_log) if stderr_log is not None else None
        self._stderr_stream: TextIO | None = None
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
        self._http_clients: list[httpx2.AsyncClient] = []
        self._tool_map: dict[str, str] = {}
        self._definitions: dict[str, ToolDefinition] = {}

    async def __aenter__(self) -> MCPToolProvider:
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    @property
    def connected(self) -> bool:
        return self._exit_stack is not None

    def _stdio_client_kwargs(self, server_name: str) -> dict[str, TextIO]:
        """The ``errlog`` override for a stdio server (the child writes the fd directly).

        Without a log file nothing is overridden: the MCP SDK's default is the
        process stderr bound at import, which stays a real file descriptor even
        when a host swapped ``sys.stderr`` for an in-memory capture (passing
        that object would fail with ``fileno`` unsupported). The file is opened
        once per connection and closed with the exit stack; each server start is
        marked so interleaved output stays attributable.
        """
        if self.stderr_log is None or self._exit_stack is None:
            return {}
        if self._stderr_stream is None:
            try:
                self.stderr_log.parent.mkdir(parents=True, exist_ok=True)
                stream = open(self.stderr_log, "a", encoding="utf-8")  # noqa: SIM115 - closed by the exit stack
            except OSError as exc:
                logger.warning("MCP server stderr log unavailable (%s); using process stderr", exc)
                self.stderr_log = None
                return {}
            self._stderr_stream = self._exit_stack.enter_context(stream)
        self._stderr_stream.write(f"--- {server_name} started {time.strftime('%Y-%m-%dT%H:%M:%S')} ---\n")
        self._stderr_stream.flush()
        return {"errlog": self._stderr_stream}

    async def connect(self) -> None:
        if self.connected:
            return
        self._exit_stack = AsyncExitStack()
        try:
            for config in self.server_configs:
                if config.transport == "streamable-http":
                    http_client = httpx2.AsyncClient(headers=config.headers, trust_env=config.trust_env)
                    self._http_clients.append(http_client)

                    # Pre-flight: connect outside the exit stack so HTTP errors
                    # (401, connection refused) surface directly instead of
                    # through background-task cleanup inside streamable_http_client.
                    try:
                        async with streamable_http_client(config.url, http_client=http_client) as (_r, _w):
                            async with ClientSession(_r, _w) as _pre:
                                await _pre.initialize()
                    except Exception as exc:
                        _raise_http_error(exc, config)

                    # Pre-flight passed — register the real connection with the exit stack.
                    read, write = await self._exit_stack.enter_async_context(
                        streamable_http_client(config.url, http_client=http_client)
                    )
                    session = await self._exit_stack.enter_async_context(ClientSession(read, write))
                    await session.initialize()
                elif config.transport == "sse":
                    try:
                        read, write = await self._exit_stack.enter_async_context(
                            sse_client(
                                config.url,
                                headers=config.headers,
                                httpx_client_factory=_sse_http_client_factory(config),
                            )
                        )
                        session = await self._exit_stack.enter_async_context(ClientSession(read, write))
                        await session.initialize()
                    except Exception as exc:
                        _raise_http_error(exc, config)
                else:
                    server_params = StdioServerParameters(
                        command=config.command,
                        args=config.args,
                        env=config.env,
                        cwd=config.cwd,
                    )
                    read, write = await self._exit_stack.enter_async_context(
                        stdio_client(server_params, **self._stdio_client_kwargs(config.name))
                    )
                    session = await self._exit_stack.enter_async_context(ClientSession(read, write))
                    await session.initialize()
                self._sessions[config.name] = session
                await self._discover_tools(config, session)
        except BaseException:
            try:
                await self.close()
            except BaseException:
                logger.warning("failed to close MCP connection after initialization failure", exc_info=True)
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
            self._stderr_stream = None
            self._sessions.clear()
            self._tool_map.clear()
            self._definitions.clear()

    def list(self) -> list[ToolDefinition]:
        self._ensure_connected()
        return list(self._definitions.values())

    def filtered_list(
        self,
        allowlist: list[str] | None = None,
        exclude: list[str] | None = None,
    ) -> list[ToolDefinition]:
        self._ensure_connected()
        definitions = list(self._definitions.values())
        if allowlist is not None:
            allowed = frozenset(allowlist)
            definitions = [definition for definition in definitions if definition.name in allowed]
        if exclude is not None:
            omitted = frozenset(exclude)
            definitions = [definition for definition in definitions if definition.name not in omitted]
        return definitions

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
        if result.is_error:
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
            risk = self.risk_overrides.get(
                tool.name,
                config.risk_overrides.get(tool.name, config.default_risk or self.default_risk),
            )
            self._definitions[tool.name] = ToolDefinition(
                name=tool.name,
                description=tool.description or "",
                schema=tool.input_schema,
                risk=risk,
                provider=self.provider_name,
                category=ToolCategory.MCP,
                provider_info=ToolProviderInfo(source="mcp", server=config.name),
                provider_metadata={
                    **config.provider_metadata,
                    **config.tool_provider_metadata_overrides.get(tool.name, {}),
                },
            )

    def _ensure_connected(self) -> None:
        if not self.connected:
            raise RuntimeError("MCPToolProvider.connect() must be called before use.")
