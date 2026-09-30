"""Live-control formatting over the shared, time-derived animation tokens."""

from __future__ import annotations

from austere.tui import messages
from austere.tui.layout import LABEL_SEP, format_turn_duration
from austere.tui.layout.animation import PULSE_PERIOD as _PULSE_PERIOD
from austere.tui.layout.animation import pulse_bullet_fragment as _pulse_bullet_fragment
from austere.tui.layout.animation import shimmer_fragments as _shimmer_fragments
from austere.tui.layout.animation import spinner_frame as _spinner_frame

__all__ = ["_PULSE_PERIOD", "_pulse_bullet_fragment", "_shimmer_fragments", "_spinner_frame", "_execution_row"]


def _execution_row(label: str, elapsed: float) -> list[tuple[str, str]]:
    frame = _spinner_frame(elapsed)
    label = label[:1].upper() + label[1:]
    text = f"{label}{LABEL_SEP}{format_turn_duration(elapsed)}{LABEL_SEP}{messages.hint('live.exec.stop_hint')}"
    return [
        ("class:toolbar.spinner", f"{frame} "),
        *_shimmer_fragments(text, elapsed),
    ]
