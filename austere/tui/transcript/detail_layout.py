"""Segmented detail layout: index off-thread, materialize only visible page rows."""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from threading import Event

from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.console import OutputMargin
from austere.tui.transcript.copy_map import check_cancelled
from austere.tui.transcript.model import TranscriptBlock
from austere.tui.transcript.render import Row, render_block


@dataclass(frozen=True)
class DetailLayout:
    width: int
    pages: tuple[TranscriptBlock, ...]
    ends: tuple[int, ...]

    def rows(self) -> DetailRows:
        return DetailRows(self)

    def selected_pages(self, start: int, end: int | None):
        first = bisect_right(self.ends, start)
        last = len(self.pages) - 1 if end is None else bisect_right(self.ends, end)
        for index in range(first, min(last + 1, len(self.pages))):
            yield self.pages[index], self.ends[index - 1] if index else 0


class DetailRows(Sequence):
    def __init__(self, layout: DetailLayout) -> None:
        self.layout = layout
        self.cache: OrderedDict[int, list[Row]] = OrderedDict()

    def __len__(self) -> int:
        return self.layout.ends[-1] if self.layout.ends else 0

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self[index] for index in range(*key.indices(len(self)))]
        index = key if key >= 0 else len(self) + key
        if not 0 <= index < len(self):
            raise IndexError(index)
        page = bisect_right(self.layout.ends, index)
        rows = self.cache.get(page)
        if rows is None:
            rows = render_block(self.layout.pages[page], self.layout.width) or [[]]
            self.cache[page] = rows
            while len(self.cache) > 8:
                self.cache.popitem(last=False)
        self.cache.move_to_end(page)
        return rows[index - (self.layout.ends[page - 1] if page else 0)]


def index_details(source: ExecutionDetails, margin: OutputMargin, width: int, cancel: Event) -> DetailLayout:
    pages, ends = [], []
    count = 0
    for index, part in enumerate(source.parts()):
        check_cancelled(cancel)
        wrapped = OutputMargin(
            part, margin.columns, marker=margin.marker if index == 0 else None, marker_style=margin.marker_style
        )
        page = TranscriptBlock(index, 0, (wrapped,), {})
        count += len(render_block(page, width)) or 1
        pages.append(page)
        ends.append(count)
    check_cancelled(cancel)
    return DetailLayout(width, tuple(pages), tuple(ends))
