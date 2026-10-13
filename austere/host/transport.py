"""stdio transport: newline-delimited JSON on a private copy of stdout.

The reader is a daemon thread doing raw ``os.read`` on fd 0 so that it works
on every platform and never holds a buffered-stdin lock at interpreter exit.
Writes happen off-loop; ``send`` never blocks, so the host keeps draining the
SDK turn stream however slowly the frontend reads.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
from collections import deque
from collections.abc import Callable
from typing import Any

from austere.host.protocol import MAX_MESSAGE_BYTES

logger = logging.getLogger(__name__)

HIGH_WATER_BYTES = 64 * 1024 * 1024
LOW_WATER_BYTES = 8 * 1024 * 1024
_READ_CHUNK = 64 * 1024


def isolate_stdout() -> int:
    """Reserve the real stdout for protocol data and point fd 1 at stderr.

    Stray ``print`` calls and child processes that inherit fd 1 then land in
    stderr instead of corrupting the protocol stream.
    """
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(protocol_fd, os.O_BINARY)
        msvcrt.setmode(0, os.O_BINARY)
    return protocol_fd


def encode(message: dict[str, Any]) -> bytes:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _delta_key(message: dict[str, Any]) -> tuple | None:
    """Identity under which adjacent queued deltas may merge without losing text."""
    method = message.get("method")
    params = message.get("params") or {}
    if method == "text.delta":
        fields = ("session_id", "turn_id", "message_id", "attempt")
    elif method == "tool.output":
        fields = ("session_id", "turn_id", "tool_call_id", "step_id", "stream")
    else:
        return None
    return (method, *(params[name] for name in fields))


def _text_bytes(text: str) -> int:
    """Encoded size of ``text`` inside a JSON string, quotes excluded.

    JSON escapes character by character, so the sizes of pieces add up to the
    size of their concatenation.
    """
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


class _Encoded:
    """A message encoded once, at enqueue."""

    __slots__ = ("data", "size")
    key = None

    def __init__(self, message: dict[str, Any]) -> None:
        self.data = encode(message)
        self.size = len(self.data)

    def render(self) -> bytes:
        return self.data


class _Delta:
    """A queued delta still open for merging: its envelope plus text pieces.

    The text is joined only when written, so merging is linear in the text it
    adds. ``size`` is exact: the envelope encoded with an empty text, plus the
    encoded size of every piece.
    """

    __slots__ = ("key", "envelope", "chunks", "text_bytes", "size")

    def __init__(self, message: dict[str, Any], key: tuple) -> None:
        params = message["params"]
        self.key = key
        self.envelope = {**message, "params": {**params, "text": ""}}
        self.chunks = [params["text"]]
        self.text_bytes = _text_bytes(params["text"])
        self._resize()

    def _resize(self) -> None:
        self.size = len(encode(self.envelope)) + self.text_bytes

    def merge(self, params: dict[str, Any]) -> int:
        """Append a following delta's text; returns the growth in bytes."""
        before = self.size
        self.chunks.append(params["text"])
        self.text_bytes += _text_bytes(params["text"])
        envelope = self.envelope["params"]
        envelope["sequence"], envelope["ts"] = params["sequence"], params["ts"]
        self._resize()
        return self.size - before

    def render(self) -> bytes:
        params = self.envelope["params"]
        return encode({**self.envelope, "params": {**params, "text": "".join(self.chunks)}})


class StdioTransport:
    """Outbound queue with delta coalescing and backlog watermarks, plus a line reader.

    Nothing is dropped. Above ``high_water`` pending bytes the owner is told
    (``on_backpressure``) so it can stop producing; ``on_drained`` fires once
    the backlog falls under ``low_water``.
    """

    def __init__(
        self,
        out_fd: int,
        in_fd: int = 0,
        *,
        high_water: int = HIGH_WATER_BYTES,
        low_water: int = LOW_WATER_BYTES,
        max_message_bytes: int = MAX_MESSAGE_BYTES,
    ) -> None:
        self._out_fd = out_fd
        self._in_fd = in_fd
        self._high_water = high_water
        self._low_water = low_water
        self._max_message_bytes = max_message_bytes
        self._queue: deque[_Encoded | _Delta] = deque()
        self._pending_bytes = 0
        self._pressured = False
        self._wakeup = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._lost = False
        self.on_backpressure: Callable[[], None] = lambda: None
        self.on_drained: Callable[[], None] = lambda: None
        self.on_lost: Callable[[], None] = lambda: None

    @property
    def lost(self) -> bool:
        return self._lost

    @property
    def pending_bytes(self) -> int:
        return self._pending_bytes

    def send(self, message: dict[str, Any]) -> None:
        if self._lost:
            return
        key = _delta_key(message)
        last = self._queue[-1] if self._queue else None
        params = message.get("params") or {}
        # A delta with an earlier gap starts its own entry: merged, the gap
        # would sit in the middle of the text, where omitted_chars cannot say.
        if key is not None and isinstance(last, _Delta) and last.key == key and not params.get("omitted_chars"):
            self._pending_bytes += last.merge(params)
        else:
            entry = _Delta(message, key) if key is not None else _Encoded(message)
            self._queue.append(entry)
            self._pending_bytes += entry.size
        self._idle.clear()
        self._wakeup.set()
        if not self._pressured and self._pending_bytes > self._high_water:
            self._pressured = True
            self.on_backpressure()

    async def run_writer(self) -> None:
        while not self._lost:
            if not self._queue:
                self._idle.set()
                self._wakeup.clear()
                await self._wakeup.wait()
                continue
            batch: list[_Encoded | _Delta] = []
            while self._queue:
                batch.append(self._queue.popleft())
            data = b"".join(entry.render() for entry in batch)
            try:
                await asyncio.to_thread(self._write_all, data)
            except OSError as exc:
                logger.warning("protocol output closed: %s", exc)
                self._lost = True
                self._queue.clear()
                self._idle.set()
                self.on_lost()
                return
            self._pending_bytes -= sum(entry.size for entry in batch)
            if self._pressured and self._pending_bytes < self._low_water:
                self._pressured = False
                self.on_drained()

    def _write_all(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            written = os.write(self._out_fd, view)
            view = view[written:]

    async def flush(self) -> None:
        """Wait until everything queued so far is written (or output is lost)."""
        if not self._lost:
            await self._idle.wait()

    def start_reader(
        self,
        on_line: Callable[[bytes], None],
        on_too_large: Callable[[], None],
        on_eof: Callable[[], None],
    ) -> None:
        loop = asyncio.get_running_loop()

        def post(callback: Callable[..., None], *args: Any) -> bool:
            try:
                loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:
                return False
            return True

        def read_loop() -> None:
            buffer = bytearray()
            discarding = False
            while True:
                try:
                    chunk = os.read(self._in_fd, _READ_CHUNK)
                except OSError as exc:
                    logger.warning("protocol input failed: %s", exc)
                    chunk = b""
                if not chunk:
                    if buffer.strip() and not discarding and not post(on_line, bytes(buffer)):
                        return
                    post(on_eof)
                    return
                buffer.extend(chunk)
                while True:
                    newline = buffer.find(b"\n")
                    if newline < 0:
                        if len(buffer) > self._max_message_bytes:
                            buffer.clear()
                            if not discarding:
                                discarding = True
                                if not post(on_too_large):
                                    return
                        break
                    line = bytes(buffer[:newline])
                    del buffer[: newline + 1]
                    if discarding:
                        discarding = False
                        continue
                    if len(line) > self._max_message_bytes:
                        if not post(on_too_large):
                            return
                    elif line.strip() and not post(on_line, line):
                        return

        threading.Thread(target=read_loop, name="austere-host-stdin", daemon=True).start()
