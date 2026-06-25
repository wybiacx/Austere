from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory, ToolOutputHandling


@dataclass(frozen=True)
class ToolInvocation:
    tool_name: str
    arguments: dict[str, Any]
    run_id: str
    node_id: str
    step_id: str = ""
    tool_call_id: str = ""
    risk: RiskLevel | None = None
    provider: str = ""
    category: ToolCategory | None = None
    output_handling: ToolOutputHandling = field(default_factory=ToolOutputHandling)
    # Transient, approval-only: the provider's read-only preview of a mutating
    # call. Attached by ToolExecutor before the approval prompt; never persisted.
    preview: ToolPreview | None = None
