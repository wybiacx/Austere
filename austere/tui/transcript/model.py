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
        self.on_change = on_change
        self._next_id = 0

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
        self._changed()

    def remove(self, block_ids: set[int]) -> None:
        self.blocks = [block for block in self.blocks if block.id not in block_ids]
        self.positions = {block.id: index for index, block in enumerate(self.blocks)}
        self._changed()

    def clear(self) -> None:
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
        self._changed()

    def _changed(self) -> None:
        self.revision += 1
        if self.on_change is not None:
            self.on_change()
