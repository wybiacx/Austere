"""Width-specific formatted rows, with their original render source for lazy copying."""

from __future__ import annotations

from dataclasses import dataclass

from austere.tui.transcript.model import TranscriptBlock


@dataclass(frozen=True)
class PreparedDetailPage:
    source: TranscriptBlock
    width: int
    start: int
    rows: tuple[tuple[tuple[str, str], ...], ...]
