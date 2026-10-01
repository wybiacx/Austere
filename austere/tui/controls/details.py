"""On-demand execution details; blocking reads and indexing stay off the UI thread."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from threading import Event

from austere.app.output_details import ToolOutputPage, ToolOutputReference
from austere.tui import messages
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.console import OutputMargin
from austere.tui.tools import strip_exit_code
from austere.tui.transcript.copy_map import CopyCancelled, check_cancelled
from austere.tui.transcript.detail_layout import index_details
from austere.tui.transcript.model import TranscriptBlock, TranscriptStore

_DETAIL_CHARS = 8192
_DETAIL_CACHE_CHARS = 32 * 1024 * 1024
OutputReader = Callable[[ToolOutputReference, int], ToolOutputPage]


def _split_chunks(parts, cancel: Event) -> tuple[str, ...]:
    chunks = []
    pending = ""
    for part in parts:
        check_cancelled(cancel)
        pending += part
        while len(pending) >= _DETAIL_CHARS:
            boundary = pending.rfind("\n", 0, _DETAIL_CHARS)
            if boundary < 0:
                boundary = pending.find("\n", _DETAIL_CHARS)
            if boundary < 0:
                break
            chunks.append(pending[: boundary + 1])
            pending = pending[boundary + 1 :]
            check_cancelled(cancel)
    if pending:
        chunks.append(pending)
    return tuple(chunks)


def _prepare(source: ExecutionDetails, margin: OutputMargin, width: int, reader: OutputReader | None, cancel: Event):
    if source.ready:
        return source, index_details(source, margin, width, cancel)
    error = ""

    def parts():
        nonlocal error
        if source.reference is None:
            yield source.text
            return
        if reader is None:
            error = "unavailable"
            yield source.text
            return
        if source.reference_prefix:
            yield source.reference_prefix
        offset = 0
        while True:
            check_cancelled(cancel)
            page = reader(source.reference, offset)
            check_cancelled(cancel)
            if page.error:
                error = page.error
                yield source.text
                return
            yield page.text
            if page.next_offset is None:
                return
            if page.next_offset <= offset:
                error = "read_error"
                return
            offset = page.next_offset

    chunks = _split_chunks(parts(), cancel)
    if error:
        chunks = _split_chunks((source.text,), cancel)
    if chunks and source.reference is not None and reader is not None and not error and source.reference_exit_code:
        # Inline/fallback text is already a display body. Only a successfully
        # loaded foreground result still owns a framework exit-code trailer.
        _, last = strip_exit_code(chunks[-1])
        chunks = (*chunks[:-1], last) if last else chunks[:-1]
    ready = replace(
        source,
        chunks=chunks,
        ready=True,
        error=error or source.error,
        truncated=source.truncated and (source.reference is None or bool(error)),
    )
    layout = index_details(ready, margin, width, cancel)
    return ready, layout


class DetailController:
    def __init__(self, store: TranscriptStore, reader: OutputReader | None = None) -> None:
        self.store, self.reader = store, reader
        self.generation = store.destructive_revision
        self.jobs: dict[tuple[int, int, int], tuple[asyncio.Task, Event]] = {}
        self.loaded: OrderedDict[int, tuple[OutputMargin, int]] = OrderedDict()
        self.closed = False
        self.visible: set[int] = set()
        self.hint = ""
        self._hint_timer: asyncio.TimerHandle | None = None

    def flash_hint(self, invalidate: Callable[[], None]) -> None:
        if self._hint_timer is not None:
            self._hint_timer.cancel()
        key = "controls.input.details_expanded" if self.store.expanded else "controls.input.details_collapsed"
        self.hint = messages.hint(key)

        def clear():
            self.hint = ""
            self._hint_timer = None
            invalidate()

        self._hint_timer = asyncio.get_running_loop().call_later(1.5, clear)

    def synchronize(self) -> None:
        if self.generation != self.store.destructive_revision:
            self.hint = ""
            if self._hint_timer is not None:
                self._hint_timer.cancel()
                self._hint_timer = None
        if self.generation != self.store.destructive_revision or not self.store.expanded:
            self.generation = self.store.destructive_revision
            for _task, cancel in self.jobs.values():
                cancel.set()
            if self.store.expanded:
                self.loaded = OrderedDict(
                    (key, value) for key, value in self.loaded.items() if key in self.store.positions
                )
            else:
                loaded, self.loaded = self.loaded, OrderedDict()
                for block_id, (original, _size) in loaded.items():
                    if block_id in self.store.positions:
                        self.store.publish_details(block_id, (original,))

    def presented(self, frame) -> None:
        self.visible = {block_id for (block_id, _row), _fragments in frame.entries}
        if self.store.expanded:
            for block_id in self.visible:
                self.request(self.store.blocks[self.store.positions[block_id]], frame.width)
            self._prune()

    def _prune(self) -> None:
        while len(self.loaded) > 4 or sum(size for _, size in self.loaded.values()) > _DETAIL_CACHE_CHARS:
            old_id = next((block_id for block_id in self.loaded if block_id not in self.visible), None)
            if old_id is None:
                break
            old, _size = self.loaded.pop(old_id)
            if old_id in self.store.positions:
                self.store.publish_details(old_id, (old,))

    def request(self, block: TranscriptBlock, width: int) -> bool:
        if not block.details or len(block.details) != 1:
            return False
        margin = block.details[0]
        if not isinstance(margin, OutputMargin) or not isinstance(margin.renderable, ExecutionDetails):
            return False
        if self.closed:
            return True
        if block.id in self.loaded:
            self.loaded.move_to_end(block.id)
        for (block_id, requested_width, _generation), (_task, cancel) in self.jobs.items():
            if block_id == block.id and requested_width != width:
                cancel.set()
        if block.detail_layout is not None and block.detail_layout.width == width:
            return True
        key = (block.id, width, self.store.destructive_revision)
        if key not in self.jobs:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return True
            cancel = Event()
            self.jobs[key] = (loop.create_task(self._load(key, block, margin, cancel)), cancel)
        return True

    async def _load(self, key, block, margin, cancel):
        worker = asyncio.get_running_loop().run_in_executor(
            None, _prepare, margin.renderable, margin, key[1], self.reader, cancel
        )
        try:
            try:
                ready, layout = await asyncio.shield(worker)
            except asyncio.CancelledError:
                cancel.set()
                while not worker.done():
                    try:
                        await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                with suppress(Exception, asyncio.CancelledError):
                    worker.result()
                raise
            if cancel.is_set() or self.closed or not self.store.expanded or key[2] != self.store.destructive_revision:
                return
            current = self.store.positions.get(block.id)
            if current is None or self.store.blocks[current].version != block.version:
                return
            original = self.loaded.get(block.id, (margin, 0))[0]
            self.loaded[block.id] = (original, sum(map(len, ready.chunks)) + layout.prepared_chars)
            wrapper = OutputMargin(ready, margin.columns, marker=margin.marker, marker_style=margin.marker_style)
            self.store.publish_details(block.id, (wrapper,), layout)
            # Visible documents cannot be evicted just to meet the target: two
            # large neighbors would otherwise continuously evict and reload each other.
            self._prune()
        except CopyCancelled:
            pass
        finally:
            self.jobs.pop(key, None)
            # Resizing back may need the same key again once its canceled worker leaves.
            if cancel.is_set() and not self.closed and self.store.expanded and self.store.on_change is not None:
                self.store.on_change()

    async def close(self) -> None:
        self.closed = True
        if self._hint_timer is not None:
            self._hint_timer.cancel()
            self._hint_timer = None
        self.hint = ""
        for _task, cancel in self.jobs.values():
            cancel.set()
        if self.jobs:
            closing = asyncio.gather(*(task for task, _cancel in tuple(self.jobs.values())), return_exceptions=True)
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                while not closing.done():
                    try:
                        await asyncio.shield(closing)
                    except asyncio.CancelledError:
                        continue
                raise
        self.loaded.clear()
