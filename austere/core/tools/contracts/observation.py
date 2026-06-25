from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from austere.core.tools.contracts.result import ToolResult


@dataclass(frozen=True)
class ToolRecovery:
    source: Literal["journal"]
    invocation_id: str


@dataclass(frozen=True)
class ToolObservation:
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    result: ToolResult
    invocation_id: str = ""
    recovery: ToolRecovery | None = None
