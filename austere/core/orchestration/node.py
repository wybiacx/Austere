from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from austere.core.artifacts import ArtifactStore, InMemoryArtifactStore
from austere.core.context.memory_store import MemoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm.messages import LLMMessage
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import RunState
from austere.core.runtime.step import Usage
from austere.core.tools.call import ToolCall
from austere.core.tools.observation import ToolObservation


@dataclass
class NodeContext:
    window: ContextWindow
    memory: MemoryStore
    state: RunState
    run_id: str
    step_id: str
    node_id: str
    emit: Callable[[EventKind, dict[str, Any]], None]
    artifacts: ArtifactStore = field(default_factory=InMemoryArtifactStore)


@dataclass
class NodeResult:
    llm_messages: list[LLMMessage] = field(default_factory=list)
    # Deprecated Chat Completions projection kept during the Phase 3 transition.
    messages: list[dict[str, Any]] = field(default_factory=list)
    message_metadata: dict[int, dict[str, Any]] = field(default_factory=dict)
    tool_observations: list[ToolObservation] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    output_text: str = ""
    reasoning: str = ""
    reasoning_details: list[dict[str, Any]] | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: bool = False
    pause: bool = False
    outcome: str = ""
    summary: str = ""


class Node(Protocol):
    id: str

    async def run(self, ctx: NodeContext) -> NodeResult: ...
