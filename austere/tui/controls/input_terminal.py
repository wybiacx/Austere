"""Application-local keyboard negotiation tied to the alternate-screen lifetime."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

from prompt_toolkit.application import Application
from prompt_toolkit.input.vt100_parser import Vt100Parser

from austere.tui.controls.input_compat import _replace_method, compatible_input

QUERY = "\x1b[?u\x1b[c"
PUSH = "\x1b[>1u"
POP = "\x1b[<u"
PROBE_TIMEOUT = 0.25


class KeyboardProtocol:
    """One outstanding query batch; DA1 is its ordered response barrier.

    Both query batches use the normal Application input callback. No startup
    await, terminal-name allowlist, passthrough or modifyOtherKeys side effect.
    """

    def __init__(self, output):
        self.output = output
        self.phase = "idle"
        self.flags: int | None = None
        self.pushed = False
        self.in_alternate_screen = False
        self.timer: asyncio.TimerHandle | None = None
        self.generation = 0

    def _write(self, data: str) -> None:
        self.output.write_raw(data)
        self.output.flush()

    def enter(self) -> None:
        if self.in_alternate_screen:
            return
        self.in_alternate_screen = True
        self.generation += 1
        self.phase = "probe"
        self.flags = None
        self.timer = asyncio.get_running_loop().call_later(PROBE_TIMEOUT, self._timeout, self.generation)
        self._write(QUERY)

    def response(self, kind: str, flags: int | None) -> None:
        if not self.in_alternate_screen or self.phase not in ("probe", "verify"):
            return
        if kind == "u":
            if flags is not None:
                self.flags = flags
            return
        if kind != "c":
            return
        if self.phase == "probe" and self.flags is not None:
            self.phase = "verify"
            self.flags = None
            # Own the push once PTK accepts it into its output buffer. If
            # flushing fails, a later flush still sends push before our pop.
            # If write_raw itself fails, do not pop somebody else's state.
            self.output.write_raw(PUSH + QUERY)
            self.pushed = True
            self.output.flush()
        elif self.phase == "verify" and self.flags == 1:
            self.phase = "active"
            self._cancel_timer()
        else:
            self._fallback()

    def _cancel_timer(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def _timeout(self, generation: int) -> None:
        if generation == self.generation and self.phase in ("probe", "verify"):
            self._fallback()

    def _restore(self) -> None:
        if self.pushed:
            self.pushed = False
            self._write(POP)

    def _fallback(self) -> None:
        self._cancel_timer()
        self.phase = "fallback"
        self._restore()

    def leave(self) -> None:
        self._cancel_timer()
        self.generation += 1
        self.phase = "idle"
        try:
            if self.in_alternate_screen:
                self._restore()
        finally:
            self.in_alternate_screen = False


def _can_negotiate(app: Application) -> bool:
    reader = getattr(app.input, "console_input_reader", None)
    parser = getattr(reader, "_vt100_parser", None) if reader else getattr(app.input, "vt100_parser", None)
    if not isinstance(parser, Vt100Parser) or os.environ.get("TERM") == "dumb":
        return False
    try:
        return os.isatty(app.input.fileno()) and os.isatty(app.output.fileno())
    except (OSError, ValueError, NotImplementedError, AttributeError):
        return False


@contextmanager
def terminal_input(app: Application) -> Iterator[None]:
    """Install private hooks on these instances only, restoring their shape."""
    protocol = KeyboardProtocol(app.output)
    with ExitStack() as stack:
        stack.enter_context(compatible_input(app.input, protocol.response))
        if _can_negotiate(app):
            original_enter = app.output.enter_alternate_screen
            original_leave = app.output.quit_alternate_screen

            def enter():
                original_enter()
                protocol.enter()

            def leave():
                try:
                    protocol.leave()
                finally:
                    original_leave()

            stack.enter_context(_replace_method(app.output, "enter_alternate_screen", enter))
            stack.enter_context(_replace_method(app.output, "quit_alternate_screen", leave))
        try:
            yield
        finally:
            # PTK's first redraw precedes its run-finally block. In that failure
            # path it never resets the renderer, so finish teardown here while
            # the alternate-screen hooks are still installed.
            try:
                if protocol.in_alternate_screen:
                    app.renderer.reset()
            finally:
                protocol.leave()
