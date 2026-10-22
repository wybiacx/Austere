from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.contracts.provider import RiskLevel, RiskResolution, ToolCategory, ToolOutputHandling
from austere.core.tools.contracts.safety import SafetyReviewResult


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
    # Transient, approval-only: whether this specific first-party bash/shell
    # call will actually run inside the OS sandbox. None for unrelated tools or
    # unknown execution providers. Attached by ToolExecutor; never persisted.
    execution_sandboxed: bool | None = None
    # Transient, approval-only: the LLM safety-review verdict for execution
    # commands in the auto_edits mode (the only reviewing tier). Attached by
    # ToolExecutor before the approval prompt; never persisted.
    safety_review: SafetyReviewResult | None = None
    # Transient, approval-only: never journaled or projected to the model.
    risk_resolution: RiskResolution | None = None
