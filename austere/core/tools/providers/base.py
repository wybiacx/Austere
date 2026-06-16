from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from austere.core.tools.result import ToolResult


class RiskLevel(StrEnum):
    SAFE = "safe"
    READS_FS = "reads_fs"
    WRITES_FS = "writes_fs"
    RUNS_CODE = "runs_code"
    NETWORK = "network"
    DANGEROUS = "dangerous"


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    schema: dict[str, Any]
    risk: RiskLevel = RiskLevel.SAFE
    provider: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class ToolProvider(Protocol):
    def list(self) -> list[ToolDefinition]: ...

    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...
