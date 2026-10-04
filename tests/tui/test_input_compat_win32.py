"""Exercise the actual Win32 reader, with only the console system calls replaced."""

import sys
from types import SimpleNamespace

import pytest
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys

from austere.tui.controls.input_compat import NativeShiftEnter, compatible_input, is_shift_enter
from austere.tui.keys import SHIFT_ENTER_SEQUENCES

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires prompt_toolkit Win32 reader")


def _console_reader(monkeypatch, *, vt=False, records=()):
    from prompt_toolkit.input import win32
    from prompt_toolkit.input.vt100_parser import Vt100Parser

    reader_type = win32.Vt100ConsoleInputReader if vt else win32.ConsoleInputReader
    reader = reader_type.__new__(reader_type)
    reader.handle = object()
    reader._fdcon = None
    reader.recognize_paste = True
    if vt:
        reader._buffer = []
        reader._vt100_parser = Vt100Parser(lambda key: reader._buffer.append(key))

    def read_console(handle, input_records, max_count, count):
        count.contents.value = len(records)
        for index, (character, virtual_key, modifiers) in enumerate(records):
            record = input_records.contents[index]
            record.EventType = 0x0001  # KEY_EVENT
            event = record.Event.KeyEvent
            event.KeyDown = True
            event.RepeatCount = 1
            event.VirtualKeyCode = virtual_key
            event.uChar.UnicodeChar = character
            event.ControlKeyState = modifiers

    monkeypatch.setattr(win32, "wait_for_handles", lambda *args, **kwargs: True)
    monkeypatch.setattr(win32, "windll", SimpleNamespace(kernel32=SimpleNamespace(ReadConsoleInputW=read_console)))
    return reader


@pytest.mark.parametrize("modifiers", [0, 0x10, 0x90, 0x11, 0x12, 0x14, 0x18])
@pytest.mark.parametrize("character", ["\r", "\n"])
def test_real_native_reader_retains_shift_and_delegates_other_modifiers(monkeypatch, modifiers, character):
    reader = _console_reader(monkeypatch, records=[(character, 0x0D, modifiers)])
    baseline = list(reader.read())
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read())
    if modifiers in (0x10, 0x90):
        assert len(keys) == 1 and isinstance(keys[0], NativeShiftEnter)
        assert is_shift_enter(keys[0])
        assert keys[0].data == "\r"
    else:
        assert keys == baseline
        assert not any(is_shift_enter(key) for key in keys)
    assert list(reader.read()) == baseline


def test_real_native_reader_paste_batch_contains_no_synthetic_escape(monkeypatch):
    reader = _console_reader(monkeypatch, records=[("a", 0x41, 0), ("\r", 0x0D, 0x10)])
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read())
    assert keys == [KeyPress(Keys.BracketedPaste, "a\r")]


@pytest.mark.parametrize("sequence", SHIFT_ENTER_SEQUENCES)
def test_real_windows_vt_reader(monkeypatch, sequence):
    reader = _console_reader(monkeypatch, vt=True, records=[(c, 0, 0) for c in sequence])
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + reader.flush_keys()
    assert keys == [KeyPress(Keys.ControlM, "\r")]
    assert is_shift_enter(keys[0])
