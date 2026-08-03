from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.llm.messages import LLMMessage
from austere.core.tools.contracts.observation import ToolObservation


class HistoryItemKind(StrEnum):
    MESSAGE = "message"
    TOOL_RESULT = "tool_result"
    ARTIFACT = "artifact"
    SUMMARY = "summary"
    # 投影期工具结果淘汰标记；content 是 EvictionRecord dict
    # （austere.core.context.eviction）。标记本身不进 LLM 投影。
    EVICTION = "eviction"


@dataclass
class HistoryItem:
    id: str
    kind: HistoryItemKind
    content: Any
    metadata: HistoryMetadata = field(default_factory=HistoryMetadata)
    ts: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, HistoryMetadata):
            raise TypeError("HistoryItem.metadata expects HistoryMetadata; dict metadata is no longer accepted")


class HistoryStore:
    def __init__(self):
        self._items: dict[str, HistoryItem] = {}
        self._order: list[str] = []

    def append(self, item: HistoryItem) -> str:
        if not isinstance(item.metadata, HistoryMetadata):
            raise TypeError("HistoryStore.append() expects HistoryItem.metadata to be HistoryMetadata")
        if item.id in self._items:
            raise ValueError(f"duplicate history item id: {item.id}")
        self._items[item.id] = item
        self._order.append(item.id)
        return item.id

    def append_message(
        self,
        message: LLMMessage,
        *,
        metadata: HistoryMetadata | None = None,
    ) -> str:
        if not isinstance(message, LLMMessage):
            raise TypeError("HistoryStore.append_message() expects LLMMessage; dict messages are no longer accepted")
        return self.append(
            HistoryItem(
                id=str(uuid.uuid4()),
                kind=HistoryItemKind.MESSAGE,
                content=message,
                metadata=_metadata_or_default(metadata, "HistoryStore.append_message()"),
            )
        )

    def append_tool_observation(
        self,
        observation: ToolObservation,
        *,
        metadata: HistoryMetadata | None = None,
    ) -> str:
        metadata = _metadata_or_default(metadata, "HistoryStore.append_tool_observation()")
        merged_metadata = tool_observation_metadata(observation).merge(metadata)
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
        metadata: HistoryMetadata | None = None,
    ) -> str:
        metadata = _metadata_or_default(metadata, "HistoryStore.append_artifact_ref()")
        merged_metadata = artifact_ref_metadata(artifact).merge(metadata)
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
        metadata: HistoryMetadata | None = None,
    ) -> str:
        return self.append_artifact_ref(artifact.to_ref(), metadata=metadata)

    def append_eviction(self, content: dict, *, metadata: HistoryMetadata | None = None) -> str:
        # content 的形状由 austere.core.context.eviction.EvictionRecord 定义；
        # 这里保持 dict 以免 history_store 反向依赖 eviction 模块。
        return self.append(
            HistoryItem(
                id=str(uuid.uuid4()),
                kind=HistoryItemKind.EVICTION,
                content=dict(content),
                metadata=_metadata_or_default(metadata, "HistoryStore.append_eviction()"),
            )
        )

    def append_summary(self, text: str, *, metadata: HistoryMetadata | None = None) -> str:
        return self.append(
            HistoryItem(
                id=str(uuid.uuid4()),
                kind=HistoryItemKind.SUMMARY,
                content=text,
                metadata=_metadata_or_default(metadata, "HistoryStore.append_summary()"),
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


def tool_observation_metadata(observation: ToolObservation) -> HistoryMetadata:
    return HistoryMetadata(
        tool_call_id=observation.tool_call_id,
        tool_name=observation.tool_name,
        arguments=observation.arguments,
        invocation_id=observation.invocation_id,
        recovered_from_journal=observation.recovery is not None,
        recovery_invocation_id=observation.recovery.invocation_id if observation.recovery is not None else "",
    )


def artifact_ref_metadata(artifact: ArtifactRef) -> HistoryMetadata:
    return HistoryMetadata(artifact_id=artifact.id, name=artifact.name, kind=artifact.kind)


def _metadata_or_default(metadata: HistoryMetadata | None, owner: str) -> HistoryMetadata:
    if metadata is None:
        return HistoryMetadata()
    if not isinstance(metadata, HistoryMetadata):
        raise TypeError(f"{owner} expects HistoryMetadata; dict metadata is no longer accepted")
    return metadata
