from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from austere.core.artifacts import ArtifactStore, InMemoryArtifactStore
from austere.core.context.eviction import EvictionRecord
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm.messages import LLMMessage
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import RunState
from austere.core.runtime.step import Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation


@dataclass
class NodeContext:
    window: ContextWindow
    history: HistoryStore
    state: RunState
    run_id: str
    step_id: str
    node_id: str
    emit: Callable[[EventKind, dict[str, Any]], None]
    artifacts: ArtifactStore = field(default_factory=InMemoryArtifactStore)


@dataclass
class NodeResult:
    llm_messages: list[LLMMessage] = field(default_factory=list)
    message_metadata: dict[int, HistoryMetadata] = field(default_factory=dict)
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
    # gate 携带的工具结果淘汰记录:engine 在路由前落成 EVICTION 标记
    # (与 summary 落地同模式),后续节点 build 时读到并应用。
    eviction: EvictionRecord | None = None


class Node(Protocol):
    id: str

    async def run(self, ctx: NodeContext) -> NodeResult: ...
