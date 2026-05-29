from __future__ import annotations

import os
import sys
from typing import Any

from core_v2.tools.providers.base import RiskLevel
from core_v2.tools.providers.mcp import MCPServerConfig, MCPToolProvider


def create_default_mcp_server_configs(
    servers: list[str] | None = None,
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
) -> list[MCPServerConfig]:
    if servers is None:
        servers = ["safe"] if mode == "sandbox" else ["safe", "filesystem", "bash"]

    if env_allow is None:
        env_allow = []

    configs: list[MCPServerConfig] = []
    for name in servers:
        if name == "safe":
            configs.append(_safe_config())
        elif name == "filesystem":
            configs.append(_filesystem_config(mode, workspace))
        elif name == "bash":
            configs.append(_bash_config(mode, workspace, minimal_env=minimal_env, env_allow=env_allow))
        else:
            raise ValueError(f"Unknown MCP server: {name!r}. Available: safe, filesystem, bash")
    return configs


async def build_mcp_provider(
    configs: list[MCPServerConfig | dict[str, Any]],
    *,
    default_risk: RiskLevel = RiskLevel.SAFE,
) -> MCPToolProvider:
    provider = MCPToolProvider(configs, default_risk=default_risk)
    await provider.connect()
    return provider


def _forward_env(*names: str) -> dict[str, str]:
    return {name: value for name in names if (value := os.getenv(name)) is not None}


def _safe_config() -> MCPServerConfig:
    return MCPServerConfig(
        name="safe",
        command=sys.executable,
        args=["-m", "core_v2.mcp.servers.safe_server"],
        env=_forward_env("TAVILY_API_KEY"),
        risk_overrides={"web_search": RiskLevel.NETWORK},
    )


def _filesystem_config(mode: str, workspace: list[str] | None) -> MCPServerConfig:
    args = ["-m", "core_v2.mcp.servers.filesystem_server", "--mode", mode]
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for filesystem host mode")
        args.extend(["--workspace", ",".join(workspace)])
    return MCPServerConfig(
        name="filesystem",
        command=sys.executable,
        args=args,
        risk_overrides={
            "read_file": RiskLevel.READS_FS,
            "write_file": RiskLevel.WRITES_FS,
            "update_file": RiskLevel.WRITES_FS,
            "list_directory": RiskLevel.READS_FS,
            "grep": RiskLevel.READS_FS,
            "file_info": RiskLevel.READS_FS,
        },
    )


def _bash_config(
    mode: str,
    workspace: list[str] | None,
    *,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
) -> MCPServerConfig:
    args = ["-m", "core_v2.mcp.servers.bash_server", "--mode", mode]
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for bash host mode")
        args.extend(["--workspace", ",".join(workspace)])
    if minimal_env:
        args.append("--minimal-env")
    for var in env_allow or []:
        args.extend(["--env-allow", var])
    return MCPServerConfig(
        name="bash",
        command=sys.executable,
        args=args,
        risk_overrides={"bash": RiskLevel.RUNS_CODE},
        minimal_env=minimal_env,
        env_allow=list(env_allow or []),
    )


def create_docker_mcp_server_configs(
    filesystem_url: str = "http://127.0.0.1:8081/mcp",
    bash_url: str = "http://127.0.0.1:8082/mcp",
) -> list[MCPServerConfig]:
    token = os.getenv("MCP_AUTH_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else None
    return [_docker_fs_config(filesystem_url, headers), _docker_bash_config(bash_url, headers)]


def _docker_fs_config(url: str, headers: dict[str, str] | None) -> MCPServerConfig:
    return MCPServerConfig(
        name="docker-filesystem",
        transport="streamable-http",
        url=url,
        headers=headers,
        risk_overrides={
            "read_file": RiskLevel.READS_FS,
            "write_file": RiskLevel.WRITES_FS,
            "update_file": RiskLevel.WRITES_FS,
            "list_directory": RiskLevel.READS_FS,
            "grep": RiskLevel.READS_FS,
            "file_info": RiskLevel.READS_FS,
        },
    )


def _docker_bash_config(url: str, headers: dict[str, str] | None) -> MCPServerConfig:
    return MCPServerConfig(
        name="docker-bash",
        transport="streamable-http",
        url=url,
        headers=headers,
        risk_overrides={"bash": RiskLevel.RUNS_CODE},
    )
