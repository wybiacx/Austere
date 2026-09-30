"""Read-only chat viewport; scrolling never moves the input buffer's cursor."""

from __future__ import annotations

from prompt_toolkit.application.current import get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import AnyFormattedText, to_formatted_text
from prompt_toolkit.formatted_text.utils import split_lines
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from austere.tui.controls.chat_selection import ChatSelection
from austere.tui.transcript.viewport import TranscriptViewport


def execution_cursor(fragments: AnyFormattedText) -> Point:
    row = 0
    for style, text, *_rest in to_formatted_text(fragments):
        if style == "class:toolbar.cursor":
            return Point(x=0, y=row)
        row += text.count("\n")
    return Point(x=0, y=row)


class TranscriptControl(UIControl):
    def __init__(self, viewport: TranscriptViewport, selection: ChatSelection | None = None) -> None:
        self.viewport = viewport
        self.selection = selection

    def create_content(self, width: int, height: int) -> UIContent:
        if self.selection is not None:
            return self.selection.create_content(width, height)
        rows = self.viewport.visible(width, height)
        return UIContent(get_line=lambda index: rows[index], line_count=len(rows), show_cursor=False)

    def mouse_handler(self, mouse_event: MouseEvent):
        if (
            self.selection is not None
            and mouse_event.event_type == MouseEventType.MOUSE_DOWN
            and mouse_event.button == MouseButton.LEFT
            and not mouse_event.modifiers
        ):
            self.selection.begin()
            return None
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            self.viewport.scroll(-3)
        elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            self.viewport.scroll(3)
        else:
            return NotImplemented
        get_app().invalidate()
        return None


class ScrollableTextControl(UIControl):
    """A transient preview with independent scroll, never a transcript entry."""

    def __init__(self, text: AnyFormattedText) -> None:
        self.text = text
        self.offset = 0
        self.height = 1
        self.line_count = 0

    def create_content(self, width: int, height: int) -> UIContent:
        rows = list(split_lines(to_formatted_text(self.text)))
        self.height, self.line_count = max(1, height), len(rows)
        self.scroll(0)
        visible = rows[self.offset : self.offset + self.height]
        return UIContent(get_line=lambda index: visible[index], line_count=len(visible), show_cursor=False)

    def scroll(self, delta: int) -> None:
        self.offset = max(0, min(self.offset + delta, max(0, self.line_count - self.height)))

    def mouse_handler(self, mouse_event: MouseEvent):
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            self.scroll(-3)
        elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            self.scroll(3)
        else:
            return NotImplemented
        get_app().invalidate()
        return None
