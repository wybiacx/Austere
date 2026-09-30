"""Time-derived animation tokens shared by retained blocks and live controls."""

from __future__ import annotations

import math

from rich.color import Color

from austere.tui.theme import GLYPHS, PALETTE

PULSE_PERIOD = 1.1
_SPINNER_PERIOD = 0.12
_SHIMMER_SPEED = 9.0
_SHIMMER_WIDTH = 8.0
_SHIMMER_TAIL = 14
_SHIMMER_BASE_RGB = Color.parse(PALETTE["shimmer_base"]).get_truecolor()
_SHIMMER_PEAK_RGB = Color.parse(PALETTE["shimmer_peak"]).get_truecolor()
_PULSE_PEAK_RGB = Color.parse(PALETTE["tool"]).get_truecolor()
_PULSE_BASE_RGB = tuple(round(channel * 0.45) for channel in _PULSE_PEAK_RGB)


def spinner_frame(elapsed: float) -> str:
    frames = GLYPHS["spinner_frames"]
    return frames[int(elapsed / _SPINNER_PERIOD) % len(frames)]


def shimmer_fragments(text: str, elapsed: float) -> list[tuple[str, str]]:
    center = (elapsed * _SHIMMER_SPEED) % (len(text) + _SHIMMER_TAIL)
    fragments = []
    for index, char in enumerate(text):
        distance = abs(index - center)
        intensity = 0.5 * (1.0 + math.cos(math.pi * distance / _SHIMMER_WIDTH)) if distance < _SHIMMER_WIDTH else 0.0
        r, g, b = (
            round(base + intensity * (peak - base))
            for base, peak in zip(_SHIMMER_BASE_RGB, _SHIMMER_PEAK_RGB, strict=True)
        )
        fragments.append((f"fg:#{r:02x}{g:02x}{b:02x}", char))
    return fragments


def pulse_bullet_fragment(elapsed: float) -> tuple[str, str]:
    intensity = 0.5 * (1.0 - math.cos(2.0 * math.pi * elapsed / PULSE_PERIOD))
    r, g, b = (
        round(base + intensity * (peak - base)) for base, peak in zip(_PULSE_BASE_RGB, _PULSE_PEAK_RGB, strict=True)
    )
    return (f"fg:#{r:02x}{g:02x}{b:02x}", GLYPHS["response_prefix"])
