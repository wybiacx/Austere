"""Instance-scoped extended keyboard framing for prompt_toolkit.

The library has no ShiftEnter key. VT and native Windows input retain a
separate marker without putting protocol bytes into text/paste data. Private
dependency hooks stay here; the existing input instance owns reading, paste
recognition and ordinary VT parser state.
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from typing import Any

from prompt_toolkit.input import Input
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.mouse_events import MouseButton, MouseEventType

from austere.tui.controls.input_keyboard import ShiftEnter, decode_keyboard
from austere.tui.keys import SHIFT_ENTER_SEQUENCES


class NativeShiftEnter(ShiftEnter):
    """Keep the modifier without putting synthetic escape codes into paste data."""


def is_shift_enter(key: KeyPress) -> bool:
    return key.key == Keys.ControlM and (key.data in SHIFT_ENTER_SEQUENCES or isinstance(key, ShiftEnter))


@contextmanager
def _replace_method(owner: Any, name: str, replacement: Any) -> Iterator[None]:
    # Restore the instance shape too: a bound class method must not become a
    # permanent instance override after a pause, cancellation or failed run.
    missing = object()
    previous = vars(owner).get(name, missing)
    setattr(owner, name, replacement)
    try:
        yield
    finally:
        if previous is missing:
            delattr(owner, name)
        else:
            setattr(owner, name, previous)


@contextmanager
def compatible_input(input: Input, response: Callable[[str, int | None], None] | None = None) -> Iterator[None]:
    reader = getattr(input, "console_input_reader", None)
    parser = getattr(input, "vt100_parser", None)
    if reader is not None:
        parser = getattr(reader, "_vt100_parser", None)

    if isinstance(parser, Vt100Parser):
        original_match = parser._get_match

        def match(prefix):
            # Both sequences fit the existing parser's prefix handling. Its
            # bracketed-paste bypass and flush timer remain authoritative.
            if prefix in SHIFT_ENTER_SEQUENCES:
                return Keys.ControlM
            return original_match(prefix)

        original_handler = parser._call_handler

        def handler(key, data):
            if key == Keys.ControlM and data in SHIFT_ENTER_SEQUENCES:
                parser.feed_key_callback(ShiftEnter(Keys.ControlM, "\r"))
            else:
                original_handler(key, data)

        adapter = _PacketInput(parser, response)
        with ExitStack() as stack:
            stack.enter_context(_replace_method(parser, "_get_match", match))
            stack.enter_context(_replace_method(parser, "_call_handler", handler))
            stack.enter_context(_replace_method(parser, "feed", adapter.feed))
            stack.enter_context(_replace_method(parser, "flush", adapter.flush))
            stack.enter_context(_win32_vt_input(input, reader, adapter))
            try:
                yield
            finally:
                adapter.close()
    elif reader is not None and hasattr(reader, "_event_to_key_presses"):
        original_convert = reader._event_to_key_presses

        def convert(event):
            modifiers = event.ControlKeyState
            ctrl_alt = (
                reader.LEFT_CTRL_PRESSED
                | reader.RIGHT_CTRL_PRESSED
                | reader.LEFT_ALT_PRESSED
                | reader.RIGHT_ALT_PRESSED
            )
            if (
                event.KeyDown
                and event.VirtualKeyCode == 0x0D
                and modifiers & reader.SHIFT_PRESSED
                and not modifiers & ctrl_alt
            ):
                return [NativeShiftEnter(Keys.ControlM, "\r")]
            return original_convert(event)

        with _replace_method(reader, "_event_to_key_presses", convert):
            yield
    else:
        yield


class _Win32ConsoleMode:
    def __init__(self, handle):
        from ctypes import POINTER, WinDLL
        from ctypes.wintypes import BOOL, DWORD, HANDLE

        self.handle = handle
        self.kernel = WinDLL("kernel32", use_last_error=True)
        self.kernel.GetConsoleMode.argtypes = [HANDLE, POINTER(DWORD)]
        self.kernel.GetConsoleMode.restype = BOOL
        self.kernel.SetConsoleMode.argtypes = [HANDLE, DWORD]
        self.kernel.SetConsoleMode.restype = BOOL

    def get(self) -> int:
        from ctypes import WinError, byref, get_last_error
        from ctypes.wintypes import DWORD

        value = DWORD()
        if not self.kernel.GetConsoleMode(self.handle, byref(value)):
            raise WinError(get_last_error())
        return value.value

    def set(self, value: int) -> None:
        from ctypes import WinError, get_last_error

        if not self.kernel.SetConsoleMode(self.handle, value):
            raise WinError(get_last_error())


@contextmanager
def _win32_vt_input(input: Input, reader: Any, adapter: _PacketInput) -> Iterator[None]:
    if sys.platform != "win32" or reader is None:
        yield
        return

    from ctypes.wintypes import DWORD

    from prompt_toolkit.input.win32 import (
        ENABLE_VIRTUAL_TERMINAL_INPUT,
        ConsoleInputReader,
        Vt100ConsoleInputReader,
        Win32Input,
    )

    if not isinstance(reader, Vt100ConsoleInputReader):
        yield
        return

    original_get_keys = reader._get_keys
    ctrl_alt = (
        ConsoleInputReader.LEFT_CTRL_PRESSED
        | ConsoleInputReader.RIGHT_CTRL_PRESSED
        | ConsoleInputReader.LEFT_ALT_PRESSED
        | ConsoleInputReader.RIGHT_ALT_PRESSED
    )

    # Reuse the library's stateless conversion tables without opening CONIN$
    # or constructing a second reader. Its read()/paste heuristics are not used.
    native = SimpleNamespace(
        **{
            name: getattr(ConsoleInputReader, name)
            for name in (
                "mappings",
                "keycodes",
                "LEFT_CTRL_PRESSED",
                "RIGHT_CTRL_PRESSED",
                "LEFT_ALT_PRESSED",
                "RIGHT_ALT_PRESSED",
                "SHIFT_PRESSED",
            )
        }
    )
    native_active = False

    @contextmanager
    def raw_mode():
        nonlocal native_active
        with original_raw_mode():
            mode = _Win32ConsoleMode(reader.handle)
            previous = mode.get()
            was_active = native_active
            try:
                # Console VT conversion can erase Shift before ReadConsoleInputW.
                mode.set(previous & ~ENABLE_VIRTUAL_TERMINAL_INPUT)
                if mode.get() & ENABLE_VIRTUAL_TERMINAL_INPUT:
                    raise OSError("Windows console did not disable VT input conversion")
                native_active = True
                yield
            finally:
                native_active = was_active
                mode.set(previous)

    def emit(keys):
        if keys:
            adapter.flush()
            for key in keys:
                adapter.parser.feed_key_callback(ConsoleInputReader._insert_key_data(native, key))

    def get_keys(read, input_records):
        for index in range(read.value):
            record = input_records[index]
            if record.EventType == 0x0001:
                event = record.Event.KeyEvent
                if (
                    event.KeyDown
                    and event.VirtualKeyCode == 0x0D
                    and event.uChar.UnicodeChar == "\r"
                    and event.ControlKeyState & ConsoleInputReader.SHIFT_PRESSED
                    and not event.ControlKeyState & ctrl_alt
                    and not adapter.parser._in_bracketed_paste
                ):
                    # read() feeds each yielded character before resuming this
                    # generator, so pending input and paste state stay in order.
                    adapter.flush()
                    adapter.parser.feed_key_callback(NativeShiftEnter(Keys.ControlM, "\r"))
                    continue
                if native_active and event.KeyDown and not adapter.parser._in_bracketed_paste:
                    char = event.uChar.UnicodeChar
                    modifiers = event.ControlKeyState
                    if event.VirtualKeyCode and (
                        (char == "\x00" and event.VirtualKeyCode in native.keycodes)
                        or (event.VirtualKeyCode == 9 and modifiers & native.SHIFT_PRESSED)
                    ):
                        keys = ConsoleInputReader._event_to_key_presses(native, event)
                        ctrl = modifiers & (native.LEFT_CTRL_PRESSED | native.RIGHT_CTRL_PRESSED)
                        if 112 <= event.VirtualKeyCode <= 123:
                            # PTK's VT model names Shift+F1..F12 as F13..F24;
                            # its native converter otherwise drops F-key modifiers.
                            number = event.VirtualKeyCode - 111
                            if modifiers & native.SHIFT_PRESSED:
                                number += 12
                            keys[-1].key = Keys(f"{'c-' if ctrl else ''}f{number}")
                        elif event.VirtualKeyCode == 46 and ctrl and modifiers & native.SHIFT_PRESSED:
                            # PTK's native Ctrl+Shift table omits Delete.
                            keys[-1].key = Keys.ControlShiftDelete
                        emit(keys)
                        continue
                    if char != "\x00":
                        # Text/VT packets must still cross the parser: direct
                        # callbacks would leak replies and paste delimiters.
                        # AltGr uses right Alt and must not become a Meta key.
                        if (
                            event.VirtualKeyCode
                            and modifiers & native.LEFT_ALT_PRESSED
                            and not modifiers & native.RIGHT_ALT_PRESSED
                        ):
                            yield "\x1b"
                        yield char
                        continue
            elif native_active and record.EventType == 0x0002 and not adapter.parser._in_bracketed_paste:
                keys = ConsoleInputReader._handle_mouse(native, record.Event.MouseEvent)
                fields = keys[0].data.split(";")
                if fields[:2] == [MouseButton.NONE.value, MouseEventType.MOUSE_UP.value]:
                    # Win32 reports buttons still held, not which one was
                    # released. This is an unknown release, not a no-button move.
                    fields[0] = MouseButton.UNKNOWN.value
                    keys[0].data = ";".join(fields)
                emit(keys)
                continue
            yield from original_get_keys(DWORD(1), (record,))

    with ExitStack() as stack:
        if isinstance(input, Win32Input):
            original_raw_mode = input.raw_mode
            stack.enter_context(_replace_method(input, "raw_mode", raw_mode))
        stack.enter_context(_replace_method(reader, "_get_keys", get_keys))
        yield


_RESPONSE = re.compile(r"\x1b\[\?([0-9;]*)([uc])\Z")


class _PacketInput:
    """Frame CSI packets before the existing parser, using its paste state.

    No second reader or global parser table is involved. Ordinary VT packets
    are delegated intact. A response prefix is quarantined across the library's
    short Escape timeout; even an expired response cannot spill into the draft.
    """

    def __init__(self, parser: Vt100Parser, response):
        self.parser = parser
        self.response = response
        self.original_feed = parser.feed
        self.original_flush = parser.flush
        self.pending = ""
        self.started = 0.0
        self.discarding = False

    def feed(self, data: str) -> None:
        if self.pending.startswith("\x1b[?") and time.monotonic() - self.started >= 0.25:
            self.pending = ""
            self.discarding = True
        for index, char in enumerate(data):
            if self.parser._in_bracketed_paste:
                self.original_feed(data[index:])
                return
            if self.discarding:
                if "@" <= char <= "~":
                    self.discarding = False
                elif char == "\x1b":
                    self.discarding = False
                    self.pending = char
                    self.started = time.monotonic()
                continue
            if not self.pending:
                if char == "\x1b":
                    self.pending = char
                    self.started = time.monotonic()
                else:
                    self.original_feed(char)
                continue
            if self.pending == "\x1b":
                if char == "[":
                    self.pending += char
                    continue
                self.original_feed(self.pending)
                self.pending = ""
                self.feed(char)
                continue
            if char == "\x1b":
                self.flush()
                # Incomplete protocol response: abandon it on a new packet.
                self.pending = char
                self.started = time.monotonic()
                continue
            self.pending += char
            if len(self.pending) > 128:
                self.pending = ""
                self.discarding = not ("@" <= char <= "~")
            elif "@" <= char <= "~":
                sequence, self.pending = self.pending, ""
                response = _RESPONSE.fullmatch(sequence)
                if sequence.startswith("\x1b[?"):
                    self.original_flush()
                    if response and self.response is not None:
                        value, kind = response.groups()
                        self.response(kind, int(value) if kind == "u" and value.isdecimal() else None)
                    continue
                keys = decode_keyboard(sequence)
                if keys is None:
                    self.original_feed(sequence)
                else:
                    self.original_flush()
                    for key in keys:
                        self.parser.feed_key_callback(key)

    def flush(self) -> None:
        if self.pending.startswith("\x1b[?"):
            if time.monotonic() - self.started >= 0.25:
                self.pending = ""
                self.discarding = True
        else:
            pending, self.pending = self.pending, ""
            self.original_feed(pending)
        self.original_flush()

    def close(self) -> None:
        # Preserve ordinary partial VT input across reinstallation. Protocol
        # replies are private to this session and must never become typeahead.
        if not self.pending.startswith("\x1b[?"):
            self.original_feed(self.pending)
        self.pending = ""
