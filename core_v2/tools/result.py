from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class ToolResult:
    status: Literal["ok", "error", "denied", "timeout"]
    text: str = ""
    data: Any = None
    artifacts: list[Any] = field(default_factory=list)
    error: str | None = None
    exit_code: int | None = None
    duration_ms: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
