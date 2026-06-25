from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.tools.contracts.result import ToolResult


@dataclass(frozen=True)
class ToolObservation:
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    result: ToolResult
    metadata: dict[str, Any] = field(default_factory=dict)
