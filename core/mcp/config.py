"""
Pluggable MCP server configurations.

Usage:
    from core.mcp.config import create_default_configs, build_manager

    # Default sandbox mode (safe tools only)
    configs = create_default_configs()

    # Host mode with workspace for filesystem + bash
    configs = create_default_configs(
        mode="host",
        workspace=["/home/user/projects"],
    )

    # Custom: pick and choose
    configs = create_default_configs(
        servers=["safe", "filesystem"],  # only these two
        mode="host",
        workspace=["/tmp"],
    )

    # Build a connected manager from configs
    manager = await build_manager(configs)
"""

import sys
import os
from typing import Any

from core.mcp.client import MCPToolManager


def create_default_configs(
    servers: list[str] | None = None,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Create a list of MCP server configs.

    Args:
        servers: Which servers to include. None = safe only in sandbox mode,
                 all servers in host mode.
                 Available: "safe", "filesystem", "bash"
        mode: "sandbox" (no restrictions) or "host" (workspace-bound).
        workspace: List of allowed paths. Required when filesystem or bash
                   is in host mode.

    Returns:
        List of server config dicts suitable for MCPToolManager.
    """
    if servers is None:
        servers = ["safe"] if mode == "sandbox" else ["safe", "filesystem", "bash"]

    configs: list[dict[str, Any]] = []

    for name in servers:
        if name == "safe":
            configs.append(_safe_config())
        elif name == "filesystem":
            configs.append(_filesystem_config(mode, workspace))
        elif name == "bash":
            configs.append(_bash_config(mode, workspace))
        else:
            raise ValueError(
                f"Unknown server: {name!r}. Available: safe, filesystem, bash"
            )

    return configs


async def build_manager(configs: list[dict[str, Any]]) -> MCPToolManager:
    """Create and connect an MCPToolManager from configs."""
    manager = MCPToolManager(configs)
    await manager.connect()
    return manager


# ── per-server configs ──────────────────────────────────────────────────────────────

def _forward_env(*names: str) -> dict[str, str]:
    return {
        name: value
        for name in names
        if (value := os.getenv(name)) is not None
    }


def _safe_config() -> dict[str, Any]:
    return {
        "name": "safe",
        "command": sys.executable,
        "args": ["-m", "core.mcp.servers.safe_server"],
        "env": _forward_env("TAVILY_API_KEY"),
    }


def _filesystem_config(mode: str, workspace: list[str] | None) -> dict[str, Any]:
    args = ["-m", "core.mcp.servers.filesystem_server", "--mode", mode]
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for filesystem host mode")
        args.extend(["--workspace", ",".join(workspace)])
    return {
        "name": "filesystem",
        "command": sys.executable,
        "args": args,
        "approval_required_tools": ["write_file"],
    }


def _bash_config(mode: str, workspace: list[str] | None) -> dict[str, Any]:
    args = ["-m", "core.mcp.servers.bash_server", "--mode", mode]
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for bash host mode")
        args.extend(["--workspace", ",".join(workspace)])
    return {
        "name": "bash",
        "command": sys.executable,
        "args": args,
        "approval_required_tools": ["run_bash"],
    }
