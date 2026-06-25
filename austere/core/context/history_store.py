from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.llm.messages import LLMMessage
from austere.core.tools.contracts.observation import ToolObservation


class HistoryItemKind(StrEnum):
    MESSAGE = "message"
    TOOL_RESULT = "tool_result"
    ARTIFACT = "artifact"
    SUMMARY = "summary"


@dataclass
class HistoryItem:
    id: str
    kind: HistoryItemKind
    content: Any
    metadata: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)


class HistoryStore:
    def __init__(self):
        self._items: dict[str, HistoryItem] = {}
        self._order: list[str] = []

    def append(self, item: HistoryItem) -> str:
        if item.id in self._items:
            raise ValueError(f"duplicate history item id: {item.id}")
        self._items[item.id] = item
        self._order.append(item.id)
        return item.id

    def append_message(
        self,
        message: LLMMessage,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        if not isinstance(message, LLMMessage):
            raise TypeError("HistoryStore.append_message() expects LLMMessage; dict messages are no longer accepted")
        return self.append(
            HistoryItem(
                id=str(uuid.uuid4()),
                kind=HistoryItemKind.MESSAGE,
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
        if observation.invocation_id:
            merged_metadata["invocation_id"] = observation.invocation_id
        if observation.recovery is not None:
            merged_metadata["recovered_from_journal"] = True
            merged_metadata["recovery_invocation_id"] = observation.recovery.invocation_id
        if metadata:
            merged_metadata.update(metadata)
        return self.append(
            HistoryItem(
                id=str(uuid.uuid4()),
                kind=HistoryItemKind.TOOL_RESULT,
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
            HistoryItem(
                id=str(uuid.uuid4()),
                kind=HistoryItemKind.ARTIFACT,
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

    def append_summary(self, text: str, *, metadata: dict[str, Any] | None = None) -> str:
        return self.append(
            HistoryItem(
                id=str(uuid.uuid4()),
                kind=HistoryItemKind.SUMMARY,
                content=text,
                metadata=metadata or {},
            )
        )

    def latest_summary(self) -> HistoryItem | None:
        for item_id in reversed(self._order):
            item = self._items[item_id]
            if item.kind == HistoryItemKind.SUMMARY:
                return item
        return None

    def items_after(self, item_id: str) -> Iterator[HistoryItem]:
        try:
            idx = self._order.index(item_id)
        except ValueError:
            return
        for after_id in self._order[idx + 1 :]:
            yield self._items[after_id]

    def get(self, id: str) -> HistoryItem | None:
        return self._items.get(id)

    def items(self, *, kind: HistoryItemKind | None = None) -> Iterator[HistoryItem]:
        for id in self._order:
            item = self._items[id]
            if kind is None or item.kind == kind:
                yield item

    def __len__(self) -> int:
        return len(self._order)
