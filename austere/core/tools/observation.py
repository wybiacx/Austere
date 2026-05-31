from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.tools.result import ToolResult


@dataclass(frozen=True)
class ToolObservation:
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    result: ToolResult
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_message(self) -> dict[str, Any]:
        content = self.result.text
        if self.result.artifacts:
            artifact_lines = [artifact.summary() for artifact in self.result.artifacts]
            suffix = "Artifacts:\n" + "\n".join(artifact_lines)
            content = f"{content}\n\n{suffix}" if content else suffix
        return {
            "role": "tool",
            "tool_call_id": self.tool_call_id,
            "content": content,
        }
