"""Startup theme selection from `COLORFGBG`, with a dark fallback (D61)."""

from __future__ import annotations

import os
from collections.abc import Mapping

from austere.tui.theme import DEFAULT_THEME, PALETTES

THEME_MODES = ("auto", *PALETTES)


def parse_colorfgbg(value: str | None) -> str | None:
    """Theme implied by `COLORFGBG` ("fg;bg" or "fg;default;bg"), if any."""
    if not value:
        return None
    background = value.rsplit(";", 1)[-1].strip()
    if not background.isdigit():
        return None
    try:
        index = int(background)
    except ValueError:
        return None
    # Normal colors other than white, plus bright black, imply dark grounds.
    # White and the remaining bright colors imply light grounds.
    if index <= 6 or index == 8:
        return "dark"
    if index == 7 or 9 <= index <= 15:
        return "light"
    return None


def detect_theme(env: Mapping[str, str] | None = None) -> str:
    """Read `COLORFGBG` once at startup; use dark when it cannot be interpreted."""
    env = os.environ if env is None else env
    return parse_colorfgbg(env.get("COLORFGBG")) or DEFAULT_THEME


def resolve_theme(mode: str) -> str:
    """Map a configured mode (`auto`, `dark`, `light`) to a concrete theme."""
    if mode in PALETTES:
        return mode
    if mode == "auto":
        return detect_theme()
    raise ValueError(f"unknown theme mode {mode!r}; expected one of {', '.join(THEME_MODES)}")
