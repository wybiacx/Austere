"""Character boundaries and non-content decoration shared by copy-aware renderers."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator

from rich.style import Style

COPY_DECORATION = Style(meta={"austere.copy.decoration": True})


def text_clusters(text: str, *, base: int = 0) -> Iterator[tuple[int, int, str]]:
    index = 0
    while index < len(text):
        start = index
        index += 1
        while index < len(text) and _is_extension(text[index]):
            index += 1
        while index < len(text) and text[index] == "\u200d":
            index += 1
            if index < len(text):
                index += 1
                while index < len(text) and _is_extension(text[index]):
                    index += 1
        yield base + start, base + index, text[start:index]


def reverse_text_clusters(text: str) -> Iterator[tuple[int, int, str]]:
    """Walk a suffix without scanning the whole log line or splitting its glyphs."""
    index = len(text)
    while index:
        end = index
        index -= 1
        while index > 0 and _is_extension(text[index]):
            index -= 1
        while index > 0:
            if text[index] == "\u200d":
                index -= 1
            # A leading joiner has no preceding base to consume with it.
            elif index > 1 and text[index - 1] == "\u200d":
                index -= 2
            else:
                break
            while index > 0 and _is_extension(text[index]):
                index -= 1
        yield index, end, text[index:end]


def _is_extension(character: str) -> bool:
    codepoint = ord(character)
    return (
        unicodedata.combining(character) != 0
        or unicodedata.category(character) in {"Mc", "Me"}
        or 0xFE00 <= codepoint <= 0xFE0F
        or 0xE0100 <= codepoint <= 0xE01EF
        or 0x1F3FB <= codepoint <= 0x1F3FF
    )
