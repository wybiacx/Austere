"""Retained print operations with stable identities and explicit updates."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, Literal

TailKind = Literal["status", "tasks"]
_KEEP_DETAILS = object()


@dataclass(frozen=True)
class TranscriptBlock:
    id: int
    version: int
    objects: tuple[Any, ...]
    options: dict[str, Any]
    details: tuple[Any, ...] | None = None
    detail_layout: Any = None

    def shows_details(self, width: int, expanded: bool) -> bool:
        return (
            expanded and self.details is not None and (self.detail_layout is None or self.detail_layout.width == width)
        )

    def for_display(self, expanded: bool) -> TranscriptBlock:
        return replace(self, objects=self.details, details=None) if expanded and self.details is not None else self

    def render_inputs(self) -> tuple[tuple[Any, ...], dict[str, Any]]:
        # Rich renderables may mutate caches or even their text while drawing.
        # Published versions stay pristine; each renderer owns its working copy.
        return deepcopy((self.objects, self.options))


class TranscriptStore:
    """Session-owned presentation, with a chronological body and two trailing slots."""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self.blocks: list[TranscriptBlock] = []
        self.positions: dict[int, int] = {}
        self.revision = 0
        self.content_revision = 0
        self.destructive_revision = 0
        self.expanded = False
        self.on_change = on_change
        self._next_id = 0
        self._tail: dict[TailKind, int] = {}
        self._pin: TranscriptRevision | None = None

    @property
    def body_count(self) -> int:
        return len(self.blocks) - len(self._tail)

    def _insert(self, index: int, objects: tuple[Any, ...], options: dict[str, Any], details=None) -> int:
        block_id = self._next_id
        self._next_id += 1
        self.blocks.insert(index, TranscriptBlock(block_id, 0, deepcopy(objects), dict(options), deepcopy(details)))
        for position in range(index, len(self.blocks)):
            self.positions[self.blocks[position].id] = position
        return block_id

    def append(self, objects: tuple[Any, ...], options: dict[str, Any], *, details=None) -> int:
        block_id = self._insert(self.body_count, objects, options, details)
        self._changed()
        return block_id

    def update(
        self, block_id: int, objects: tuple[Any, ...], options: dict[str, Any], *, details=_KEEP_DETAILS, content=True
    ) -> None:
        index = self.positions[block_id]
        previous = self.blocks[index]
        if self._pin is not None and self._pin.valid and index < self._pin.body_count:
            self._pin.previous.setdefault(index, previous)
        self.blocks[index] = TranscriptBlock(
            block_id,
            previous.version + 1,
            deepcopy(objects),
            dict(options),
            previous.details if details is _KEEP_DETAILS else deepcopy(details),
            previous.detail_layout if details is _KEEP_DETAILS else None,
        )
        self._changed(content=content)

    def publish_details(self, block_id: int, details: tuple[Any, ...], layout=None) -> None:
        index = self.positions[block_id]
        previous = self.blocks[index]
        if self._pin is not None and self._pin.valid and index < self._pin.body_count:
            self._pin.previous.setdefault(index, previous)
        self.blocks[index] = replace(
            previous, version=previous.version + 1, details=deepcopy(details), detail_layout=layout
        )
        self._changed(content=False)

    def set_tail(
        self, kind: TailKind, objects: tuple[Any, ...] | None, options: dict[str, Any] | None = None, *, content=True
    ) -> int | None:
        if kind not in ("status", "tasks"):
            raise ValueError(f"unknown transcript tail: {kind}")
        block_id = self._tail.get(kind)
        if objects is None:
            if block_id is not None:
                self.remove({block_id})
            return None
        if block_id is not None:
            self.update(block_id, objects, options or {}, content=content)
        else:
            index = self.body_count if kind == "status" else len(self.blocks)
            block_id = self._insert(index, objects, options or {})
            self._tail[kind] = block_id
            self._changed(content=content)
        return block_id

    def finish_tail(self, kind: TailKind, objects: tuple[Any, ...], options: dict[str, Any]) -> int:
        # Only the leading status slot can become chronological without moving.
        if kind != "status":
            raise ValueError("only a turn status can become a historical record")
        block_id = self.set_tail(kind, objects, options)
        del self._tail[kind]
        return block_id

    def set_expanded(self, expanded: bool) -> None:
        if self.expanded != expanded:
            self.expanded = expanded
            self.destructive_revision += 1
            self._changed(content=False)

    def remove_from(self, block_id: int) -> None:
        """Remove an abandoned chronological tail, never the session's trailing slots."""
        index = self.positions.get(block_id)
        if index is not None:
            self.remove({block.id for block in self.blocks[index : self.body_count]})

    def remove(self, block_ids: set[int]) -> None:
        if not block_ids.intersection(self.positions):
            return
        self.destructive_revision += 1
        self.blocks = [block for block in self.blocks if block.id not in block_ids]
        self.positions = {block.id: index for index, block in enumerate(self.blocks)}
        self._tail = {kind: block_id for kind, block_id in self._tail.items() if block_id not in block_ids}
        self._changed()

    def clear(self) -> None:
        self.destructive_revision += 1
        self.blocks.clear()
        self.positions.clear()
        self._tail.clear()
        self.expanded = False
        self._changed()

    def replace(self, other: TranscriptStore) -> None:
        # Keep identities unique within the destination even across replay swaps.
        blocks = [replace(block, id=self._next_id + index, version=0) for index, block in enumerate(other.blocks)]
        self._tail = {kind: self._next_id + other.positions[block_id] for kind, block_id in other._tail.items()}
        self._next_id += len(blocks)
        self.blocks = blocks
        self.positions = {block.id: index for index, block in enumerate(blocks)}
        # Summary/detail is the reader's mode, not the history's: a resume or a
        # rollback swaps the history under it and keeps the mode (D51). Only
        # `clear()` — a new conversation — returns to summaries.
        self.destructive_revision += 1
        self._changed()

    def snapshot(self) -> TranscriptStore:
        """Pin published versions without recopying their already-owned objects."""
        snapshot = TranscriptStore()
        snapshot.blocks = list(self.blocks)
        snapshot.positions = dict(self.positions)
        snapshot.revision = self.revision
        snapshot.content_revision = self.content_revision
        snapshot.destructive_revision = self.destructive_revision
        snapshot.expanded = self.expanded
        snapshot._tail = dict(self._tail)
        snapshot._next_id = self._next_id
        return snapshot

    def pin(self) -> TranscriptRevision:
        if self._pin is None or not self._pin.valid or self._pin.revision != self.revision:
            if self._pin is not None:
                self._pin.release()
            self._pin = TranscriptRevision(self)
        return self._pin

    def _changed(self, *, content=True) -> None:
        self.revision += 1
        if content:
            self.content_revision += 1
        if self._pin is not None and not self._pin.valid:
            self._pin.release()
            self._pin = None
        if self.on_change is not None:
            self.on_change()


class TranscriptRevision:
    """A stable prefix plus at most two trailing blocks, not a per-frame history copy."""

    def __init__(self, store: TranscriptStore) -> None:
        self.store = store
        self.revision = store.revision
        self.content_revision = store.content_revision
        self.destructive_revision = store.destructive_revision
        self.expanded = store.expanded
        self.count = len(store.blocks)
        self.body_count = store.body_count
        self.tail = tuple(store.blocks[index] for index in range(self.body_count, self.count))
        self.previous: dict[int, TranscriptBlock] = {}
        self.active = True

    @property
    def valid(self) -> bool:
        return self.active and self.destructive_revision == self.store.destructive_revision

    def release(self) -> None:
        self.active = False
        self.previous.clear()
        self.tail = ()

    def snapshot(self) -> TranscriptStore:
        if not self.valid:
            raise ValueError("displayed transcript revision is no longer available")
        snapshot = TranscriptStore()
        snapshot.blocks = self.store.blocks[: self.body_count]
        for index, block in self.previous.items():
            snapshot.blocks[index] = block
        snapshot.blocks.extend(self.tail)
        snapshot.positions = {block.id: index for index, block in enumerate(snapshot.blocks)}
        snapshot.revision = self.revision
        snapshot.content_revision = self.content_revision
        snapshot.destructive_revision = self.destructive_revision
        snapshot.expanded = self.expanded
        snapshot._next_id = self.store._next_id
        return snapshot
