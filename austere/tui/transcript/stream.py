"""Stable Markdown blocks and one replaceable, not-yet-stable tail."""

from __future__ import annotations

from rich.console import Group
from rich.text import Text

from austere.tui.console import OUTPUT_MARGIN_COLUMNS, OutputMargin
from austere.tui.markdown import CompactMarkdown, split_markdown_blocks
from austere.tui.theme import GLYPHS
from austere.tui.transcript.model import TranscriptStore


class MarkdownTranscriptStream:
    def __init__(self, store: TranscriptStore, *, gap_before: bool) -> None:
        self.store = store
        self.gap_before = gap_before
        self.ids: set[int] = set()
        self.tail_id: int | None = None
        self.tail_source = ""
        self.stable_count = 0

    def publish(self, chunks: list[str], tail: str) -> bool:
        revision = self.store.revision
        for chunk in chunks:
            for block in split_markdown_blocks(chunk):
                if block.strip():
                    self._tail(block)
                    self.stable_count += 1
                    self.tail_id = None
                    self.tail_source = ""
        if tail.strip():
            self._tail(tail)
        elif self.tail_id is not None:
            self.store.remove({self.tail_id})
            self.ids.discard(self.tail_id)
            self.tail_id = None
            self.tail_source = ""
        return revision != self.store.revision

    def _tail(self, source: str) -> None:
        if source == self.tail_source and self.tail_id is not None:
            return
        first = self.stable_count == 0
        body = OutputMargin(
            CompactMarkdown(source),
            OUTPUT_MARGIN_COLUMNS,
            marker=GLYPHS["response_prefix"] if first else None,
            marker_style="muted",
        )
        renderable = Group(Text(""), body) if self.gap_before or not first else body
        if self.tail_id is None:
            self.tail_id = self.store.append((renderable,), {})
            self.ids.add(self.tail_id)
        else:
            self.store.update(self.tail_id, (renderable,), {})
        self.tail_source = source

    def discard(self) -> None:
        self.store.remove(self.ids)
        self.ids.clear()
        self.tail_id = None
