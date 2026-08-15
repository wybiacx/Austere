"""Shared text helpers for per-name-rendered tool guidance."""

from __future__ import annotations

import textwrap

# One width for every generated bullet: hand-tuned per-bullet widths would
# rot; a single width keeps generated wrapping deterministic and reviewable.
_WRAP_WIDTH = 78


def wrap_bullet(sentence: str) -> str:
    """Wrap one guidance bullet, continuing lines with a two-space indent."""
    return textwrap.fill(sentence, width=_WRAP_WIDTH, subsequent_indent="  ")


def oxford_join(names: list[str], conjunction: str) -> str:
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} {conjunction} {names[1]}"
    return f"{', '.join(names[:-1])}, {conjunction} {names[-1]}"
