"""Read-only chat viewport; scrolling never moves the input buffer's cursor."""

from __future__ import annotations

from prompt_toolkit.application.current import get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import FilterOrBool, to_filter
from prompt_toolkit.formatted_text import AnyFormattedText, to_formatted_text
from prompt_toolkit.formatted_text.utils import split_lines
from prompt_toolkit.layout.controls import FormattedTextControl, UIContent, UIControl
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
    def __init__(
        self,
        viewport: TranscriptViewport,
        selection: ChatSelection | None = None,
        *,
        allow_selection: FilterOrBool = True,
    ) -> None:
        self.viewport = viewport
        self.selection = selection
        self.allow_selection = to_filter(allow_selection)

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
            if self.allow_selection():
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


class ScrollableChoiceControl(FormattedTextControl):
    """Read a focused menu without moving its selected-item or editing cursor."""

    def __init__(self, text: AnyFormattedText, *, allow_reading: FilterOrBool = True) -> None:
        super().__init__(text, focusable=True)
        self.allow_reading = to_filter(allow_reading)
        self._read_line: int | None = None

    def follow_cursor(self) -> None:
        self._read_line = None

    def create_content(self, width: int, height: int | None) -> UIContent:
        content = super().create_content(width, height)
        if self._read_line is None or not self.allow_reading():
            return content
        # FormattedTextControl caches UIContent: never replace its real cursor in place.
        return UIContent(
            get_line=content.get_line,
            line_count=content.line_count,
            cursor_position=Point(x=0, y=max(0, min(self._read_line, content.line_count - 1))),
            menu_position=content.menu_position,
            show_cursor=content.show_cursor,
        )

    def scroll(self, direction: int, *, page: bool = False) -> None:
        app = get_app()
        window = app.layout.current_window
        info = window.render_info
        if not self.allow_reading() or window.content is not self or info is None:
            return
        step = max(1, info.window_height - 1)
        if not page:
            step = min(3, step)
        self._read_line = max(0, min(window.vertical_scroll + direction * step, info.content_height - 1))
        window.vertical_scroll = self._read_line
        app.invalidate()

    def mouse_handler(self, mouse_event: MouseEvent):
        if self.allow_reading() and mouse_event.event_type in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            self.scroll(-1 if mouse_event.event_type == MouseEventType.SCROLL_UP else 1)
            return None
        return super().mouse_handler(mouse_event)


class ScrollableTextControl(UIControl):
    """A transient preview with independent scroll, never a transcript entry."""

    def __init__(self, text: AnyFormattedText) -> None:
        self.text = text
        self.offset = 0
        self.height = 1
        self.line_count = 0

    def _rows(self, width: int | None) -> list:
        # A captured header can re-render at the width this control was
        # given (`menu_header.capture_menu_header` attaches `at_width`);
        # anything else is fixed text.
        at_width = getattr(self.text, "at_width", None)
        text = at_width(width) if at_width is not None and width else self.text
        return list(split_lines(to_formatted_text(text)))

    def preferred_height(self, width, max_available_height, wrap_lines, get_line_prefix) -> int:
        return len(self._rows(width))

    def create_content(self, width: int, height: int) -> UIContent:
        rows = self._rows(width)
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
