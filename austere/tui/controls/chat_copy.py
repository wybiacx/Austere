"""Ordered clipboard writes with a lifetime bounded by the owning terminal."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress

from austere.tui import messages
from austere.tui.clipboard import write_clipboard
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.selection import SelectedRange


class ChatCopy:
    def __init__(self, store: TranscriptStore, notify: Callable[[str, bool], None], invalidate: Callable[[], None]):
        self.store = store
        self.notify = notify
        self.invalidate = invalidate
        self.hint = ""
        self._pending: deque[SelectedRange] = deque()
        self._worker: asyncio.Task | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._closed = False
        self._writing = False

    def open(self) -> None:
        self._closed = False

    def submit(self, selected: SelectedRange) -> None:
        if self._closed:
            return
        self._pending.append(selected)
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        try:
            while self._pending and not self._closed:
                selected = self._pending.popleft()
                if selected.store.destructive_revision != self.store.destructive_revision:
                    continue
                try:
                    text = await selected.text()
                    if self._closed or selected.store.destructive_revision != self.store.destructive_revision:
                        continue
                    if not text:
                        continue
                    self._writing = True
                    try:
                        result = await asyncio.to_thread(write_clipboard, text)
                    finally:
                        self._writing = False
                except Exception:
                    result = "unavailable"
                if self._closed:
                    continue
                if result == "ok":
                    self.hint = messages.text("controls.input.copy_done")
                    if self._timer is not None:
                        self._timer.cancel()
                    self._timer = asyncio.get_running_loop().call_later(1.5, self._clear_hint)
                    self.invalidate()
                else:
                    key = "controls.input.copy_remote" if result == "remote" else "controls.input.copy_failed"
                    self.notify(messages.text(key), True)
        finally:
            self._worker = None

    def _clear_hint(self) -> None:
        self.hint = ""
        self._timer = None
        self.invalidate()

    async def close(self) -> None:
        self._closed = True
        self._pending.clear()
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.hint = ""
        # Cancelling to_thread cannot stop the underlying write. Wait for the
        # bounded subprocess instead, so no stale clipboard mutation outlives us.
        worker = self._worker
        if worker is not None:
            if not self._writing:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
                if self._worker is worker:
                    self._worker = None
            else:
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    await asyncio.shield(worker)
                    raise
