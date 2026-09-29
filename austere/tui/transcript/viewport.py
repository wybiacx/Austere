"""Block-anchored scrolling; work scales with the viewport, not the history."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable

from austere.tui.transcript.model import TranscriptBlock, TranscriptStore
from austere.tui.transcript.render import Row, render_block


class TranscriptViewport:
    def __init__(
        self,
        store: TranscriptStore,
        render: Callable[[TranscriptBlock, int], list[Row]] = render_block,
    ) -> None:
        self.store = store
        self.render = render
        self.following = True
        self.anchor: tuple[int, int] | None = None
        self.width = 80
        self.height = 1
        self._seen_revision = store.revision
        self._cache: OrderedDict[tuple[int, int, int], list[Row]] = OrderedDict()
        self._cached_rows = 0

    @property
    def unread(self) -> bool:
        return not self.following and self._seen_revision != self.store.revision

    def _rows(self, index: int) -> list[Row]:
        block = self.store.blocks[index]
        key = (block.id, block.version, self.width)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        rows = self.render(block, self.width) or [[]]
        self._cache[key] = rows
        self._cached_rows += len(rows)
        # Keep one oversize visible block, but never accumulate all old layouts.
        while len(self._cache) > 1 and (len(self._cache) > 256 or self._cached_rows > 20_000):
            _key, evicted = self._cache.popitem(last=False)
            self._cached_rows -= len(evicted)
        return rows

    def _bottom(self) -> tuple[int, int]:
        if not self.store.blocks:
            return 0, 0
        remaining = max(1, self.height)
        index = len(self.store.blocks) - 1
        while index >= 0:
            count = len(self._rows(index))
            if count >= remaining:
                return index, count - remaining
            remaining -= count
            index -= 1
        return 0, 0

    def _position(self) -> tuple[int, int]:
        if self.following or self.anchor is None:
            return self._bottom()
        block_id, row = self.anchor
        index = self.store.positions.get(block_id)
        if index is None:
            return self._bottom()
        return min((index, min(row, len(self._rows(index)) - 1)), self._bottom())

    def _remember(self, position: tuple[int, int]) -> None:
        if self.store.blocks:
            index, row = position
            self.anchor = self.store.blocks[index].id, row
        else:
            self.anchor = None

    def visible(self, width: int, height: int) -> list[Row]:
        self.width = max(1, width)
        self.height = max(1, height)
        if not self.store.blocks:
            self.anchor = None
            return []
        index, row = position = self._position()
        self._remember(position)
        if self.following:
            self._seen_revision = self.store.revision
        result: list[Row] = []
        while index < len(self.store.blocks) and len(result) < self.height:
            rows = self._rows(index)
            result.extend(rows[row : row + self.height - len(result)])
            index += 1
            row = 0
        return result

    def scroll(self, delta: int) -> None:
        if not self.store.blocks:
            return
        index, row = self._position()
        if self.following:
            self._seen_revision = self.store.revision
        self.following = False
        if delta < 0:
            remaining = -delta
            while remaining > row and index > 0:
                remaining -= row + 1
                index -= 1
                row = len(self._rows(index)) - 1
            row = max(0, row - remaining)
        else:
            row += delta
            while index < len(self.store.blocks) - 1 and row >= len(self._rows(index)):
                row -= len(self._rows(index))
                index += 1
            row = min(row, len(self._rows(index)) - 1)
        bottom = self._bottom()
        position = min((index, row), bottom)
        self._remember(position)
        if delta > 0 and position == bottom:
            self.end()

    def home(self) -> None:
        if self.following:
            self._seen_revision = self.store.revision
        self.following = False
        self._remember((0, 0))

    def end(self) -> None:
        self.following = True
        self.anchor = None
        self._seen_revision = self.store.revision

    def reset(self) -> None:
        self._cache.clear()
        self._cached_rows = 0
        self.end()
