from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core_v2.artifacts import ArtifactStore, InMemoryArtifactStore
from core_v2.runtime.step import Step
from core_v2.runtime.event import Event
from core_v2.context.memory_store import MemoryStore
from core_v2.tools.call import ToolCall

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
    memory: MemoryStore
    state: RunState = field(default_factory=RunState)
    artifacts: ArtifactStore = field(default_factory=InMemoryArtifactStore)
    events: list[Event] = field(default_factory=list)
    
