"""stdio transport: newline-delimited JSON on a private copy of stdout.

The reader is a daemon thread doing raw ``os.read`` on fd 0 so that it works
on every platform and never holds a buffered-stdin lock at interpreter exit.
Writes happen off-loop; ``send`` never blocks, so the host keeps draining the
SDK turn stream however slowly the frontend reads. A growing backlog degrades
live progress instead (see ``StdioTransport``); the agent is never held back.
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

from austere.host.protocol import MAX_MESSAGE_BYTES, OutputMode

logger = logging.getLogger(__name__)

SOFT_LIMIT_BYTES = 16 * 1024 * 1024
HARD_LIMIT_BYTES = 64 * 1024 * 1024
TAIL_BYTES = 64 * 1024
_READ_CHUNK = 64 * 1024
# One write takes about this much off the queue, so the rest stays trimmable.
_BATCH_BYTES = 1024 * 1024

# Live progress a frontend can rebuild from a snapshot; dropped in resync mode.
PROGRESS_EVENTS = frozenset(
    {
        "text.delta",
        "text.reset",
        "message.completed",
        "tool.started",
        "tool.output",
        "tool.completed",
        "task.started",
        "task.finished",
        "steer.delivered",
        "turn.retrying",
    }
)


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


def _fitting_suffix(text: str, limit: int) -> int:
    """How many trailing characters of ``text`` fit in ``limit`` encoded bytes.

    A character costs one to six bytes (UTF-8, JSON escapes), so the count is
    searched for rather than derived from the byte excess.
    """
    low, high = 0, min(len(text), limit)
    while low < high:
        middle = (low + high + 1) // 2
        if _text_bytes(text[len(text) - middle :]) <= limit:
            low = middle
        else:
            high = middle - 1
    return low


def _tail(text: str, limit: int) -> str:
    """The end of ``text`` within ``limit`` encoded bytes, from a line start when one exists."""
    start = len(text) - _fitting_suffix(text, limit)
    kept = text[start:]
    newline = kept.find("\n")
    if start > 0 and text[start - 1] != "\n" and 0 <= newline < len(kept) - 1:
        kept = kept[newline + 1 :]
    return kept


class _Encoded:
    """A message encoded once, at enqueue."""

    __slots__ = ("method", "turn_id", "data", "size")
    key = None

    def __init__(self, message: dict[str, Any]) -> None:
        self.method = message.get("method")
        self.turn_id = (message.get("params") or {}).get("turn_id")
        self.data = encode(message)
        self.size = len(self.data)

    def render(self) -> bytes:
        return self.data


class _Delta:
    """A queued delta still open for merging: its envelope plus text pieces.

    The text is joined only when written or trimmed, so merging is linear in
    the text it adds. ``size`` is exact: the envelope encoded with an empty
    text, plus the encoded size of every piece.
    """

    __slots__ = ("method", "turn_id", "key", "envelope", "chunks", "chars", "text_bytes", "size")

    def __init__(self, message: dict[str, Any], key: tuple) -> None:
        params = message["params"]
        self.method = message["method"]
        self.turn_id = params.get("turn_id")
        self.key = key
        self.envelope = {**message, "params": {**params, "text": ""}}
        self._reset(params["text"])

    def _reset(self, text: str) -> None:
        self.chunks = [text]
        self.chars = len(text)
        self.text_bytes = _text_bytes(text)
        self._resize()

    def _resize(self) -> None:
        self.size = len(encode(self.envelope)) + self.text_bytes

    def _follow(self, params: dict[str, Any]) -> None:
        envelope = self.envelope["params"]
        envelope["sequence"], envelope["ts"] = params["sequence"], params["ts"]

    def merge(self, params: dict[str, Any]) -> int:
        """Append a following delta's text; returns the growth in bytes."""
        before = self.size
        self.chunks.append(params["text"])
        self.chars += len(params["text"])
        self.text_bytes += _text_bytes(params["text"])
        self._follow(params)
        self._resize()
        return self.size - before

    def restart(self, params: dict[str, Any]) -> int:
        """Replace the text with a following delta that reports its own gap.

        The queued text becomes part of that gap, which then precedes
        everything kept, as ``omitted_chars`` requires.
        """
        before = self.size
        envelope = self.envelope["params"]
        envelope["omitted_chars"] = envelope.get("omitted_chars", 0) + self.chars + params.get("omitted_chars", 0)
        self._follow(params)
        self._reset(params["text"])
        return self.size - before

    def trim(self, limit: int) -> int:
        """Keep the last ``limit`` bytes of text; returns the change in bytes."""
        if self.text_bytes <= limit:
            return 0
        before = self.size
        text = "".join(self.chunks)
        kept = _tail(text, limit)
        envelope = self.envelope["params"]
        envelope["omitted_chars"] = envelope.get("omitted_chars", 0) + len(text) - len(kept)
        self._reset(kept)
        return self.size - before

    def render(self) -> bytes:
        params = self.envelope["params"]
        return encode({**self.envelope, "params": {**params, "text": "".join(self.chunks)}})


class StdioTransport:
    """Outbound queue that degrades live progress under backlog, plus a line reader.

    Pending bytes (queued plus being written) pick the mode:

    - ``normal``: nothing is lost; adjacent deltas of one stream merge.
    - ``trimming`` (above ``soft_limit``): every queued delta keeps only the
      tail of its text, reported through ``omitted_chars``.
    - ``resync`` (above ``hard_limit``): progress events are dropped, queued
      and new alike; control events and responses still go out.

    Both end once the backlog falls under half the soft limit; leaving resync
    first reports what was dropped (``on_resync_required``).
    """

    def __init__(
        self,
        out_fd: int,
        in_fd: int = 0,
        *,
        soft_limit: int = SOFT_LIMIT_BYTES,
        hard_limit: int = HARD_LIMIT_BYTES,
        tail_bytes: int = TAIL_BYTES,
        max_message_bytes: int = MAX_MESSAGE_BYTES,
    ) -> None:
        if not 0 < tail_bytes < soft_limit < hard_limit:
            raise ValueError("output limits must satisfy 0 < tail < soft limit < hard limit")
        self._out_fd = out_fd
        self._in_fd = in_fd
        self._soft_limit = soft_limit
        self._hard_limit = hard_limit
        self._tail_bytes = tail_bytes
        self._max_message_bytes = max_message_bytes
        self._queue: deque[_Encoded | _Delta] = deque()
        self._pending_bytes = 0
        self._mode: OutputMode = "normal"
        self._peak_bytes = 0
        self._dropped_events = 0
        self._dropped_bytes = 0
        self._dropped_turns: list[str] = []
        self._wakeup = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._lost = False
        self.on_resync_required: Callable[[dict[str, Any]], None] = lambda stats: None
        self.on_lost: Callable[[], None] = lambda: None

    @property
    def lost(self) -> bool:
        return self._lost

    @property
    def pending_bytes(self) -> int:
        return self._pending_bytes

    @property
    def mode(self) -> OutputMode:
        return self._mode

    def send(self, message: dict[str, Any]) -> None:
        if self._lost:
            return
        method = message.get("method")
        params = message.get("params") or {}
        if self._mode == "resync" and method in PROGRESS_EVENTS:
            self._drop(params.get("turn_id"), len(encode(message)))
            return
        key = _delta_key(message)
        last = self._queue[-1] if self._queue else None
        entry: _Encoded | _Delta | None = None
        if key is not None and isinstance(last, _Delta) and last.key == key:
            if not params.get("omitted_chars"):
                self._pending_bytes += last.merge(params)
                entry = last
            elif self._mode == "trimming":
                self._pending_bytes += last.restart(params)
                entry = last
            # Otherwise a delta with its own gap starts a new entry: merged
            # losslessly, the gap would sit mid-text, where omitted_chars
            # cannot place it.
        if entry is None:
            entry = _Delta(message, key) if key is not None else _Encoded(message)
            self._queue.append(entry)
            self._pending_bytes += entry.size
        if self._mode == "trimming" and isinstance(entry, _Delta) and entry.text_bytes > 2 * self._tail_bytes:
            # Trimming only past twice the tail keeps repeated merges linear.
            self._pending_bytes += entry.trim(self._tail_bytes)
        self._idle.clear()
        self._wakeup.set()
        self._escalate()

    def _escalate(self) -> None:
        self._peak_bytes = max(self._peak_bytes, self._pending_bytes)
        if self._mode == "normal" and self._pending_bytes > self._soft_limit:
            self._mode = "trimming"
            before = self._pending_bytes
            for entry in self._queue:
                if isinstance(entry, _Delta):
                    self._pending_bytes += entry.trim(self._tail_bytes)
            logger.warning(
                "protocol output backlog of %d bytes passed the soft limit; trimming live output to %d bytes",
                before,
                self._pending_bytes,
            )
        if self._mode != "resync" and self._pending_bytes > self._hard_limit:
            self._mode = "resync"
            before = self._pending_bytes
            kept: deque[_Encoded | _Delta] = deque()
            for entry in self._queue:
                if entry.method in PROGRESS_EVENTS:
                    self._pending_bytes -= entry.size
                    self._drop(entry.turn_id, entry.size)
                else:
                    kept.append(entry)
            self._queue = kept
            logger.warning(
                "protocol output backlog of %d bytes passed the hard limit; dropping live progress until it drains "
                "(dropped %d queued events, %d bytes)",
                before,
                self._dropped_events,
                self._dropped_bytes,
            )

    def _drop(self, turn_id: str | None, size: int) -> None:
        self._dropped_events += 1
        self._dropped_bytes += size
        if turn_id and turn_id not in self._dropped_turns:
            self._dropped_turns.append(turn_id)

    def _relieve(self) -> None:
        if self._mode == "normal" or self._pending_bytes >= self._soft_limit // 2:
            return
        previous, self._mode = self._mode, "normal"
        stats = {
            "dropped_events": self._dropped_events,
            "dropped_bytes": self._dropped_bytes,
            "turn_ids": self._dropped_turns,
        }
        logger.info(
            "protocol output backlog drained (%s -> normal); peak %d bytes, dropped %d events, %d bytes",
            previous,
            self._peak_bytes,
            self._dropped_events,
            self._dropped_bytes,
        )
        self._peak_bytes = 0
        self._dropped_events = self._dropped_bytes = 0
        self._dropped_turns = []
        if previous == "resync":
            self.on_resync_required(stats)

    async def run_writer(self) -> None:
        while not self._lost:
            if not self._queue:
                self._relieve()
                if self._queue:
                    continue
                self._idle.set()
                self._wakeup.clear()
                await self._wakeup.wait()
                continue
            batch: list[_Encoded | _Delta] = []
            batch_bytes = 0
            while self._queue and (not batch or batch_bytes < _BATCH_BYTES):
                entry = self._queue.popleft()
                batch.append(entry)
                batch_bytes += entry.size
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
            self._pending_bytes -= batch_bytes
            self._relieve()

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
