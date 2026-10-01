"""Lazy, copy-only Rich layout with provenance retained before ANSI serialization."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from io import StringIO
from threading import Event

from rich.console import ConsoleOptions, RenderableType
from rich.segment import Segment
from rich.style import Style
from rich.text import Text

from austere.tui.console import AustereConsole
from austere.tui.layout.copying import text_clusters
from austere.tui.theme import ATELIER_THEME
from austere.tui.transcript.detail_page import PreparedDetailPage
from austere.tui.transcript.model import TranscriptBlock
from austere.tui.transcript.render import Row, ansi_rows

_SOURCE = "austere.copy.source"
_DECORATION = "austere.copy.decoration"


class CopyCancelled(Exception):
    """A background extraction acknowledged its owner's cancellation request."""


def check_cancelled(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CopyCancelled


@dataclass(frozen=True, eq=False)
class Source:
    text: str


@dataclass(frozen=True)
class Origin:
    source: Source
    start: int
    end: int


@dataclass(frozen=True)
class CopyChar:
    text: str
    origin: Origin | None = None
    decoration: bool = False


@dataclass
class CopyLayout:
    rows: list[Row]
    characters: list[list[CopyChar]]

    def slice(self, row: int, start: int = 0, end: int | None = None) -> list[CopyChar]:
        chars = [char for char in self.characters[row][start:end] if not char.decoration]
        # Rich's layout padding has no source. Source whitespace (including
        # code indentation) must survive; strip neither with a plain rstrip().
        while chars and chars[0].origin is None and chars[0].text.isspace():
            chars.pop(0)
        while chars and chars[-1].origin is None and chars[-1].text.isspace():
            chars.pop()
        return chars

    def extract(self, start: tuple[int, int], end: tuple[int, int]) -> str:
        result = CopyBuffer()
        for row in range(start[0], end[0] + 1):
            result.append(self.slice(row, start[1] if row == start[0] else 0, end[1] if row == end[0] else None))
        return result.text


class CopyBuffer:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.previous: Origin | None = None

    def append(self, chars: list[CopyChar]) -> None:
        first = chars[0].origin if chars else None
        separator = "\n" if self.parts else ""
        if self.previous and first and self.previous.source is first.source:
            gap = first.source.text[self.previous.end : first.start]
            # Missing non-whitespace means clipping, NOT wrapping. Never
            # resurrect hidden source text between two visible endpoints.
            safe_space = all(char in "\n\t" or (ord(char) >= 32 and char.isspace()) for char in gap)
            if first.start >= self.previous.end and safe_space:
                separator = gap
        self.parts.append(separator + "".join(char.text for char in chars))
        self.previous = chars[-1].origin if chars else None

    @property
    def text(self) -> str:
        return "".join(self.parts)


class _CopyConsole(AustereConsole):
    def __init__(self, width: int, cancel: Event | None) -> None:
        self.cancel = cancel
        super().__init__(
            file=StringIO(),
            width=max(1, width),
            force_terminal=True,
            color_system="truecolor",
            theme=ATELIER_THEME,
            markup=False,
            highlight=False,
        )
        self.sources: list[Source] = []
        self.segments: list[Segment] = []

    def render(self, renderable: RenderableType, options: ConsoleOptions | None = None) -> Iterable[Segment]:
        check_cancelled(self.cancel)
        if isinstance(renderable, str):
            current = options or self.options
            renderable = self.render_str(renderable, markup=current.markup, highlight=current.highlight)
        if isinstance(renderable, Text):
            renderable = renderable.copy()
            source_id = len(self.sources)
            self.sources.append(Source(renderable.plain))
            for index, (start, end, _text) in enumerate(text_clusters(renderable.plain)):
                if index % 256 == 0:
                    check_cancelled(self.cancel)
                renderable.stylize(Style(meta={_SOURCE: (source_id, start, end)}), start, end)
        for index, segment in enumerate(super().render(renderable, options)):
            if index % 256 == 0:
                check_cancelled(self.cancel)
            yield segment

    def _render_buffer(self, buffer: Iterable[Segment]) -> str:
        # This is the final Rich hook after print's style/crop processing.
        # ANSI capture alone loses provenance. Keep the hook local to this
        # off-screen console and guard it with display-equivalence tests.
        def segments():
            for index, segment in enumerate(buffer):
                if index % 256 == 0:
                    check_cancelled(self.cancel)
                self.segments.append(segment)
                yield segment

        return super()._render_buffer(segments())


def render_copy_layout(
    block: TranscriptBlock,
    width: int,
    *,
    cancel: Event | None = None,
    page_sources: dict[int, CopyLayout] | None = None,
) -> CopyLayout:
    check_cancelled(cancel)
    if len(block.objects) == 1 and isinstance(page := block.objects[0], PreparedDetailPage):
        if width != page.width:
            raise ValueError("formatted detail page needs reindexing at this width")
        key = id(page.source)
        layout = page_sources.get(key) if page_sources is not None else None
        if layout is None:
            layout = render_copy_layout(page.source, width, cancel=cancel)
            if page_sources is not None:
                page_sources[key] = layout
        stop = page.start + len(page.rows)
        return CopyLayout(layout.rows[page.start : stop], layout.characters[page.start : stop])
    objects, options = block.render_inputs()
    check_cancelled(cancel)
    console = _CopyConsole(width, cancel)
    with console.capture() as capture:
        console.print(*objects, margin=False, **options)
    check_cancelled(cancel)
    rows = ansi_rows(capture.get())
    check_cancelled(cancel)
    characters: list[list[CopyChar]] = [[]]
    processed = 0
    for segment in console.segments:
        if segment.control:
            continue
        metadata = segment.style.meta if segment.style else {}
        location = metadata.get(_SOURCE)
        origin = Origin(console.sources[location[0]], location[1], location[2]) if location else None
        decoration = bool(metadata.get(_DECORATION))
        for char in segment.text:
            processed += 1
            if processed % 256 == 0:
                check_cancelled(cancel)
            if char == "\n":
                characters.append([])
            elif ord(char) >= 32 and ord(char) != 127:
                characters[-1].append(CopyChar(char, origin, decoration))
    characters = characters[: len(rows)]
    for index, row in enumerate(rows):
        if index % 256 == 0:
            check_cancelled(cancel)
        plain = "".join(text for _style, text in row)
        # Literal terminal controls can change the ANSI projection. In that
        # case only the sanitized visible text is copyable, never its source.
        if index >= len(characters):
            characters.append([CopyChar(char) for char in plain])
        elif "".join(char.text for char in characters[index]) != plain:
            characters[index] = [CopyChar(char) for char in plain]
    return CopyLayout(rows, characters)
