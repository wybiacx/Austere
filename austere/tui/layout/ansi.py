"""SGR-only command output decoding, before measurement or clipping."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from rich.ansi import AnsiDecoder
from rich.cells import cell_len
from rich.text import Text

from austere.tui.layout.copying import text_clusters
from austere.tui.theme import GLYPHS

# LF and TAB remain text. CR is normalized by the output assembler, not treated
# as a cursor operation here. C1 forms must not become printable escape payloads.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class OutputDecoder:
    """Incremental SGR decoder; other terminal commands are consumed, never run.

    Keep one per input stream. Rendering consumes its Text snapshots, not this
    mutable state. OSC/DCS payloads are discarded without buffering them.
    """

    def __init__(self, *, check: Callable[[], None] | None = None) -> None:
        self._check = check
        self._sgr = AnsiDecoder()
        self._state = "text"
        self._parameters = ""

    def feed(self, value: str) -> Text:
        result = Text()
        index = next_check = 0
        while index < len(value):
            if self._check is not None and index >= next_check:
                self._check()
                next_check = index + 4096
            if self._state == "text":
                limit = min(len(value), next_check) if self._check is not None else len(value)
                control = _CONTROL.search(value, index, limit)
                end = control.start() if control else limit
                if end > index:
                    result.append(value[index:end], self._sgr.style)
                if control is None:
                    index = end
                    continue
                char = value[end]
                index = end + 1
                if char == "\x1b":
                    self._state = "escape"
                elif char == "\x9b":
                    self._state = "csi"
                elif char in "\x90\x98\x9d\x9e\x9f":
                    self._state = "string"
                continue

            char = value[index]
            index += 1
            if self._state == "escape":
                if char == "[":
                    self._state = "csi"
                    self._parameters = ""
                elif char in "]PX^_":
                    self._state = "string"
                elif " " <= char <= "/":
                    self._state = "intermediate"
                else:
                    self._state = "escape" if char == "\x1b" else "text"
            elif self._state == "intermediate":
                if "0" <= char <= "~":
                    self._state = "text"
            elif self._state in ("csi", "discard_csi"):
                if "@" <= char <= "~":
                    if char == "m" and self._state == "csi":
                        # Only a complete SGR reaches Rich: in particular its OSC
                        # hyperlink support is deliberately not exposed here.
                        self._sgr.decode_line(f"\x1b[{self._parameters}m")
                    self._parameters = ""
                    self._state = "text"
                elif char == "\x1b":
                    self._parameters = ""
                    self._state = "escape"
                elif self._state == "csi":
                    if char in "0123456789;" and len(self._parameters) < 512:
                        self._parameters += char
                    else:
                        self._parameters = ""
                        self._state = "discard_csi"
            elif self._state == "string":
                if char in "\x07\x9c":
                    self._state = "text"
                elif char == "\x1b":
                    self._state = "string_escape"
            elif self._state == "string_escape":
                if char in "\\\x07\x9c":
                    self._state = "text"
                elif char != "\x1b":
                    self._state = "string"
        return result


def output_lines(lines: Iterable[str | Text]) -> list[Text]:
    decoder = OutputDecoder()
    return [line.copy() if isinstance(line, Text) else decoder.feed(line) for line in lines]


def clip_output_line(value: Text, width: int) -> Text:
    """Clip a styled live row without cutting an escape or a grapheme cluster."""
    if width <= 0:
        return Text()
    if "\t" in value.plain:
        value = value.copy()
        value.expand_tabs()
    plain = value.plain
    if cell_len(plain) <= width:
        return value.copy()
    if plain.isascii():
        end = width - 1
    else:
        end = used = 0
        for _start, stop, cluster in text_clusters(plain):
            size = cell_len(cluster)
            if used + size > width - 1 or stop > width * 8:
                break
            end, used = stop, used + size
    clipped = value[:end]
    clipped.append(GLYPHS["ellipsis"])
    return clipped
