
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from core_v2.tools.result import ToolResult

class RiskLevel(str, Enum):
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

    def to_openai_schema(self) -> dict[str, Any]:
        if self.schema.get("type") == "function":
            return self.schema
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.schema,
            },
        }

class ToolProvider(Protocol):
    
    def list(self) -> list[ToolDefinition]: ...

    def schemas(self) -> list[dict[str, Any]]: ...
    
    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...
