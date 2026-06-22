from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.providers.mcp import MCPServerConfig, MCPToolProvider

_ENV_PLACEHOLDER_PREFIX = "${"
_ENV_PLACEHOLDER_SUFFIX = "}"
_CURRENT_PYTHON_PLACEHOLDER = "AUSTERE_PYTHON"


def create_default_mcp_server_configs(
    servers: list[str] | None = None,
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    trust: bool = False,
) -> list[MCPServerConfig]:
    if servers is None:
        servers = ["safe"] if mode == "sandbox" else ["safe", "filesystem", _default_execution_server_name()]

    if env_allow is None:
        env_allow = []

    configs: list[MCPServerConfig] = []
    for name in servers:
        if name == "safe":
            configs.append(_safe_config())
        elif name == "filesystem":
            configs.append(_filesystem_config(mode, workspace))
        elif name == "bash":
            configs.append(_bash_config(mode, workspace, minimal_env=minimal_env, env_allow=env_allow, trust=trust))
        elif name == "shell":
            configs.append(_shell_config(mode, workspace, minimal_env=minimal_env, env_allow=env_allow, trust=trust))
        else:
            raise ValueError(f"Unknown MCP server: {name!r}. Available: safe, filesystem, bash, shell")
    return configs


async def build_mcp_provider(
    configs: list[MCPServerConfig | dict[str, Any]],
    *,
    default_risk: RiskLevel = RiskLevel.SAFE,
) -> MCPToolProvider:
    provider = MCPToolProvider(configs, default_risk=default_risk)
    await provider.connect()
    return provider


def load_mcp_server_configs(path: str | Path) -> list[MCPServerConfig]:
    config_path = Path(path)
    if config_path.suffix.lower() != ".json":
        raise ValueError(f"MCP config must be a JSON file: {config_path}")

    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid MCP JSON config {config_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError("MCP config root must be an object with a 'servers' list.")
    servers = data.get("servers")
    if not isinstance(servers, list) or not servers:
        raise ValueError("MCP config must contain a non-empty 'servers' list.")

    seen_names: set[str] = set()
    configs: list[MCPServerConfig] = []
    for index, server in enumerate(servers):
        if not isinstance(server, dict):
            raise ValueError(f"MCP server at index {index} must be an object.")
        config = _parse_user_server_config(server, index)
        if config.name in seen_names:
            raise ValueError(f"Duplicate MCP server name: {config.name!r}")
        seen_names.add(config.name)
        configs.append(config)
    return configs


def _forward_env(*names: str) -> dict[str, str]:
    return {name: value for name in names if (value := os.getenv(name)) is not None}


def _default_execution_server_name() -> str:
    return "shell" if os.name == "nt" else "bash"


def _parse_user_server_config(server: dict[str, Any], index: int) -> MCPServerConfig:
    name = server.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError(f"MCP server at index {index} must define a non-empty string 'name'.")

    transport = server.get("transport")
    if transport not in {"stdio", "streamable-http"}:
        raise ValueError(f"MCP server {name!r} has unsupported transport: {transport!r}")

    if transport == "stdio" and not server.get("command"):
        raise ValueError(f"MCP stdio server {name!r} must define 'command'.")
    if transport == "streamable-http" and not server.get("url"):
        raise ValueError(f"MCP streamable-http server {name!r} must define 'url'.")

    parsed = dict(server)
    parsed["default_risk"] = server.get("default_risk", RiskLevel.DANGEROUS)
    parsed["command"] = _expand_scalar(server.get("command"), server_name=name, field_name="command")
    parsed["url"] = _expand_scalar(server.get("url"), server_name=name, field_name="url")
    if "cwd" in server:
        parsed["cwd"] = _expand_scalar(server.get("cwd"), server_name=name, field_name="cwd")
    parsed["env"] = _expand_env_mapping(server.get("env"), server_name=name)
    parsed["headers"] = _build_headers(server)
    parsed.pop("auth", None)
    return MCPServerConfig.from_mapping(parsed, default_risk=RiskLevel.DANGEROUS)


def _build_headers(server: dict[str, Any]) -> dict[str, str] | None:
    name = str(server.get("name"))
    headers = _expand_env_mapping(server.get("headers"), server_name=name)
    auth = server.get("auth")
    if auth is None:
        return headers or None
    if not isinstance(auth, dict):
        raise ValueError(f"MCP server {name!r} auth must be an object.")
    auth_type = auth.get("type")
    if auth_type != "bearer":
        raise ValueError(f"MCP server {name!r} has unsupported auth.type: {auth_type!r}")
    token_env = auth.get("token_env")
    if not isinstance(token_env, str) or not token_env:
        raise ValueError(f"MCP server {name!r} bearer auth requires 'token_env'.")
    token = os.getenv(token_env)
    if token is None:
        raise ValueError(f"MCP server {name!r} requires auth token env var {token_env!r}.")
    if "Authorization" in headers:
        raise ValueError(f"MCP server {name!r} defines both Authorization header and bearer auth.")
    headers["Authorization"] = f"Bearer {token}"
    return headers


def _expand_env_mapping(value: Any, *, server_name: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"MCP server {server_name!r} mapping fields must be objects.")

    expanded: dict[str, str] = {}
    for key, raw_value in value.items():
        if not isinstance(key, str):
            raise ValueError(f"MCP server {server_name!r} mapping keys must be strings.")
        if not isinstance(raw_value, str):
            raise ValueError(f"MCP server {server_name!r} mapping values must be strings.")
        env_name = _env_placeholder_name(raw_value)
        if env_name is None:
            expanded[key] = raw_value
            continue
        if (env_value := os.getenv(env_name)) is not None:
            expanded[key] = env_value
    return expanded


def _expand_scalar(value: Any, *, server_name: str, field_name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"MCP server {server_name!r} field {field_name!r} must be a string.")
    env_name = _env_placeholder_name(value)
    if env_name is None:
        return value
    if env_name == _CURRENT_PYTHON_PLACEHOLDER:
        return os.getenv(env_name) or sys.executable
    env_value = os.getenv(env_name)
    if env_value is None:
        raise ValueError(f"MCP server {server_name!r} requires env var {env_name!r} for {field_name!r}.")
    return env_value


def _env_placeholder_name(value: str) -> str | None:
    if not (value.startswith(_ENV_PLACEHOLDER_PREFIX) and value.endswith(_ENV_PLACEHOLDER_SUFFIX)):
        return None
    env_name = value[len(_ENV_PLACEHOLDER_PREFIX) : -len(_ENV_PLACEHOLDER_SUFFIX)]
    return env_name or None


def _safe_config() -> MCPServerConfig:
    return MCPServerConfig(
        name="safe",
        command=sys.executable,
        args=["-m", "austere.core.mcp.servers.safe_server"],
        env=_forward_env("TAVILY_API_KEY"),
        default_risk=RiskLevel.SAFE,
        risk_overrides={"web_search": RiskLevel.NETWORK, "web_fetch": RiskLevel.NETWORK},
    )


def _filesystem_config(mode: str, workspace: list[str] | None) -> MCPServerConfig:
    args = ["-m", "austere.core.mcp.servers.filesystem_server", "--mode", mode]
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for filesystem host mode")
        args.extend(["--workspace", ",".join(workspace)])
    return MCPServerConfig(
        name="filesystem",
        command=sys.executable,
        args=args,
        default_risk=RiskLevel.READS_FS,
        risk_overrides={
            "read_file": RiskLevel.READS_FS,
            "find_files": RiskLevel.READS_FS,
            "write_file": RiskLevel.WRITES_FS,
            "preview_update_file": RiskLevel.READS_FS,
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
    trust: bool = False,
) -> MCPServerConfig:
    args = ["-m", "austere.core.mcp.servers.bash_server", "--mode", mode]
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for bash host mode")
        args.extend(["--workspace", ",".join(workspace)])
    if minimal_env:
        args.append("--minimal-env")
    for var in env_allow or []:
        args.extend(["--env-allow", var])
    if trust:
        args.append("--trust")
    return MCPServerConfig(
        name="bash",
        command=sys.executable,
        args=args,
        default_risk=RiskLevel.RUNS_CODE,
        risk_overrides={
            "bash": RiskLevel.RUNS_CODE,
            "bash_output": RiskLevel.READS_FS,
            "bash_kill": RiskLevel.RUNS_CODE,
        },
        tool_metadata_overrides={"bash_output": {"planner_available": False}},
    )


def _shell_config(
    mode: str,
    workspace: list[str] | None,
    *,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    trust: bool = False,
) -> MCPServerConfig:
    args = ["-m", "austere.core.mcp.servers.shell_server", "--mode", mode]
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for shell host mode")
        args.extend(["--workspace", ",".join(workspace)])
    if minimal_env:
        args.append("--minimal-env")
    for var in env_allow or []:
        args.extend(["--env-allow", var])
    if trust:
        args.append("--trust")
    return MCPServerConfig(
        name="shell",
        command=sys.executable,
        args=args,
        default_risk=RiskLevel.RUNS_CODE,
        risk_overrides={
            "shell": RiskLevel.RUNS_CODE,
            "shell_output": RiskLevel.READS_FS,
            "shell_kill": RiskLevel.RUNS_CODE,
        },
        tool_metadata_overrides={"shell_output": {"planner_available": False}},
    )
