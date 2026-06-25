from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.context.window import ContextWindow
from austere.core.runtime.event import Event
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Usage:
        return cls(
            prompt_tokens=d.get("prompt_tokens", 0),
            completion_tokens=d.get("completion_tokens", 0),
            total_tokens=d.get("total_tokens", 0),
        )


@dataclass
class StepOutput:
    reasoning: str = ""
    text: str = ""
    error: str | None = None
    reasoning_details: list[dict[str, Any]] | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_observations: list[ToolObservation] = field(default_factory=list)
    outcome: str = ""


@dataclass
class Step:
    id: str
    node_id: str
    inputs: ContextWindow
    output: StepOutput
    usage: Usage
    duration_ms: int = 0
    events: list[Event] = field(default_factory=list)
