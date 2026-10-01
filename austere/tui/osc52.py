"""Bounded, write-only OSC 52 requests and terminal-multiplexer framing."""

from __future__ import annotations

import base64
import os
from collections.abc import Mapping
from typing import Literal

_TEXT_LIMIT = 64 * 1024
_SEQUENCE_LIMIT = 128 * 1024
_SCREEN_CHUNK = 252


class Osc52Error(ValueError):
    def __init__(self, reason: Literal["disabled", "configuration", "too_large"]):
        super().__init__(reason)
        self.reason = reason


def is_ssh_session(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return any(env.get(key) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"))


def resolve_route(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Return multiplexers from the application outward, never guess nesting order."""
    env = os.environ if env is None else env
    mode = env.get("AUSTERE_OSC52", "auto").strip()
    if mode == "off":
        raise Osc52Error("disabled")
    if mode == "direct":
        return ()
    if mode != "auto":
        route = tuple(part.strip() for part in mode.split(","))
        if not all(part in ("tmux", "screen") for part in route):
            raise Osc52Error("configuration")
        return route
    term = env.get("TERM", "")
    tmux = bool(env.get("TMUX")) or term.startswith("tmux")
    screen = bool(env.get("STY"))
    if tmux and screen:
        raise Osc52Error("configuration")
    if tmux:
        return ("tmux",)
    if screen or term.startswith("screen"):
        return ("screen",)
    return ()


def _screen_wrap(sequence: str) -> str:
    chunks = []
    start = 0
    while start < len(sequence):
        end = min(start + _SCREEN_CHUNK, len(sequence))
        terminator = sequence.find("\x1b\\", start, end)
        if terminator != -1:
            # Split nested ST across DCS frames so this screen cannot consume it.
            end = terminator + 1
        chunks.append("\x1bP" + sequence[start:end] + "\x1b\\")
        start = end
    return "".join(chunks)


def build_sequence(text: str, route: tuple[str, ...]) -> str:
    if not text:
        return ""
    if len(text) > _TEXT_LIMIT:
        raise Osc52Error("too_large")
    data = text.encode("utf-8")
    if len(data) > _TEXT_LIMIT:
        raise Osc52Error("too_large")
    sequence = "\x1b]52;c;" + base64.b64encode(data).decode("ascii") + "\x07"
    for layer in reversed(route):
        if layer == "tmux":
            sequence = "\x1bPtmux;" + sequence.replace("\x1b", "\x1b\x1b") + "\x1b\\"
        elif layer == "screen":
            sequence = _screen_wrap(sequence)
        else:
            raise Osc52Error("configuration")
        if len(sequence) > _SEQUENCE_LIMIT:
            raise Osc52Error("too_large")
    return sequence
