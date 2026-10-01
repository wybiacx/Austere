"""Width-aware off-screen Rich rendering, isolated from publication."""

from __future__ import annotations

import re
from io import StringIO

from prompt_toolkit.formatted_text import ANSI, to_formatted_text

from austere.tui.console import create_console
from austere.tui.transcript.detail_page import PreparedDetailPage
from austere.tui.transcript.model import TranscriptBlock

Row = list[tuple[str, str]]
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def ansi_rows(text: str) -> list[Row]:
    """Keep styling but never forward content's terminal controls to the host."""
    text = _OSC.sub("", text)
    rows: list[Row] = [[]]
    for style, value, *_rest in to_formatted_text(ANSI(text)):
        if style == "[ZeroWidthEscape]":
            continue
        value = "".join(char for char in value if char == "\n" or (ord(char) >= 32 and ord(char) != 127))
        parts = value.split("\n")
        for index, part in enumerate(parts):
            if index:
                rows.append([])
            if part:
                rows[-1].append((style, part))
    if text.endswith("\n") and len(rows) > 1:
        rows.pop()
    return rows


def render_block(block: TranscriptBlock, width: int) -> list[Row]:
    if len(block.objects) == 1 and isinstance(page := block.objects[0], PreparedDetailPage):
        if page.width != width:
            raise ValueError("formatted detail page needs reindexing at this width")
        return [list(row) for row in page.rows]
    console = create_console(file=StringIO(), width=max(1, width), force_terminal=True, color_system="truecolor")
    objects, options = block.render_inputs()
    with console.capture() as capture:
        console.print(*objects, margin=False, **options)
    return ansi_rows(capture.get())
