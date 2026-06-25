from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AskUserQuestionResult:
    answered: bool
    answers: dict[str, Any] = field(default_factory=dict)
    feedback: str = ""
    continue_graph: bool = True
