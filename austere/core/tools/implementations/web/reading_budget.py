"""Cancellable CPU work and plain-text estimates for isolated web reading."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import TypeVar

from austere.core.prompts.web_reader import WEB_READER_PROMPT

_T = TypeVar("_T")
# Long unbroken strings can make BPE encoding disproportionately expensive.
# Bound each native call so cancellation also stops abandoned worker work soon.
ENCODING_CHUNK_CHARS = 4096


class ReadingBudget:
    def __init__(self, deadline: float):
        self.deadline = deadline
        self._stopped = threading.Event()
        self._encoder = None

    def check(self) -> None:
        if self._stopped.is_set() or time.monotonic() >= self.deadline:
            raise TimeoutError

    def stop(self) -> None:
        self._stopped.set()

    async def run(self, function: Callable[..., _T], *args) -> _T:
        self.check()

        def work() -> _T:
            self.check()
            result = function(*args)
            self.check()
            return result

        result = await asyncio.to_thread(work)
        self.check()
        return result

    async def count(self, text: str) -> int:
        return await self.run(self.count_text, text)

    def count_text(self, text: str) -> int:
        """Worker-only estimate; independent of main-history calibration.

        Bound encoding work, treating literal special-token spellings as normal
        source text. Chunk boundaries make this a local estimate, with the
        reader's existing context headroom covering tokenizer differences.
        """
        self.check()
        if self._encoder is None:
            import tiktoken

            self._encoder = tiktoken.get_encoding("cl100k_base")
        total = 0
        for value in (WEB_READER_PROMPT, text):
            for offset in range(0, len(value), ENCODING_CHUNK_CHARS):
                self.check()
                total += len(self._encoder.encode_ordinary(value[offset : offset + ENCODING_CHUNK_CHARS]))
                self.check()
        return total
