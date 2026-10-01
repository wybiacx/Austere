"""Session-local selection over pinned block versions, independent of input focus."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from threading import Event

from prompt_toolkit.utils import get_cwidth

from austere.tui.layout.copying import text_clusters
from austere.tui.transcript.copy_map import CopyBuffer, check_cancelled, render_copy_layout
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import Row
from austere.tui.transcript.viewport import TranscriptFrame, TranscriptViewport


@dataclass(frozen=True)
class Position:
    block_id: int
    row: int
    column: int

    def key(self, store: TranscriptStore) -> tuple[int, int, int]:
        return store.positions[self.block_id], self.row, self.column


@dataclass(frozen=True)
class SelectedRange:
    store: TranscriptStore
    width: int
    start: Position
    end: Position

    async def text(self) -> str:
        cancel = Event()
        # The executor gets only pinned presentation data, not the caller's
        # contextvars (which may contain the live prompt_toolkit application).
        job = asyncio.get_running_loop().run_in_executor(None, self._text, cancel)
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            cancel.set()
            # Repeated stop requests must not orphan the physical worker.
            while not job.done():
                try:
                    await asyncio.shield(job)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            with suppress(Exception, asyncio.CancelledError):
                job.result()
            raise

    def _text(self, cancel: Event) -> str:
        result = CopyBuffer()
        first, last = self.store.positions[self.start.block_id], self.store.positions[self.end.block_id]
        for index in range(first, last + 1):
            check_cancelled(cancel)
            block = self.store.blocks[index]
            start = self.start.row if index == first else 0
            end = self.end.row if index == last else None
            expanded = block.shows_details(self.width, self.store.expanded)
            if expanded and block.detail_layout is not None:
                parts = block.detail_layout.selected_pages(start, end)
            else:
                parts = ((block.for_display(expanded), 0),)
            page_sources = {}
            for part, base in parts:
                check_cancelled(cancel)
                layout = render_copy_layout(part, self.width, cancel=cancel, page_sources=page_sources)
                stop = len(layout.rows) - 1 if end is None else min(end - base, len(layout.rows) - 1)
                for row in range(max(0, start - base), stop + 1):
                    if row % 256 == 0:
                        check_cancelled(cancel)
                    left = self.start.column if index == first and base + row == self.start.row else 0
                    right = self.end.column if index == last and base + row == self.end.row else None
                    result.append(layout.slice(row, left, right))
        check_cancelled(cancel)
        return result.text


class TranscriptSelection:
    def __init__(self, viewport: TranscriptViewport, x: int, y: int, frame: TranscriptFrame | None = None) -> None:
        self.frame = frame if frame is not None else viewport.presented
        self.viewport = viewport.snapshot(self.frame)
        self.original = viewport
        self.was_following = viewport.following
        self.unread = self.frame.unread
        self.start = self.hit(x, y)
        self.end = self.start
        self.moved = False

    @property
    def valid(self) -> bool:
        return self.original.store.destructive_revision == self.viewport.store.destructive_revision

    def hit(self, x: int, y: int, frame: TranscriptFrame | None = None) -> Position:
        entries = (frame if frame is not None else self.frame).entries
        if not entries:
            raise ValueError("cannot select an empty transcript")
        (block_id, row), fragments = entries[max(0, min(y, len(entries) - 1))]
        plain = "".join(text for _style, text in fragments)
        return Position(block_id, row, column_at_cell(plain, x))

    def move(self, x: int, y: int) -> None:
        self.end = self.hit(x, y)
        self.moved = self.moved or self.start != self.end

    def bounds(self, end: Position | None = None) -> tuple[Position, Position]:
        return tuple(sorted((self.start, end or self.end), key=lambda position: position.key(self.viewport.store)))

    def selected_range(self) -> SelectedRange | None:
        if not self.valid or not self.moved or self.start == self.end:
            return None
        start, end = self.bounds()
        return SelectedRange(self.viewport.store, self.viewport.width, start, end)

    def restore(self) -> None:
        if self.valid and self.moved:
            self.original.cancel_reflow_anchor()
            self.original.anchor = self.frame.anchor
            self.original.following = False

    def present(self, frame: TranscriptFrame, end: Position | None = None) -> None:
        self.frame = frame
        if end is not None:
            self.end = end
            self.moved = self.moved or self.start != self.end

    def rows(
        self, width: int, height: int, *, frame: TranscriptFrame | None = None, end: Position | None = None
    ) -> list[Row]:
        frame = frame if frame is not None else self.viewport.layout(width, height)
        start, end = self.bounds(end)
        low, high = start.key(self.viewport.store), end.key(self.viewport.store)
        result: list[Row] = []
        for (block_id, row), fragments in frame.entries:
            index = self.viewport.store.positions[block_id]
            column = 0
            highlighted: Row = []
            for style, text in fragments:
                for char in text:
                    chosen = low <= (index, row, column) < high
                    highlighted.append((style + " class:chat.selection" if chosen else style, char))
                    column += 1
            result.append(highlighted)
        return result


def column_at_cell(text: str, cell: int) -> int:
    """Snap a terminal-cell boundary to an entire visible character cluster."""
    used = 0
    for start, end, cluster in text_clusters(text):
        width = sum(get_cwidth(char) for char in cluster)
        if cell < used + width:
            return end if cell - used >= width / 2 else start
        used += width
    return len(text)
