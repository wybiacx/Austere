from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterator
import time
import uuid

from core_v2.artifacts import Artifact, ArtifactRef
from core_v2.tools.observation import ToolObservation


class ItemKind(str, Enum):
    MESSAGE = "message"
    TOOL_RESULT = "tool_result"
    ARTIFACT = "artifact"
    SUMMARY = "summary"

@dataclass
class MemoryItem:
    id: str
    kind: ItemKind
    content: Any
    metadata: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

class MemoryStore:
    
    def __init__(self):
        self._items: dict[str, MemoryItem] = {}
        self._order: list[str] = []
    
    def append(self, item: MemoryItem) -> str:
        if item.id in self._items:
            raise ValueError(f"duplicate memory item id: {item.id}")
        self._items[item.id] = item
        self._order.append(item.id)
        return item.id

    def append_message(self, message: dict[str, Any], *, metadata: dict[str, Any] | None = None) -> str:
        return self.append(
            MemoryItem(
                id=str(uuid.uuid4()),
                kind=ItemKind.MESSAGE,
                content=message,
                metadata=metadata or {},
            )
        )

    def append_tool_observation(
        self,
        observation: ToolObservation,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        merged_metadata = {
            "tool_call_id": observation.tool_call_id,
            "tool_name": observation.tool_name,
            "arguments": observation.arguments,
        }
        if metadata:
            merged_metadata.update(metadata)
        return self.append(
            MemoryItem(
                id=str(uuid.uuid4()),
                kind=ItemKind.TOOL_RESULT,
                content=observation,
                metadata=merged_metadata,
            )
        )

    def append_artifact_ref(
        self,
        artifact: ArtifactRef,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        merged_metadata = {"artifact_id": artifact.id, "name": artifact.name, "kind": artifact.kind}
        if metadata:
            merged_metadata.update(metadata)
        return self.append(
            MemoryItem(
                id=str(uuid.uuid4()),
                kind=ItemKind.ARTIFACT,
                content=artifact,
                metadata=merged_metadata,
            )
        )

    def append_artifact(
        self,
        artifact: Artifact,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        return self.append_artifact_ref(artifact.to_ref(), metadata=metadata)

    def get(self, id:str) -> MemoryItem | None:
        return self._items.get(id)
    
    def items(self, *, kind: ItemKind | None = None) -> Iterator[MemoryItem]:
        for id in self._order:
            item = self._items[id]
            if kind is None or item.kind == kind:
                yield item
    
    def __len__(self) -> int:
        return len(self._order)
