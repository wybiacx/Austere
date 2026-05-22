from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolApprovalResult:
    approved: bool
    feedback: str = ""
    reason: str = ""
    continue_batch: bool = False
    continue_graph: bool = True
