"""Small terminal activity cursor for long-running agent work."""

import asyncio
import inspect
import sys
from collections.abc import Callable
from typing import Any


class ActivityCursor:
    """Render a transient animated glyph at the current terminal cursor."""

    def __init__(
        self,
        *,
        stream=None,
        enabled: bool | None = None,
        interval: float = 0.12,
        frames: tuple[str, ...] = ("-", "\\", "|", "/"),
        frame_style: str = "\033[96;49m",
        reset_style: str = "\033[0m",
    ):
        self.stream = stream or sys.stdout
        self.enabled = self.stream.isatty() if enabled is None else enabled
        self.interval = interval
        self.frames = frames
        self.frame_style = frame_style
        self.reset_style = reset_style
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._paused = False
        self._visible = False
        self._cursor_hidden = False
        self._frame_index = 0

    async def __aenter__(self):
        self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.stop()

    def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._hide_terminal_cursor()
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is None:
            self.clear()
            return
        self._stop.set()
        await self._task
        self._task = None
        self.clear()
        self._show_terminal_cursor()

    def pause(self) -> None:
        self._paused = True
        self.clear()
        self._show_terminal_cursor()

    def resume(self) -> None:
        if self.enabled and self._task is not None:
            self._hide_terminal_cursor()
        self._paused = False

    def clear(self) -> None:
        if not self.enabled or not self._visible:
            return
        self.stream.write(" \b")
        self.stream.flush()
        self._visible = False

    def _hide_terminal_cursor(self) -> None:
        if not self.enabled or self._cursor_hidden:
            return
        self.stream.write("\033[?25l")
        self.stream.flush()
        self._cursor_hidden = True

    def _show_terminal_cursor(self) -> None:
        if not self.enabled or not self._cursor_hidden:
            return
        self.stream.write("\033[?25h")
        self.stream.flush()
        self._cursor_hidden = False

    def wrap_event(self, callback: Callable[[str, str, str], None]):
        def _wrapped(phase: str, event_type: str, detail: str) -> None:
            self.pause()
            try:
                callback(phase, event_type, detail)
            finally:
                self.resume()

        return _wrapped

    def wrap_event_v2(self, callback: Callable[[Any], None]):
        def _wrapped(event: Any) -> None:
            self.pause()
            try:
                callback(event)
            finally:
                self.resume()

        return _wrapped

    def wrap_async_callback(self, callback: Callable[..., Any]):
        async def _wrapped(*args, **kwargs):
            self.pause()
            try:
                result = callback(*args, **kwargs)
                if inspect.isawaitable(result):
                    return await result
                return result
            finally:
                self.resume()

        return _wrapped

    async def _run(self) -> None:
        while not self._stop.is_set():
            if not self._paused:
                self._render_frame()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except TimeoutError:
                pass
        self.clear()

    def _render_frame(self) -> None:
        if not self.enabled or not self.frames:
            return
        frame = self.frames[self._frame_index % len(self.frames)]
        self._frame_index += 1
        self.stream.write(self.frame_style)
        self.stream.write(frame)
        self.stream.write(self.reset_style)
        self.stream.write("\b")
        self.stream.flush()
        self._visible = True
