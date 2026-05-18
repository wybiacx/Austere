from dataclasses import dataclass


@dataclass(frozen=True)
class ToolApprovalResult:
    approved: bool
    feedback: str = ""

