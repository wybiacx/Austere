from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

@dataclass
class TruncationReport:
    original_tokens: int = 0
    final_tokens: int = 0
    truncated_items: int = 0
    strategy: str = ""
    
@dataclass
class ContextWindow:
    messages: list[dict[str, Any]] = field(default_factory=list)
    tools: list[dict[str, Any]] | None = None
    estimated_tokens: int = 0
    truncation_report: TruncationReport | None = None