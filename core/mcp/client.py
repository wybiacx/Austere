"""
MCP Tool Manager — 替代 ToolRegistry，通过 stdio 与 MCP server 通信。

每个 MCP server 是一个独立子进程，通过 JSON-RPC over stdin/stdout 通信。
Agent 通过 MCPToolManager 发现工具、调用工具。

工具过滤在 Agent 层完成：get_schemas() 支持 allowlist / exclude 参数，
由上层根据 phase（Plan/Execute/Reflection 等）决定向 LLM 暴露哪些工具。
MCP server 本身不感知 Agent phase。
"""

import json
import logging
from contextlib import AsyncExitStack
from typing import Any

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

_logger = logging.getLogger("agentic_learn.mcp")


def _extract_text(content: list[Any]) -> str:
    """Extract text from MCP content blocks."""
    parts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
    return "\n".join(parts)


class MCPToolManager:
    """Manages multiple MCP server connections with AsyncExitStack lifecycle.

    Usage:
        manager = MCPToolManager([
            {"name": "safe", "command": sys.executable,
             "args": ["-m", "core.mcp.servers.safe_server"]},
            {"name": "filesystem", "command": sys.executable,
             "args": ["-m", "core.mcp.servers.filesystem_server",
                      "--mode", "host", "--workspace", "/home/user/projects"]},
        ])
        await manager.connect()
        # Plan phase: only expose safe tools
        schemas = manager.get_schemas(allowlist=["calculate", "read_file", "get_current_time"])
        # Execute phase: expose everything
        schemas = manager.get_schemas()
        result = await manager.execute("read_file", '{"path": "/tmp/test.txt"}')
        await manager.close()
    """

    def __init__(self, servers: list[dict[str, Any]]):
        """
        servers: list of dicts with:
            - name: str (unique identifier for this server)
            - command: str (executable, e.g. sys.executable)
            - args: list[str] (arguments to the command)
            - env: dict | None (optional environment variables)
            - cwd: str | None (optional working directory)
        """
        self._server_configs = servers
        self._exit_stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._tool_map: dict[str, str] = {}  # tool_name -> server_name
        self._schemas: list[dict[str, Any]] = []
        self._approval_required: set[str] = set()

    async def connect(self) -> None:
        """Start all MCP server processes and discover their tools."""
        self._exit_stack = AsyncExitStack()

        for config in self._server_configs:
            name = config["name"]
            server_params = StdioServerParameters(
                command=config["command"],
                args=config.get("args", []),
                env=config.get("env"),
                cwd=config.get("cwd"),
            )

            read, write = await self._exit_stack.enter_async_context(
                stdio_client(server_params)
            )
            session = await self._exit_stack.enter_async_context(
                ClientSession(read, write)
            )
            await session.initialize()
            self._sessions[name] = session

            tools_result = await session.list_tools()
            approval_required = set(config.get("approval_required_tools", []))
            for tool in tools_result.tools:
                if tool.name in self._tool_map:
                    prev = self._tool_map[tool.name]
                    _logger.warning(
                        "duplicate tool name '%s': server '%s' shadows '%s'",
                        tool.name, name, prev,
                    )
                self._tool_map[tool.name] = name
                if tool.name in approval_required:
                    self._approval_required.add(tool.name)
                self._schemas.append(
                    {
                        "type": "function",
                        "function": {
                            "name": tool.name,
                            "description": tool.description or "",
                            "parameters": tool.inputSchema,
                        },
                    }
                )

    async def close(self) -> None:
        """Close all MCP sessions and terminate server processes."""
        if self._exit_stack:
            await self._exit_stack.aclose()
        self._sessions.clear()
        self._tool_map.clear()
        self._schemas.clear()
        self._approval_required.clear()

    def get_schemas(
        self,
        allowlist: list[str] | None = None,
        exclude: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return tool schemas in OpenAI function-calling format.

        Filters are applied at the Agent layer, not the MCP server layer.
        The server still offers all tools — the Agent decides what the LLM sees.

        Args:
            allowlist: If set, only return schemas for these tool names.
            exclude: If set, omit these tool names from the result.
                     (applied after allowlist)
        """
        schemas = self._schemas

        if allowlist is not None:
            allow = frozenset(allowlist)
            schemas = [s for s in schemas if s["function"]["name"] in allow]

        if exclude is not None:
            omit = frozenset(exclude)
            schemas = [s for s in schemas if s["function"]["name"] not in omit]

        return schemas

    def requires_approval(self, name: str) -> bool:
        return name in self._approval_required

    async def execute(self, name: str, arguments: str) -> str:
        """Execute a tool by name. `arguments` is a JSON string (matching ToolRegistry interface)."""
        if name not in self._tool_map:
            return f"Error: unknown tool '{name}'"

        try:
            args = json.loads(arguments)
        except json.JSONDecodeError as e:
            return f"Error: invalid JSON arguments: {e}"

        server_name = self._tool_map[name]
        session = self._sessions[server_name]

        try:
            result = await session.call_tool(name, args)
        except Exception as e:
            return f"Error executing {name}: {e}"

        text = _extract_text(result.content)
        if result.isError:
            return f"Error: {text}"
        return text
