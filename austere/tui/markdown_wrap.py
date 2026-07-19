"""CJK-aware Rich text wrapping for Markdown prose."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from rich.cells import cell_len
from rich.console import Console, JustifyMethod, OverflowMethod
from rich.containers import Lines
from rich.style import Style
from rich.text import Text

_CLOSING_PUNCTUATION = frozenset("，。！？；：、）》」】〕〉…％‰℃）］｝〉》」』】〗〙〛’”")
_OPENING_PUNCTUATION = frozenset("（《「【〔〈“‘［｛〈《「『【〖〘〚")
_ZWJ = "\u200d"


@dataclass(frozen=True)
class _Unit:
    start: int
    end: int
    width: int
    kind: str
    text: str


class CJKText(Text):
    """A ``Text`` variant that fills lines naturally with CJK prose.

    Rich deliberately wraps whitespace-delimited words. A long run of CJK
    characters is therefore moved as one word when it fits on an empty line,
    leaving a large gap after a preceding English word. This subclass keeps
    Rich's behavior unless ordinary fold wrapping contains breakable CJK text.
    """

    def copy(self) -> CJKText:
        return CJKText(
            self.plain,
            style=self.style,
            justify=self.justify,
            overflow=self.overflow,
            no_wrap=self.no_wrap,
            end=self.end,
            tab_size=self.tab_size,
            spans=list(self.spans),
        )

    def wrap(
        self,
        console: Console,
        width: int,
        *,
        justify: JustifyMethod | None = None,
        overflow: OverflowMethod | None = None,
        tab_size: int = 8,
        no_wrap: bool | None = None,
    ) -> Lines:
        wrap_overflow = overflow or self.overflow or "fold"
        wrap_no_wrap = _pick_bool(no_wrap, self.no_wrap, False) or overflow == "ignore"
        code_style = console.get_style("markdown.code", default="none")

        if wrap_no_wrap or wrap_overflow != "fold" or not _has_unprotected_cjk(self, code_style):
            return super().wrap(
                console,
                width,
                justify=justify,
                overflow=overflow,
                tab_size=tab_size,
                no_wrap=no_wrap,
            )

        wrap_justify = justify or self.justify or "default"
        lines = Lines()
        for source_line in self.split(allow_blank=True):
            if "\t" in source_line:
                source_line.expand_tabs(tab_size)
            protected = _protected_ranges(source_line, code_style)
            offsets = _divide_line(source_line.plain, width, protected)
            new_lines = source_line.divide(offsets)
            for line in new_lines:
                line.rstrip_end(width)
            if wrap_justify:
                new_lines.justify(console, width, justify=wrap_justify, overflow=wrap_overflow)
            for line in new_lines:
                line.truncate(width, overflow=wrap_overflow)
            lines.extend(new_lines)
        return lines


def _pick_bool(*values: bool | None) -> bool:
    return next((value for value in values if value is not None), False)


def _has_unprotected_cjk(text: Text, code_style: Style) -> bool:
    protected = _protected_ranges(text, code_style)
    return any(
        _is_breakable_cjk(cluster) and not _range_is_protected(start, end, protected)
        for start, end, cluster in _clusters(text.plain)
    )


def _protected_ranges(text: Text, code_style: Style) -> list[tuple[int, int]]:
    # A span counts as inline code when it already carries every attribute of
    # ``markdown.code`` (adding the style leaves it unchanged). This assumes the
    # theme gives ``markdown.code`` a distinctive combination (color + bgcolor +
    # bold by default); a theme that reduced it to e.g. bare ``bold`` would make
    # plain bold prose look protected here.
    ranges = [
        (span.start, span.end)
        for span in text.spans
        if isinstance(span.style, Style) and span.style + code_style == span.style
    ]
    if not ranges:
        return []
    ranges.sort()
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        previous_start, previous_end = merged[-1]
        if start <= previous_end:
            merged[-1] = (previous_start, max(previous_end, end))
        else:
            merged.append((start, end))
    return merged


def _divide_line(text: str, width: int, protected: list[tuple[int, int]]) -> list[int]:
    if not text or width <= 0:
        return []
    units = _units(text, protected)
    if not units:
        return []

    offsets: list[int] = []
    line_start = 0
    unit_count = len(units)
    while line_start < unit_count:
        cell_width = 0
        fit_end = line_start
        while fit_end < unit_count:
            unit = units[fit_end]
            next_width = cell_width + unit.width
            if next_width > width and unit.kind != "space":
                break
            cell_width = next_width
            fit_end += 1
            if cell_width > width:
                break

        if fit_end >= unit_count:
            break

        if fit_end == line_start:
            unit = units[line_start]
            folded = _fold_unit(text, unit, width)
            offsets.extend(folded)
            if line_start + 1 < unit_count and (not offsets or offsets[-1] != unit.end):
                offsets.append(unit.end)
            line_start += 1
            continue

        break_at = _last_legal_boundary(units, line_start, fit_end)
        if break_at is None:
            break_at = fit_end
        offset = units[break_at].start
        if not offsets or offsets[-1] != offset:
            offsets.append(offset)
        line_start = break_at

    return offsets


def _last_legal_boundary(units: list[_Unit], start: int, fit_end: int) -> int | None:
    for boundary in range(fit_end, start, -1):
        if boundary < len(units) and _can_break(units[boundary - 1], units[boundary]):
            return boundary
    return None


def _can_break(left: _Unit, right: _Unit) -> bool:
    if left.kind == "space":
        return True
    if right.kind == "space":
        return False
    if left.kind == "protected" or right.kind == "protected":
        return True
    if left.text[-1] in _OPENING_PUNCTUATION or right.text[0] in _CLOSING_PUNCTUATION:
        return False
    return left.kind == "cjk" or right.kind == "cjk"


def _fold_unit(text: str, unit: _Unit, width: int) -> list[int]:
    offsets: list[int] = []
    current_width = 0
    for start, _end, cluster in _clusters(text[unit.start : unit.end], base=unit.start):
        cluster_width = cell_len(cluster)
        if current_width and current_width + cluster_width > width:
            offsets.append(start)
            current_width = 0
        current_width += cluster_width
    return offsets


def _units(text: str, protected: list[tuple[int, int]]) -> list[_Unit]:
    units: list[_Unit] = []
    clusters = list(_clusters(text))
    index = 0
    while index < len(clusters):
        start, end, cluster = clusters[index]
        protected_range = _containing_range(start, end, protected)
        if protected_range is not None:
            range_start, range_end = protected_range
            protected_text = text[range_start:range_end]
            units.append(_Unit(range_start, range_end, cell_len(protected_text), "protected", protected_text))
            while index < len(clusters) and clusters[index][1] <= range_end:
                index += 1
            continue

        if cluster.isspace():
            kind = "space"
        elif _is_breakable_cjk(cluster):
            kind = "cjk"
        else:
            kind = "word"

        if kind == "word":
            word_start = start
            word_end = end
            index += 1
            while index < len(clusters):
                next_start, next_end, next_cluster = clusters[index]
                if _containing_range(next_start, next_end, protected) is not None:
                    break
                if next_cluster.isspace() or _is_breakable_cjk(next_cluster):
                    break
                word_end = next_end
                index += 1
            word = text[word_start:word_end]
            units.append(_Unit(word_start, word_end, cell_len(word), kind, word))
            continue

        units.append(_Unit(start, end, cell_len(cluster), kind, cluster))
        index += 1
    return units


def _clusters(text: str, *, base: int = 0):
    index = 0
    length = len(text)
    while index < length:
        start = index
        index += 1
        while index < length and _is_cluster_extension(text[index]):
            index += 1
        while index < length and text[index] == _ZWJ:
            index += 1
            if index < length:
                index += 1
                while index < length and _is_cluster_extension(text[index]):
                    index += 1
        yield base + start, base + index, text[start:index]


def _is_cluster_extension(character: str) -> bool:
    codepoint = ord(character)
    return (
        unicodedata.combining(character) != 0
        or unicodedata.category(character) in {"Mc", "Me"}
        or 0xFE00 <= codepoint <= 0xFE0F
        or 0xE0100 <= codepoint <= 0xE01EF
        or 0x1F3FB <= codepoint <= 0x1F3FF
    )


def _is_breakable_cjk(cluster: str) -> bool:
    character = cluster[0]
    category = unicodedata.category(character)
    return unicodedata.east_asian_width(character) in {"W", "F"} and category[0] in {"L", "N", "P"}


def _range_is_protected(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return _containing_range(start, end, ranges) is not None


def _containing_range(start: int, end: int, ranges: list[tuple[int, int]]) -> tuple[int, int] | None:
    for range_start, range_end in ranges:
        if range_start <= start and end <= range_end:
            return range_start, range_end
        if range_start > start:
            break
    return None
