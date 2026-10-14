"""MCP server configuration, importable without loading the MCP SDK."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.tools.contracts.provider import RiskLevel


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
        return cls(
            name=config["name"],
            command=config.get("command", ""),
            args=list(config.get("args", [])),
            env=config.get("env"),
            cwd=config.get("cwd"),
            transport=config.get("transport", "stdio"),
            url=config.get("url", ""),
            headers=config.get("headers"),
            trust_env=_coerce_trust_env(config.get("trust_env", False)),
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
