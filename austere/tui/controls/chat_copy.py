"""Ordered clipboard writes with a lifetime bounded by the owning terminal."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from typing import Literal

from austere.tui import messages
from austere.tui.clipboard import write_clipboard
from austere.tui.osc52 import Osc52Error, build_sequence, is_ssh_session, resolve_route
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.selection import SelectedRange

RemoteCopyResult = Literal["sent", "remote_unavailable", "cancelled"]


class ChatCopy:
    def __init__(
        self,
        store: TranscriptStore,
        notify: Callable[[str, bool], None],
        invalidate: Callable[[], None],
        *,
        send_remote: Callable[[str], RemoteCopyResult] | None = None,
    ):
        self.store = store
        self.notify = notify
        self.invalidate = invalidate
        self.send_remote = send_remote
        self.hint = ""
        self._pending: deque[SelectedRange] = deque()
        self._worker: asyncio.Task | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._closed = False
        self._writing = False

    def open(self) -> None:
        self._closed = False

    def reset(self) -> None:
        """Drop feedback and queued selections after replacing the transcript."""
        self._pending.clear()
        self._clear_hint()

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
                remote = is_ssh_session()
                try:
                    text = await selected.text()
                    if self._closed or selected.store.destructive_revision != self.store.destructive_revision:
                        continue
                    if not text:
                        continue
                    if remote:
                        sequence = build_sequence(text, resolve_route())
                        result = self.send_remote(sequence) if self.send_remote else "remote_unavailable"
                    else:
                        self._writing = True
                        try:
                            result = await asyncio.to_thread(write_clipboard, text)
                        finally:
                            self._writing = False
                except Osc52Error as exc:
                    result = exc.reason
                except Exception:
                    result = "remote_failed" if remote else "unavailable"
                if (
                    self._closed
                    or result == "cancelled"
                    or selected.store.destructive_revision != self.store.destructive_revision
                ):
                    continue
                if result in ("ok", "sent"):
                    key = "controls.input.copy_sent" if result == "sent" else "controls.input.copy_done"
                    self.hint = messages.text(key)
                    if self._timer is not None:
                        self._timer.cancel()
                    self._timer = asyncio.get_running_loop().call_later(1.5, self._clear_hint)
                    self.invalidate()
                else:
                    key = {
                        "remote": "controls.input.copy_remote",
                        "remote_unavailable": "controls.input.copy_remote",
                        "remote_failed": "controls.input.copy_remote_failed",
                        "disabled": "controls.input.copy_disabled",
                        "configuration": "controls.input.copy_configuration",
                        "too_large": "controls.input.copy_too_large",
                    }.get(result, "controls.input.copy_failed")
                    self._clear_hint()
                    self.notify(messages.text(key), True)
        finally:
            self._worker = None

    def _clear_hint(self) -> None:
        self.hint = ""
        if self._timer is not None:
            self._timer.cancel()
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
