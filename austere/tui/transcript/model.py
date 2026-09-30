"""Retained print operations with stable identities and explicit updates."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TranscriptBlock:
    id: int
    version: int
    objects: tuple[Any, ...]
    options: dict[str, Any]

    def render_inputs(self) -> tuple[tuple[Any, ...], dict[str, Any]]:
        # Rich renderables may mutate caches or even their text while drawing.
        # Published versions stay pristine; each renderer owns its working copy.
        return deepcopy((self.objects, self.options))


class TranscriptStore:
    """Owned by one frontend session and mutated on its event-loop thread.

    Rich objects are copied at publication: callers may keep building a Text or
    Table after printing it, but an old transcript block must not change with it.
    Layout caches retain only derived rows; evicting them never deletes sources.
    """

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self.blocks: list[TranscriptBlock] = []
        self.positions: dict[int, int] = {}
        self.revision = 0
        self.destructive_revision = 0
        self.on_change = on_change
        self._next_id = 0
        self._pin: TranscriptRevision | None = None

    def append(self, objects: tuple[Any, ...], options: dict[str, Any]) -> int:
        block_id = self._next_id
        self._next_id += 1
        self.positions[block_id] = len(self.blocks)
        self.blocks.append(TranscriptBlock(block_id, 0, deepcopy(objects), dict(options)))
        self._changed()
        return block_id

    def update(self, block_id: int, objects: tuple[Any, ...], options: dict[str, Any]) -> None:
        index = self.positions[block_id]
        previous = self.blocks[index]
        if self._pin is not None and self._pin.valid and index < self._pin.count:
            self._pin.previous.setdefault(index, previous)
        self.blocks[index] = TranscriptBlock(block_id, previous.version + 1, deepcopy(objects), dict(options))
        self._changed()

    def remove_from(self, block_id: int) -> None:
        """Remove the tail of an abandoned stream attempt, not earlier messages."""
        index = self.positions.get(block_id)
        if index is None:
            return
        for block in self.blocks[index:]:
            del self.positions[block.id]
        del self.blocks[index:]
        self.destructive_revision += 1
        self._changed()

    def remove(self, block_ids: set[int]) -> None:
        if block_ids.intersection(self.positions):
            self.destructive_revision += 1
        self.blocks = [block for block in self.blocks if block.id not in block_ids]
        self.positions = {block.id: index for index, block in enumerate(self.blocks)}
        self._changed()

    def clear(self) -> None:
        self.destructive_revision += 1
        self.blocks.clear()
        self.positions.clear()
        self._changed()

    def replace(self, other: TranscriptStore) -> None:
        # Keep identities unique within the destination even across replay swaps.
        blocks = [
            TranscriptBlock(self._next_id + index, 0, block.objects, block.options)
            for index, block in enumerate(other.blocks)
        ]
        self._next_id += len(blocks)
        self.blocks = blocks
        self.positions = {block.id: index for index, block in enumerate(blocks)}
        self.destructive_revision += 1
        self._changed()

    def snapshot(self) -> TranscriptStore:
        """Pin published versions without recopying their already-owned objects."""
        snapshot = TranscriptStore()
        snapshot.blocks = list(self.blocks)
        snapshot.positions = dict(self.positions)
        snapshot.revision = self.revision
        snapshot.destructive_revision = self.destructive_revision
        snapshot._next_id = self._next_id
        return snapshot

    def pin(self) -> TranscriptRevision:
        if self._pin is None or not self._pin.valid or self._pin.revision != self.revision:
            if self._pin is not None:
                self._pin.release()
            self._pin = TranscriptRevision(self)
        return self._pin

    def _changed(self) -> None:
        self.revision += 1
        if self._pin is not None and not self._pin.valid:
            self._pin.release()
            self._pin = None
        if self.on_change is not None:
            self.on_change()


class TranscriptRevision:
    """One displayed revision, retaining only the first old version per changed block."""

    def __init__(self, store: TranscriptStore) -> None:
        self.store = store
        self.revision = store.revision
        self.destructive_revision = store.destructive_revision
        self.count = len(store.blocks)
        self.previous: dict[int, TranscriptBlock] = {}
        self.active = True

    @property
    def valid(self) -> bool:
        return self.active and self.destructive_revision == self.store.destructive_revision

    def release(self) -> None:
        self.active = False
        self.previous.clear()

    def snapshot(self) -> TranscriptStore:
        if not self.valid:
            raise ValueError("displayed transcript revision is no longer available")
        snapshot = TranscriptStore()
        snapshot.blocks = self.store.blocks[: self.count]
        for index, block in self.previous.items():
            snapshot.blocks[index] = block
        snapshot.positions = {block.id: index for index, block in enumerate(snapshot.blocks)}
        snapshot.revision = self.revision
        snapshot.destructive_revision = self.destructive_revision
        snapshot._next_id = self.store._next_id
        return snapshot
