from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from core_v2.context.memory_store import MemoryStore
from core_v2.context.window import ContextWindow
from core_v2.runtime.event import EventKind
from core_v2.runtime.run import RunState
from core_v2.runtime.step import Usage
from core_v2.tools.call import ToolCall
from core_v2.tools.observation import ToolObservation


@dataclass
class NodeContext:
    window: ContextWindow
    memory: MemoryStore
    state: RunState
    run_id: str
    step_id: str
    node_id: str
    emit: Callable[[EventKind, dict[str, Any]], None]


@dataclass
class NodeResult:
    messages: list[dict[str, Any]] = field(default_factory=list)
    tool_observations: list[ToolObservation] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    output_text: str = ""
    reasoning: str = ""
    reasoning_details: list[dict[str, Any]] | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: bool = False
    outcome: str = ""
    summary: str = ""


class Node(Protocol):
    id: str

    async def run(self, ctx: NodeContext) -> NodeResult: ...
