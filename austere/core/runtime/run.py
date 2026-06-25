from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.artifacts import ArtifactStore, InMemoryArtifactStore
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.event import Event
from austere.core.runtime.step import Step
from austere.core.tools.contracts.call import ToolCall


@dataclass
class RunState:
    iteration: int = 0
    steps: list[Step] = field(default_factory=list)
    current_node: str | None = None
    done: bool = False
    pending_tool_calls: list[ToolCall] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Run:
    id: str
    history: HistoryStore
    state: RunState = field(default_factory=RunState)
    artifacts: ArtifactStore = field(default_factory=InMemoryArtifactStore)
    events: list[Event] = field(default_factory=list)
