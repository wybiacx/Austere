"""Single Rich Console instance for v2 TUI.

集中点：所有 v2 渲染走这个 console，主题已绑定。需要 mock 时直接替换 `_console`。
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.control import Control
from rich.segment import Segment

from austere.tui.theme import ATELIER_THEME

OUTPUT_MARGIN_COLUMNS = 2


class AustereConsole(Console):
    """Rich Console with Austere's transcript margin applied centrally."""

    output_margin_columns = OUTPUT_MARGIN_COLUMNS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._output_margin_disabled = 0

    def print(self, *objects: Any, **kwargs: Any) -> None:
        if self._should_indent(objects):
            objects = tuple(OutputMargin(renderable, self.output_margin_columns) for renderable in objects)
        super().print(*objects, **kwargs)

    def _should_indent(self, objects: tuple[Any, ...]) -> bool:
        return (
            bool(objects)
            and self._output_margin_disabled == 0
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
        blank = Segment(" " * self.columns)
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
        return Segment(text, style)


_console: Console | None = None


def get_console() -> Console:
    global _console
    if _console is None:
        # Pass no file so Rich resolves sys.stdout dynamically on every write.
        # This is load-bearing: prompt_toolkit's patch_stdout() swaps sys.stdout
        # for a proxy that draws above the persistent prompt. A Console pinned to
        # the original sys.stdout would bypass the proxy and print below the
        # prompt. force_terminal is set from the *real* terminal (the proxy
        # reports isatty()=False) so colors still render through the proxy.
        _console = create_console(force_terminal=_real_stdout_is_tty())
    return _console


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
    return AustereConsole(
        **kwargs,
    )


@contextmanager
def without_output_margin(console: Console | None = None) -> Iterator[None]:
    console = console or get_console()
    if not isinstance(console, AustereConsole):
        yield
        return
    console._output_margin_disabled += 1
    try:
        yield
    finally:
        console._output_margin_disabled -= 1


def set_console(console: Console) -> None:
    """Test hook：替换底层 console（用于捕获输出）。"""
    global _console
    _console = console


def reset_console() -> None:
    global _console
    _console = None
