"""Mouse capture and edge scrolling for the chat, never the input buffer."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from prompt_toolkit.application import Application
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import UIContent
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from austere.tui.transcript.render import Row
from austere.tui.transcript.selection import Position, SelectedRange, TranscriptSelection
from austere.tui.transcript.viewport import TranscriptFrame, TranscriptViewport

SCROLL_INTERVAL = 0.1
SCROLL_ROWS = 3


class ChatWindow(Window):
    bounds = None

    def write_to_screen(self, screen, mouse_handlers, write_position, parent_style, erase_bg, z_index):
        self.bounds = write_position
        super().write_to_screen(screen, mouse_handlers, write_position, parent_style, erase_bg, z_index)


class ChatContent(UIContent):
    def __init__(
        self, frame: TranscriptFrame, rows: list[Row], selection: TranscriptSelection | None, end: Position | None
    ) -> None:
        super().__init__(get_line=lambda index: rows[index], line_count=len(rows), show_cursor=False)
        self.frame = frame
        self.selection = selection
        self.end = end


class ChatSelection:
    def __init__(self, viewport: TranscriptViewport) -> None:
        self.viewport = viewport
        self.selection: TranscriptSelection | None = None
        self.frame: TranscriptFrame | None = None
        self._pending_scroll = False
        self.app: Application | None = None
        self.window: ChatWindow | None = None
        self.on_copy: Callable[[SelectedRange], None] = lambda selected: None
        self.pointer = (0, 0)
        self._timer: asyncio.TimerHandle | None = None

    @property
    def active(self) -> bool:
        return self.selection is not None

    @property
    def unread(self) -> bool:
        return self.selection.unread if self.selection else self.viewport.unread

    def create_content(self, width: int, height: int) -> ChatContent:
        if self.selection:
            pinned = self.selection.viewport
            if not self.selection.valid or (width, height) != (pinned.width, pinned.height):
                self.cancel()
        viewport = self.selection.viewport if self.selection else self.viewport
        frame = viewport.layout(width, height)
        end = None
        if self.selection:
            if self._pending_scroll:
                end = self.selection.hit(*self.pointer, frame=frame)
            rows = self.selection.rows(width, height, frame=frame, end=end)
        else:
            rows = frame.rows
        return ChatContent(frame, rows, self.selection, end)

    def present(self, content: ChatContent) -> None:
        if not content.frame.commit():
            return
        if self.frame is not None and self.frame.pin is not content.frame.pin and self.frame.pin is not None:
            self.frame.pin.release()
        self.frame = content.frame
        if self.selection is not None and content.selection is self.selection:
            self.selection.present(content.frame, content.end)
            self._pending_scroll = False

    def begin(self) -> None:
        frame = self.frame
        if frame is None or not frame.valid or not frame.entries:
            return
        self.cancel()
        self.selection = TranscriptSelection(self.viewport, *self.pointer, frame=frame)
        self._invalidate()

    def cancel(self) -> None:
        self._stop_timer()
        if self.selection:
            self.selection.restore()
        self.selection = None
        self._pending_scroll = False
        self._invalidate()

    def close(self) -> None:
        self.cancel()
        if self.frame is not None and self.frame.pin is not None:
            self.frame.pin.release()
        self.frame = None
        self.viewport.forget_frame()

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _invalidate(self) -> None:
        if self.app is not None:
            self.app.invalidate()

    def after_render(self, app: Application) -> None:
        self.app = app
        if self.window is None or self.window not in app.layout.visible_windows:
            if self.frame is not None or self.active:
                self.close()
            return
        info = self.window.render_info
        if info is None or not isinstance(info.ui_content, ChatContent):
            return
        self.present(info.ui_content)
        original = app.renderer.mouse_handlers
        guarded = MouseHandlers()
        size = app.output.get_size()

        def dispatch(event: MouseEvent):
            bounds = self.window.bounds
            self.pointer = (event.position.x - bounds.xpos, event.position.y - bounds.ypos)
            if self.selection and not self.selection.valid:
                self.cancel()
            if self.selection and self._handle_drag(event):
                return None
            return original.mouse_handlers[event.position.y][event.position.x](event)

        # Always install the dispatcher, even before a selection exists. A
        # down/move/up packet batch need not contain a render between events.
        guarded.set_mouse_handler_for_range(0, size.columns, 0, size.rows, dispatch)
        app.renderer.mouse_handlers = guarded

    def _handle_drag(self, event: MouseEvent) -> bool:
        selection = self.selection
        if event.event_type == MouseEventType.MOUSE_DOWN:
            self.cancel()
            return False
        if event.event_type == MouseEventType.MOUSE_UP:
            if event.button not in (MouseButton.LEFT, MouseButton.UNKNOWN):
                return True
            selection.move(*self.pointer)
            chosen = selection.selected_range()
            self.cancel()
            if chosen is not None:
                self.on_copy(chosen)
            return True
        if event.event_type == MouseEventType.MOUSE_MOVE:
            if event.button == MouseButton.NONE:
                self.cancel()  # The release happened outside the terminal.
                return True
            if event.button not in (MouseButton.LEFT, MouseButton.UNKNOWN):
                return True
            selection.move(*self.pointer)
            self._update_timer()
        elif event.event_type in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            direction = -1 if event.event_type == MouseEventType.SCROLL_UP else 1
            self._pending_scroll |= selection.viewport.scroll(direction * SCROLL_ROWS)
            self._update_timer()
        else:
            return True
        self._invalidate()
        return True

    def _direction(self) -> int:
        if self.selection is None or not self.selection.moved:
            return 0
        y = self.pointer[1]
        return -1 if y <= 0 else 1 if y >= self.selection.viewport.height - 1 else 0

    def _update_timer(self) -> None:
        if not self._direction():
            self._stop_timer()
        elif self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(SCROLL_INTERVAL, self._tick)

    def _tick(self) -> None:
        self._timer = None
        selection = self.selection
        if selection is None:
            return
        if not selection.valid:
            self.cancel()
            return
        direction = self._direction()
        if not direction:
            return
        if selection.viewport.scroll(direction * SCROLL_ROWS):
            self._pending_scroll = True
            self._invalidate()
            self._update_timer()
