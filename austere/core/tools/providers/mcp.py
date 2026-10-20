from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, TextIO, TypeVar

import httpx2
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED, REQUEST_TIMEOUT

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


_MAY_HAVE_STARTED = "The call may have started on the server; check its state before retrying."
# How long a failed call waits for its connection task to record the cause.
_FAILURE_SETTLE_SECONDS = 1.0


def _http_timeout(config: MCPServerConfig) -> httpx2.Timeout:
    return httpx2.Timeout(config.timeout.connect, read=config.timeout.read)


def _describe_error(exc: BaseException) -> str:
    """Name the innermost transport error, e.g. ``ReadTimeout`` inside an ExceptionGroup."""
    leaf = exc
    while isinstance(leaf, BaseExceptionGroup) and leaf.exceptions:
        leaf = leaf.exceptions[0]
    text = str(leaf)
    return f"{type(leaf).__name__}: {text}" if text else type(leaf).__name__


async def _await_owned(task: asyncio.Task[Any]) -> None:
    """Let an owned task finish before propagating the caller's cancellation.

    ``shield`` also raises CancelledError when the owned task itself ends
    canceled; only a new cancellation request against the caller counts.
    """
    current = asyncio.current_task()
    baseline = current.cancelling() if current is not None else 0
    canceled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if current is not None and current.cancelling() > baseline:
                canceled = True
    if not task.cancelled():
        task.result()
    if canceled:
        raise asyncio.CancelledError


class _ServerConnection:
    """One MCP session whose transport lives in a dedicated task.

    MCP transports run AnyIO task groups that cancel the task which entered
    them when a background request fails (the SDK lets an httpx ReadTimeout in
    a streamable-http POST escape its task group). Entering them here confines
    such a failure to this connection instead of the provider's owner (e.g.
    the SDK Client lifecycle task). Pending calls are woken by the SDK with
    CONNECTION_CLOSED when the session tears down.
    """

    def __init__(self, config: MCPServerConfig) -> None:
        self.config = config
        self.session: ClientSession | None = None
        self.failure: BaseException | None = None
        self._shutdown_error: BaseException | None = None
        self._stop = asyncio.Event()
        self._stopping = False
        self._transport_closing = False
        # Set when a call saw CONNECTION_CLOSED; the session may be broken
        # without its task ending (e.g. a dead SSE writer), so replace it.
        self.lost = False
        self._task: asyncio.Task[None] | None = None

    @property
    def usable(self) -> bool:
        """False once the session is closing or suspect; the next call reconnects."""
        return (
            self._task is not None
            and not self._task.done()
            and not self._stopping
            and not self._transport_closing
            and not self.lost
        )

    @property
    def transport_closing(self) -> bool:
        return self._transport_closing or (self._task is not None and self._task.done())

    async def start(self, transport: Any) -> ClientSession:
        """Open ``transport`` (an async context manager yielding streams) in the owned task."""
        ready: asyncio.Future[ClientSession] = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._run(transport, ready), name=f"mcp-server:{self.config.name}")
        try:
            return await ready
        except asyncio.CancelledError:
            self._stopping = True
            self._task.cancel()
            await _await_owned(self._task)
            raise

    async def settle(self, timeout: float) -> None:
        """Wait briefly for a failing connection task to finish (and record its failure)."""
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task}, timeout=timeout)

    async def stop(self) -> None:
        """Close the session in its own task; raise only errors from this orderly shutdown."""
        if self._task is None:
            return
        self._stopping = True
        self._stop.set()
        await _await_owned(self._task)
        if self._shutdown_error is not None:
            raise self._shutdown_error

    async def _run(self, transport: Any, ready: asyncio.Future[ClientSession]) -> None:
        try:
            async with transport as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                self.session = session
                if not ready.done():
                    ready.set_result(session)
                try:
                    await self._stop.wait()
                except BaseException:
                    # A failing transport cancels this wait before the SDK wakes
                    # pending calls, so callers can tell a dead session from a
                    # single abandoned request.
                    self._transport_closing = True
                    raise
        except asyncio.CancelledError as exc:
            if not ready.done():
                ready.cancel()
            elif not self._stopping:
                self.failure = exc
                logger.warning("MCP server %r connection task was canceled", self.config.name)
            raise
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
            elif self._stopping:
                self._shutdown_error = exc
            else:
                self.failure = exc
                logger.warning("MCP server %r connection failed: %s", self.config.name, _describe_error(exc))
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
        finally:
            self.session = None


async def _stop_connections(connections: Iterable[_ServerConnection], retiring: Iterable[asyncio.Task[None]]) -> None:
    """Stop every connection and join retirements even if one fails; then re-raise."""
    first_error: BaseException | None = None
    canceled = False
    for connection in connections:
        try:
            await connection.stop()
        except asyncio.CancelledError:
            canceled = True
        except Exception as exc:
            first_error = first_error or exc
    await asyncio.gather(*retiring, return_exceptions=True)
    if canceled:
        raise asyncio.CancelledError
    if first_error is not None:
        raise first_error


async def _retire_connection(connection: _ServerConnection) -> None:
    try:
        await connection.stop()
    except Exception as exc:
        logger.warning("failed to close replaced MCP connection %r: %s", connection.config.name, _describe_error(exc))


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
        self._connections: dict[str, _ServerConnection] = {}
        # Replaced connections are stopped in the background; close() joins them.
        self._retiring: set[asyncio.Task[None]] = set()
        self._reconnect_locks: dict[str, asyncio.Lock] = {}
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
        # The exit stack only owns the stderr log file; each server's transport
        # is owned by its _ServerConnection task.
        self._exit_stack = AsyncExitStack()
        try:
            for config in self.server_configs:
                connection = await self._open_connection(config)
                self._connections[config.name] = connection
                assert connection.session is not None
                self._sessions[config.name] = connection.session
                await self._discover_tools(config, connection.session)
        except BaseException:
            try:
                await self.close()
            except BaseException:
                logger.warning("failed to close MCP connection after initialization failure", exc_info=True)
            raise

    async def close(self) -> None:
        if self._exit_stack is None:
            return
        connections = list(reversed(self._connections.values()))
        try:
            try:
                await _await_owned(asyncio.ensure_future(_stop_connections(connections, list(self._retiring))))
            finally:
                await self._exit_stack.aclose()
        finally:
            self._exit_stack = None
            self._stderr_stream = None
            self._sessions.clear()
            self._connections.clear()
            self._retiring.clear()
            self._reconnect_locks.clear()
            self._tool_map.clear()
            self._definitions.clear()

    async def _open_connection(self, config: MCPServerConfig) -> _ServerConnection:
        if config.transport == "streamable-http":
            # Pre-flight in this task so HTTP errors (401, connection refused)
            # surface directly rather than through the connection task.
            try:
                async with (
                    self._http_client(config) as http_client,
                    streamable_http_client(config.url, http_client=http_client) as (pre_read, pre_write),
                    ClientSession(pre_read, pre_write) as pre_session,
                ):
                    await pre_session.initialize()
            except Exception as exc:
                _raise_http_error(exc, config)
        stdio_kwargs = self._stdio_client_kwargs(config.name) if config.transport == "stdio" else {}
        connection = _ServerConnection(config)
        try:
            await connection.start(self._transport(config, stdio_kwargs))
        except Exception as exc:
            if config.transport == "stdio":
                raise
            _raise_http_error(exc, config)
        return connection

    def _http_client(self, config: MCPServerConfig) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(headers=config.headers, trust_env=config.trust_env, timeout=_http_timeout(config))

    @asynccontextmanager
    async def _transport(self, config: MCPServerConfig, stdio_kwargs: dict[str, TextIO]) -> AsyncIterator[Any]:
        if config.transport == "streamable-http":
            async with (
                self._http_client(config) as http_client,
                streamable_http_client(config.url, http_client=http_client) as streams,
            ):
                yield streams
        elif config.transport == "sse":
            async with sse_client(
                config.url,
                headers=config.headers,
                timeout=config.timeout.connect,
                sse_read_timeout=config.timeout.read,
                httpx_client_factory=_sse_http_client_factory(config),
            ) as streams:
                yield streams
        else:
            server_params = StdioServerParameters(
                command=config.command,
                args=config.args,
                env=config.env,
                cwd=config.cwd,
            )
            async with stdio_client(server_params, **stdio_kwargs) as streams:
                yield streams

    async def _reconnect(self, server_name: str) -> _ServerConnection:
        lock = self._reconnect_locks.setdefault(server_name, asyncio.Lock())
        async with lock:
            current = self._connections[server_name]
            if current.usable:
                return current  # A concurrent call already reconnected.
            logger.info("Reconnecting MCP server %r", server_name)
            replacement = await self._open_connection(current.config)
            retiring = asyncio.create_task(_retire_connection(current), name=f"mcp-retire:{server_name}")
            self._retiring.add(retiring)
            retiring.add_done_callback(self._retiring.discard)
            self._connections[server_name] = replacement
            assert replacement.session is not None
            self._sessions[server_name] = replacement.session
            return replacement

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
        connection = self._connections.get(server_name)
        if connection is not None and not connection.usable:
            # The failed call is never retried; only later calls reconnect.
            try:
                connection = await self._reconnect(server_name)
            except Exception as exc:
                reason = str(exc) or _describe_error(exc)
                text = f"MCP server '{server_name}' is unavailable: reconnect failed: {reason}"
                return ToolResult(status="error", text=text, error=text)

        session = self._sessions[server_name]
        tool_call_timeout = self._server_config(server_name).timeout.tool_call
        call_options = {} if tool_call_timeout is None else {"read_timeout_seconds": tool_call_timeout}
        try:
            result = await session.call_tool(name, arguments, **call_options)
        except Exception as exc:
            if tool_call_timeout is not None and isinstance(exc, MCPError) and exc.code == REQUEST_TIMEOUT:
                text = f"MCP tool '{name}' timed out after {tool_call_timeout:g}s. {_MAY_HAVE_STARTED}"
                return ToolResult(status="error", text=text, error=text)
            if connection is not None and (
                not connection.usable or (isinstance(exc, MCPError) and exc.code == CONNECTION_CLOSED)
            ):
                connection.lost = True
                if connection.transport_closing:
                    # The task is already tearing down; give it a moment to
                    # record the transport error (e.g. ReadTimeout) as the cause.
                    await connection.settle(_FAILURE_SETTLE_SECONDS)
                    cause = _describe_error(connection.failure) if connection.failure is not None else str(exc)
                    text = f"Connection to MCP server '{server_name}' was lost during '{name}' ({cause})."
                else:
                    text = f"MCP server '{server_name}' closed '{name}' without returning a result ({exc})."
                text = f"{text} {_MAY_HAVE_STARTED} The next call will reconnect."
                return ToolResult(status="error", text=text, error=text)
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

    def _server_config(self, server_name: str) -> MCPServerConfig:
        connection = self._connections.get(server_name)
        if connection is not None:
            return connection.config
        return next(config for config in self.server_configs if config.name == server_name)

    def _ensure_connected(self) -> None:
        if not self.connected:
            raise RuntimeError("MCPToolProvider.connect() must be called before use.")
