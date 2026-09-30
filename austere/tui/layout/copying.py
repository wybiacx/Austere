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


def _is_extension(character: str) -> bool:
    codepoint = ord(character)
    return (
        unicodedata.combining(character) != 0
        or unicodedata.category(character) in {"Mc", "Me"}
        or 0xFE00 <= codepoint <= 0xFE0F
        or 0xE0100 <= codepoint <= 0xE01EF
        or 0x1F3FB <= codepoint <= 0x1F3FF
    )
