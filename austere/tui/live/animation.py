"""live region 的三种动效：spinner 帧、shimmer 扫光、pulse 呼吸。

三者都只吃一个 `elapsed`，所以每一帧的画面由时间唯一决定——渲染是纯函数，
重画多少次都一样。端点颜色一律派生自 `PALETTE`，不写裸 RGB（阶段 4/5）。
"""

from __future__ import annotations

import math

from rich.color import Color

from austere.tui import messages
from austere.tui.layout import LABEL_SEP, format_turn_duration
from austere.tui.theme import GLYPHS, PALETTE

_SPINNER_FRAMES = GLYPHS["spinner_frames"]
_SPINNER_PERIOD = 0.12


def _spinner_frame(elapsed: float) -> str:
    return _SPINNER_FRAMES[int(elapsed / _SPINNER_PERIOD) % len(_SPINNER_FRAMES)]


def _execution_row(label: str, elapsed: float) -> list[tuple[str, str]]:
    frame = _spinner_frame(elapsed)
    sep = LABEL_SEP
    # Capitalize the leading word (working → Working) without touching the rest.
    label = label[:1].upper() + label[1:]
    text = f"{label}{sep}{format_turn_duration(elapsed)}{sep}{messages.text('live.exec.stop_hint')}"
    # The turning glyph stays a dim anchor; a soft light sweeps the text beside
    # it, the same shimmer the read-only batch tally uses.
    return [
        ("class:toolbar.spinner", f"{frame} "),
        *_shimmer_fragments(text, elapsed),
    ]


# Read-batch tally shimmer: a soft light drifts left→right across the tally line
# to signal "reads in progress". Brightness is a continuous RGB interpolation
# between a dim base and a light peak, with a wide raised-cosine falloff — a
# gentle glow, not a hard bright point. The whole line stays readable at base.
# Both endpoints come from PALETTE, same as the pulse below.
_SHIMMER_SPEED = 9.0  # band travel, characters per second (float center = sub-char drift)
_SHIMMER_WIDTH = 8.0  # glow half-width in chars; larger = softer, wider falloff
_SHIMMER_TAIL = 14  # dwell past the right edge before the glow loops back
_SHIMMER_BASE_RGB = tuple(Color.parse(PALETTE["shimmer_base"]).get_truecolor())  # dim readable base
_SHIMMER_PEAK_RGB = tuple(Color.parse(PALETTE["shimmer_peak"]).get_truecolor())  # soft warm light at the glow center


def _shimmer_fragments(text: str, elapsed: float) -> list[tuple[str, str]]:
    if not text:
        return []
    center = (elapsed * _SHIMMER_SPEED) % (len(text) + _SHIMMER_TAIL)
    frags: list[tuple[str, str]] = []
    for index, char in enumerate(text):
        distance = abs(index - center)
        # Raised-cosine bell: 1 at the center, easing smoothly to 0 at ±width.
        intensity = 0.5 * (1.0 + math.cos(math.pi * distance / _SHIMMER_WIDTH)) if distance < _SHIMMER_WIDTH else 0.0
        r, g, b = (
            round(base + intensity * (peak - base))
            for base, peak in zip(_SHIMMER_BASE_RGB, _SHIMMER_PEAK_RGB, strict=True)
        )
        frags.append((f"fg:#{r:02x}{g:02x}{b:02x}", char))
    return frags


# Live command bullet: a ● that pulses (fades dim↔bright) while a command runs,
# signaling "in progress" before the transcript commits a green/red bullet on
# completion. A sine over time gives a smooth breathing glow in the tool hue.
# The crest is the theme's tool color and the trough a dimmed copy of it, so the
# pulse tracks PALETTE["tool"] instead of drifting from a hardcoded literal.
_PULSE_PERIOD = 1.1  # seconds per full dim→bright→dim breath
_PULSE_DIM = 0.45  # trough brightness as a fraction of the crest
_PULSE_PEAK_RGB = tuple(Color.parse(PALETTE["tool"]).get_truecolor())  # crest = tool hue
_PULSE_BASE_RGB = tuple(round(channel * _PULSE_DIM) for channel in _PULSE_PEAK_RGB)  # dimmed trough


def _pulse_bullet_fragment(elapsed: float) -> tuple[str, str]:
    intensity = 0.5 * (1.0 - math.cos(2.0 * math.pi * elapsed / _PULSE_PERIOD))
    r, g, b = (
        round(base + intensity * (peak - base)) for base, peak in zip(_PULSE_BASE_RGB, _PULSE_PEAK_RGB, strict=True)
    )
    return (f"fg:#{r:02x}{g:02x}{b:02x}", GLYPHS["response_prefix"])
