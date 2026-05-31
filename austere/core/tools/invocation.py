from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.tools.providers.base import RiskLevel


@dataclass(frozen=True)
class ToolInvocation:
    tool_name: str
    arguments: dict[str, Any]
    run_id: str
    node_id: str
    tool_call_id: str = ""
    risk: RiskLevel | None = None
    provider: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
