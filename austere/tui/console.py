"""Single Rich Console instance for v2 TUI.

集中点：所有 v2 渲染走这个 console，主题已绑定。需要 mock 时直接替换 `_console`。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from typing import Any

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.control import Control
from rich.segment import Segment
from rich.style import Style

from austere.tui import messages
from austere.tui.layout.copying import COPY_DECORATION
from austere.tui.theme import ATELIER_THEME
from austere.tui.transcript.model import TranscriptStore

OUTPUT_MARGIN_COLUMNS = 2


class AustereConsole(Console):
    """Rich Console with Austere's transcript margin applied centrally.

    margin/marker 是 print 的一等参数：`margin=False` 顶格打印（banner、
    info/error、turn 完成行等非 transcript 块），`marker=` 在首行左 gutter 放
    块头字形（`●` 响应/工具/审批头）。不再有逃逸上下文管理器——margin 的取舍
    在每个调用点自明。
    """

    output_margin_columns = OUTPUT_MARGIN_COLUMNS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.transcript: TranscriptStore | None = None
        self._capture_depth = 0

    def _render_buffer(self, buffer: Iterable[Segment]) -> str:
        # Rich caches ANSI on Style without a color-system key, including in
        # copy(). Keep that cache local to serialization, not shared themes or
        # renderables used by both terminal and truecolor off-screen consoles.
        def isolated_segments() -> Iterator[Segment]:
            copies: dict[int, tuple[Style, Style]] = {}
            for text, style, control in buffer:
                if style:
                    key = id(style)
                    if key not in copies:
                        local = style.copy()
                        local._ansi = None
                        copies[key] = (style, local)
                    style = copies[key][1]
                yield Segment(text, style, control)

        return super()._render_buffer(isolated_segments())

    def begin_capture(self) -> None:
        self._capture_depth += 1
        super().begin_capture()

    def end_capture(self) -> str:
        try:
            return super().end_capture()
        finally:
            self._capture_depth -= 1

    def _publish(self, objects, options, *, block_id=None, details=None) -> int | None:
        if self.transcript is not None and not self._capture_depth:
            if block_id is not None:
                self.transcript.update(block_id, objects, options, details=details)
                return block_id
            return self.transcript.append(objects, options, details=details)
        super().print(*objects, **options)
        return None

    def print(
        self,
        *objects: Any,
        margin: bool = True,
        marker: str | None = None,
        marker_style: str | None = None,
        block_id: int | None = None,
        details: RenderableType | None = None,
        **kwargs: Any,
    ) -> int | None:
        detail_objects = None
        if details is not None:
            detail_objects = (
                OutputMargin(details, self.output_margin_columns, marker=marker, marker_style=marker_style)
                if margin
                else details,
            )
        if marker is not None:
            # marker 语义上就是「带标记的 margin 首行」：与 margin=False 矛盾，
            # 只对单一 renderable 有意义，且不接受已包裹的 OutputMargin/Control
            # （普通路径对它们静默跳过是历史防双包；marker 路径两份指令冲突，
            # 静默任何一边都藏 bug，直接拒绝）。
            if not margin:
                raise ValueError("marker requires the margin; margin=False contradicts it")
            if len(objects) != 1:
                raise ValueError("marker requires exactly one renderable")
            if isinstance(objects[0], (Control, OutputMargin)):
                raise ValueError("marker requires an unwrapped renderable")
            return self._publish(
                (OutputMargin(objects[0], self.output_margin_columns, marker=marker, marker_style=marker_style),),
                kwargs,
                block_id=block_id,
                details=detail_objects,
            )
        if margin and self._should_indent(objects):
            objects = tuple(OutputMargin(renderable, self.output_margin_columns) for renderable in objects)
        return self._publish(objects, kwargs, block_id=block_id, details=detail_objects)

    def _should_indent(self, objects: tuple[Any, ...]) -> bool:
        return (
            bool(objects)
            and self.output_margin_columns > 0
            and not any(isinstance(renderable, (Control, OutputMargin)) for renderable in objects)
        )


class OutputMargin:
    """Reserve symmetric transcript margins without padding the right edge.

    An optional ``marker`` replaces the blank left gutter on the **first** line
    only (e.g. a ``●`` response bullet), padded with spaces to the full margin
    width so the body stays aligned regardless of the glyph's cell width.
    """

    def __init__(
        self,
        renderable: RenderableType,
        columns: int,
        *,
        marker: str | None = None,
        marker_style: str | None = None,
    ) -> None:
        self.renderable = renderable
        self.columns = max(0, columns)
        self.marker = marker
        self.marker_style = marker_style

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        body_width = max(1, options.max_width - self.columns * 2)
        body_options = options.update(width=body_width, max_width=body_width)
        lines = console.render_lines(self.renderable, body_options, pad=False)
        blank = Segment(" " * self.columns, COPY_DECORATION)
        first_prefix = self._marker_prefix(console) if self.marker else blank
        for index, line in enumerate(lines):
            yield first_prefix if index == 0 else blank
            yield from line
            yield Segment.line()

    def _marker_prefix(self, console: Console) -> Segment:
        text = self.marker or ""
        pad = self.columns - cell_len(text)
        if pad > 0:
            text += " " * pad
        style = console.get_style(self.marker_style) if self.marker_style else None
        return Segment(text, COPY_DECORATION + style if style else COPY_DECORATION)


_console: AustereConsole | None = None


def get_console() -> AustereConsole:
    global _console
    if _console is None:
        # Keep stdout resolution dynamic across the session's output routing.
        # Full-screen publication is handled before rendering; plain output and
        # terminal controls still use the currently owned stream.
        _console = create_console(force_terminal=_real_stdout_is_tty())
    return _console


@contextmanager
def terminal_title() -> Iterator[None]:
    """Own the title outside patch_stdout; xterm title stacks restore it on exit."""
    console = get_console()
    stream = console.file
    enabled = False
    with suppress(OSError, ValueError):
        # force_terminal can be set for recordings, so check the actual stream too.
        enabled = (
            stream.isatty() and console.is_terminal and not console.is_dumb_terminal and not console.legacy_windows
        )
    saved = False
    try:
        if enabled:
            with suppress(OSError, ValueError):
                stream.write("\x1b[22;0t")
                saved = True
                stream.flush()
                console.set_window_title(messages.text("console.terminal_title"))
        yield
    finally:
        if saved:
            # No title query: responses would compete with the REPL's input reader.
            with suppress(OSError, ValueError):
                stream.write("\x1b[23;0t")
                stream.flush()


def interactive_terminal() -> bool:
    return bool(sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb")


def _real_stdout_is_tty() -> bool:
    stream = sys.__stdout__
    try:
        return bool(stream) and stream.isatty()
    except (ValueError, OSError):
        return False


def create_console(**kwargs: Any) -> AustereConsole:
    kwargs.setdefault("theme", ATELIER_THEME)
    kwargs.setdefault("force_terminal", None)
    kwargs.setdefault("soft_wrap", False)
    kwargs.setdefault("highlight", False)
    # markup off (D27): everything this console prints is either a `Text`/
    # renderable the render layer built, or data — a command spelling, a path,
    # a tool argument, a model's output. Rich's default is to read `[...]` in a
    # bare `str` as a style tag, so `/rollback [id|--last-turn]` reached the
    # screen as `/rollback ` and a `Table.add_row(str)` silently ate any
    # bracket in its data. Nothing in `austere/tui/` writes markup on purpose,
    # so the feature only ever cost content. Styling stays explicit: `Text`,
    # style names from `theme.py`, and `Syntax` for code.
    kwargs.setdefault("markup", False)
    return AustereConsole(
        **kwargs,
    )


def set_console(console: AustereConsole) -> None:
    """Test hook：替换底层 console（用于捕获输出）。

    渲染层调用 `print(margin=..., marker=...)`，所以替身必须是 AustereConsole
    （经 `create_console(record=True)` 构造即可）；装入时即拒绝，免得错误
    推迟到第一次顶格打印才以难解的 TypeError 现形。
    """
    if not isinstance(console, AustereConsole):
        raise TypeError("set_console requires an AustereConsole (use create_console(...))")
    global _console
    _console = console


def reset_console() -> None:
    global _console
    _console = None
