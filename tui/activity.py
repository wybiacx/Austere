"""Small terminal activity cursor for long-running agent work."""

import asyncio
import inspect
import sys
from collections.abc import Callable
from typing import Any

from wcwidth import wcswidth


_THINKING_STYLES = (
    "\033[38;5;81m",
    "\033[38;5;111m",
    "\033[38;5;141m",
    "\033[38;5;177m",
)


class ActivityCursor:
    """Render a transient animated glyph at the current terminal cursor."""

    def __init__(
        self,
        *,
        stream=None,
        enabled: bool | None = None,
        interval: float = 0.22,
        frames: tuple[str, ...] = ("-", "\\", "|", "/"),
        frame_style: str = "\033[96;49m",
        reset_style: str = "\033[0m",
    ):
        self.stream = stream or sys.stdout
        self.enabled = self.stream.isatty() if enabled is None else enabled
        self.interval = interval
        self.default_frames = frames
        self.default_frame_styles = (frame_style,)
        self.frames = frames
        self.frame_styles = self.default_frame_styles
        self.reset_style = reset_style
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._paused = False
        self._visible = False
        self._visible_width = 0
        self._persistent = False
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

    def set_thinking(self) -> None:
        self.set_status(frames=("Thinking",), frame_styles=_THINKING_STYLES, persistent=True)

    def reset_status(self) -> None:
        self.set_status(frames=self.default_frames, frame_styles=self.default_frame_styles)

    def set_status(
        self,
        *,
        frames: tuple[str, ...],
        frame_styles: tuple[str, ...],
        persistent: bool = False,
    ) -> None:
        if self.frames == frames and self.frame_styles == frame_styles and self._persistent == persistent:
            return
        self.clear()
        self.frames = frames
        self.frame_styles = frame_styles
        self._persistent = persistent
        self._frame_index = 0

    def clear(self) -> None:
        if not self.enabled or not self._visible:
            return
        width = max(1, self._visible_width)
        if self._persistent:
            self.stream.write("\b" * width)
        self.stream.write(" " * width)
        self.stream.write("\b" * width)
        self.stream.flush()
        self._visible = False
        self._visible_width = 0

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
            if event_type == "ReasoningDelta":
                self.set_thinking()
                callback(phase, event_type, detail)
                return
            self.reset_status()
            self.pause()
            try:
                callback(phase, event_type, detail)
            finally:
                self.resume()

        return _wrapped

    def wrap_event_v2(self, callback: Callable[[Any], None]):
        def _wrapped(event: Any) -> None:
            kind = getattr(event, "kind", None)
            kind_value = getattr(kind, "value", kind)
            if kind_value == "thinking_delta":
                self.set_thinking()
                callback(event)
                return
            self.reset_status()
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
        style = self.frame_styles[self._frame_index % len(self.frame_styles)]
        self._frame_index += 1
        if self._visible and self._persistent:
            self.stream.write("\b" * max(1, self._visible_width))
        self.stream.write(style)
        self.stream.write(frame)
        self.stream.write(self.reset_style)
        width = _display_width(frame)
        if not self._persistent:
            self.stream.write("\b" * width)
        self.stream.flush()
        self._visible = True
        self._visible_width = width


def _display_width(text: str) -> int:
    width = wcswidth(text)
    return len(text) if width < 0 else width
