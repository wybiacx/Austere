"""MCP server configuration, importable without loading the MCP SDK."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.tools.contracts.provider import RiskLevel

HTTP_TRANSPORTS = frozenset({"streamable-http", "sse"})


@dataclass(frozen=True)
class MCPTimeouts:
    """Per-server time limits in seconds.

    ``connect`` and ``read`` are HTTP transport timeouts; their defaults are the
    MCP SDK's ``MCP_DEFAULT_TIMEOUT`` / ``MCP_DEFAULT_SSE_READ_TIMEOUT`` (copied
    so this module stays importable without the SDK). ``tool_call`` bounds one
    ``tools/call`` on any transport; ``None`` means no limit.
    """

    connect: float = 30.0
    read: float = 300.0
    tool_call: float | None = None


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
    trust_env: bool = False
    timeout: MCPTimeouts = field(default_factory=MCPTimeouts)
    default_risk: RiskLevel | None = None
    risk_overrides: dict[str, RiskLevel] = field(default_factory=dict)
    provider_metadata: dict[str, Any] = field(default_factory=dict)
    tool_provider_metadata_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_mapping(
        cls,
        config: dict[str, Any],
        *,
        default_risk: RiskLevel = RiskLevel.SAFE,
    ) -> MCPServerConfig:
        legacy_fields = {
            "metadata": "provider_metadata",
            "tool_metadata_overrides": "tool_provider_metadata_overrides",
        }
        for legacy_name, replacement in legacy_fields.items():
            if legacy_name in config:
                raise ValueError(f"MCP server config field '{legacy_name}' was removed; use '{replacement}' instead.")
        transport = config.get("transport", "stdio")
        return cls(
            name=config["name"],
            command=config.get("command", ""),
            args=list(config.get("args", [])),
            env=config.get("env"),
            cwd=config.get("cwd"),
            transport=transport,
            url=config.get("url", ""),
            headers=config.get("headers"),
            trust_env=_coerce_trust_env(config.get("trust_env", False)),
            timeout=_coerce_timeout(config.get("timeout"), transport=transport),
            default_risk=_coerce_risk(config.get("default_risk", default_risk)),
            risk_overrides={name: _coerce_risk(risk) for name, risk in config.get("risk_overrides", {}).items()},
            provider_metadata=dict(config.get("provider_metadata", {})),
            tool_provider_metadata_overrides={
                name: dict(metadata) for name, metadata in config.get("tool_provider_metadata_overrides", {}).items()
            },
        )


def _coerce_risk(value: RiskLevel | str) -> RiskLevel:
    return value if isinstance(value, RiskLevel) else RiskLevel(value)


def _coerce_trust_env(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError("MCP server config field 'trust_env' must be a boolean.")


def _coerce_timeout(value: Any, *, transport: str) -> MCPTimeouts:
    if value is None:
        return MCPTimeouts()
    if isinstance(value, MCPTimeouts):
        timeouts = value
    else:
        if not isinstance(value, dict):
            raise ValueError("MCP server config field 'timeout' must be an object.")
        unknown = sorted(set(value) - {"connect", "read", "tool_call"})
        if unknown:
            raise ValueError(f"MCP server config field 'timeout' has unknown keys: {', '.join(unknown)}.")
        if transport not in HTTP_TRANSPORTS:
            http_only = sorted({"connect", "read"} & set(value))
            if http_only:
                raise ValueError(
                    f"MCP server config 'timeout.{http_only[0]}' applies only to streamable-http and sse servers."
                )
        defaults = MCPTimeouts()
        timeouts = MCPTimeouts(
            connect=_positive_seconds(value, "connect", defaults.connect),
            read=_positive_seconds(value, "read", defaults.read),
            tool_call=_positive_seconds(value, "tool_call", None),
        )
    if transport in HTTP_TRANSPORTS and timeouts.tool_call is not None and timeouts.tool_call > timeouts.read:
        # A JSON response sends nothing until the tool finishes, so the HTTP read
        # timeout would fire first and the call limit could never apply.
        raise ValueError(
            f"MCP server config 'timeout.tool_call' ({timeouts.tool_call:g}s) must not exceed "
            f"'timeout.read' ({timeouts.read:g}s)."
        )
    return timeouts


def _positive_seconds(mapping: dict[str, Any], key: str, default: float | None) -> float | None:
    if key not in mapping:
        return default
    value = mapping[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError(f"MCP server config 'timeout.{key}' must be a positive number of seconds.")
    return float(value)
