from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core_v2.tools.result import ToolResult


@dataclass(frozen=True)
class ToolObservation:
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    result: ToolResult
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_message(self) -> dict[str, Any]:
        return {
            "role": "tool",
            "tool_call_id": self.tool_call_id,
            "content": self.result.text,
        }
