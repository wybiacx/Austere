"""Block-anchored scrolling; work scales with the viewport, not the history."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from austere.tui.transcript.model import TranscriptBlock, TranscriptRevision, TranscriptStore
from austere.tui.transcript.render import Row, render_block


class TranscriptViewport:
    def __init__(
        self,
        store: TranscriptStore,
        render: Callable[[TranscriptBlock, int], list[Row]] = render_block,
        *,
        visible_count: Callable[[], int] | None = None,
    ) -> None:
        self.store = store
        self.render = render
        self._visible_count = visible_count
        self.on_present: Callable[[TranscriptFrame], None] | None = None
        self.following = True
        self.anchor: tuple[int, int] | None = None
        self._reflow_anchor: tuple[int, int] | None = None
        self.width = 80
        self.height = 1
        self._seen_revision = store.content_revision
        self._cache: OrderedDict[tuple[int, int, int, bool], Sequence[Row]] = OrderedDict()
        self._cached_rows = 0
        self.presented: TranscriptFrame | None = None

    @property
    def block_count(self) -> int:
        return self._visible_count() if self._visible_count is not None else len(self.store.blocks)

    @property
    def unread(self) -> bool:
        return not self.following and self._seen_revision != self.store.content_revision

    def _rows(self, index: int) -> Sequence[Row]:
        block = self.store.blocks[index]
        key = (block.id, block.version, self.width, self.store.expanded)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        expanded = block.shows_details(self.width, self.store.expanded)
        if expanded and block.detail_layout is not None:
            rows = block.detail_layout.rows()
        else:
            rows = self.render(block.for_display(expanded), self.width) or [[]]
        self._cache[key] = rows
        self._cached_rows += len(rows)
        # Keep one oversize visible block, but never accumulate all old layouts.
        while len(self._cache) > 1 and (len(self._cache) > 256 or self._cached_rows > 20_000):
            _key, evicted = self._cache.popitem(last=False)
            self._cached_rows -= len(evicted)
        return rows

    def _bottom(self) -> tuple[int, int]:
        remaining = max(1, self.height)
        index = self.block_count - 1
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
        if index is None or index >= self.block_count:
            return self._bottom()
        return min((index, min(row, len(self._rows(index)) - 1)), self._bottom())

    def _remember(self, position: tuple[int, int]) -> None:
        if self.block_count:
            index, row = position
            self.anchor = self.store.blocks[index].id, row
        else:
            self.anchor = None

    def cancel_reflow_anchor(self) -> None:
        if self._reflow_anchor is not None and self.presented is not None and self.presented.valid:
            self.anchor = self.presented.anchor
        self._reflow_anchor = None

    def _reflow_ready(self, width: int) -> bool:
        index = self.store.positions.get(self._reflow_anchor[0]) if self._reflow_anchor else None
        if index is None or index >= self.block_count:
            return False
        block = self.store.blocks[index]
        return block.detail_layout is not None and block.shows_details(width, self.store.expanded)

    def _prepare_reflow(self, width: int) -> None:
        if self.following or not self.store.expanded:
            self._reflow_anchor = None
            return
        if self._reflow_anchor is None and width != self.width and self.anchor is not None:
            index = self.store.positions.get(self.anchor[0])
            if index is not None and index < self.block_count:
                block = self.store.blocks[index]
                if block.detail_layout is not None and block.shows_details(self.width, True):
                    self._reflow_anchor = self.anchor
        if self._reflow_anchor is not None:
            index = self.store.positions.get(self._reflow_anchor[0])
            if index is None or index >= self.block_count:
                self._reflow_anchor = None
            elif self._reflow_ready(width):
                self.anchor = self._reflow_anchor

    def visible(self, width: int, height: int) -> list[Row]:
        return [row for _position, row in self.visible_entries(width, height)]

    def visible_entries(self, width: int, height: int) -> list[tuple[tuple[int, int], Row]]:
        self._prepare_reflow(max(1, width))
        self.width = max(1, width)
        self.height = max(1, height)
        count = self.block_count
        if not count:
            self.anchor = None
            return []
        index, row = position = self._position()
        self._remember(position)
        if self.following:
            self._seen_revision = self.store.content_revision
        result: list[tuple[tuple[int, int], Row]] = []
        while index < count and len(result) < self.height:
            rows = self._rows(index)
            block_id = self.store.blocks[index].id
            result.extend(
                ((block_id, offset), rows[offset])
                for offset in range(row, min(len(rows), row + self.height - len(result)))
            )
            index += 1
            row = 0
        return result

    def layout(self, width: int, height: int) -> TranscriptFrame:
        entries = self.visible_entries(width, height)
        return TranscriptFrame(
            self, entries, self.width, self.height, self.anchor, self.store.revision, self.unread, self.block_count
        )

    def snapshot(self, frame: TranscriptFrame | None = None) -> TranscriptViewport:
        frame = frame if frame is not None else self.presented
        if frame is None or not frame.valid:
            raise ValueError("selection requires a displayed transcript frame")
        # A modal may close before repaint: selection must still use the prefix
        # actually shown, not the newly restored live tail.
        viewport = TranscriptViewport(frame.pin.snapshot(), render=self.render, visible_count=lambda: frame.block_count)
        viewport.following = False
        viewport.anchor = frame.anchor
        viewport.width, viewport.height = frame.width, frame.height
        viewport._cache = frame.viewport._cache.copy()
        viewport._cached_rows = frame.viewport._cached_rows
        return viewport

    def scroll(self, delta: int) -> bool:
        self.cancel_reflow_anchor()
        count = self.block_count
        if not count:
            return False
        index, row = before = self._position()
        if self.following:
            self._seen_revision = self.store.content_revision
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
            while index < count - 1 and row >= len(self._rows(index)):
                row -= len(self._rows(index))
                index += 1
            row = min(row, len(self._rows(index)) - 1)
        bottom = self._bottom()
        position = min((index, row), bottom)
        self._remember(position)
        if delta > 0 and position == bottom:
            self.end()
        return position != before

    def home(self) -> None:
        self.cancel_reflow_anchor()
        if self.following:
            self._seen_revision = self.store.content_revision
        self.following = False
        self._remember((0, 0))

    def end(self) -> None:
        self.cancel_reflow_anchor()
        self.following = True
        self.anchor = None
        self._seen_revision = self.store.content_revision

    def reset(self) -> None:
        self.forget_frame()
        self._cache.clear()
        self._cached_rows = 0
        self.end()

    def forget_frame(self) -> None:
        if self.presented is not None and self.presented.pin is not None:
            self.presented.pin.release()
        self.presented = None


@dataclass
class TranscriptFrame:
    viewport: TranscriptViewport
    entries: list[tuple[tuple[int, int], Row]]
    width: int
    height: int
    anchor: tuple[int, int] | None
    revision: int
    unread: bool
    block_count: int
    pin: TranscriptRevision | None = None

    @property
    def valid(self) -> bool:
        return self.pin is not None and self.pin.valid

    @property
    def rows(self) -> list[Row]:
        return [row for _position, row in self.entries]

    def commit(self) -> bool:
        if self.viewport.store.revision != self.revision or self.viewport.block_count != self.block_count:
            return False
        self.pin = self.viewport.store.pin()
        self.viewport.presented = self
        # A measurement may precede the actual frame. Only presenting the new
        # detail layout consumes the saved reading position.
        if self.width == self.viewport.width and self.viewport._reflow_ready(self.width):
            self.viewport._reflow_anchor = None
        if self.viewport.on_present is not None:
            self.viewport.on_present(self)
        return True
