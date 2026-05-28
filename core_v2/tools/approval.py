from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolApprovalResult:
    approved: bool
    feedback: str = ""
    reason: str = ""
    # Defaults are safe-by-default: an un-elaborated result halts the batch and
    # the graph. Approve paths must opt in explicitly via continue_batch=True
    # and continue_graph=True.
    continue_batch: bool = False
    continue_graph: bool = False
