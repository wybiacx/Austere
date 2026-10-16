"""Exercise the actual Win32 reader, with only the console system calls replaced."""

import asyncio
import sys
from types import SimpleNamespace

import pytest
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys

from austere.tui.controls.input_compat import NativeShiftEnter, compatible_input, is_shift_enter
from austere.tui.keys import SHIFT_ENTER_SEQUENCES

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires prompt_toolkit Win32 reader")


def _key_record(character, virtual_key=0, modifiers=0, *, key_down=True, event_type=1, repeat_count=1):
    from prompt_toolkit.win32_types import INPUT_RECORD

    record = INPUT_RECORD()
    record.EventType = event_type
    event = record.Event.KeyEvent
    event.KeyDown = key_down
    event.RepeatCount = repeat_count
    event.VirtualKeyCode = virtual_key
    event.uChar.UnicodeChar = character
    event.ControlKeyState = modifiers
    return record


def _console_reader(monkeypatch, *, vt=False, records=(), batches=None):
    from prompt_toolkit.input import win32
    from prompt_toolkit.input.vt100_parser import Vt100Parser
    from prompt_toolkit.win32_types import INPUT_RECORD

    record_batches = iter(batches) if batches is not None else None

    reader_type = win32.Vt100ConsoleInputReader if vt else win32.ConsoleInputReader
    reader = reader_type.__new__(reader_type)
    reader.handle = object()
    reader._fdcon = None
    reader.recognize_paste = True
    if vt:
        reader._buffer = []
        reader._vt100_parser = Vt100Parser(lambda key: reader._buffer.append(key))

    def read_console(handle, input_records, max_count, count):
        batch = next(record_batches, ()) if record_batches is not None else records
        count.contents.value = len(batch)
        for index, record in enumerate(batch):
            input_records.contents[index] = record if isinstance(record, INPUT_RECORD) else _key_record(*record)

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


@pytest.mark.parametrize("modifiers", [0x10, 0x30, 0x50, 0x90, 0xF0, 0x110])
@pytest.mark.parametrize("repeat_count", [1, 3])
def test_real_windows_vt_reader_retains_raw_shift_enter(monkeypatch, modifiers, repeat_count):
    record = _key_record("\r", 0x0D, modifiers, repeat_count=repeat_count)
    reader = _console_reader(monkeypatch, vt=True, records=[record])
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + reader.flush_keys()
    assert len(keys) == 1 and isinstance(keys[0], NativeShiftEnter)
    assert is_shift_enter(keys[0])
    assert keys[0].data == "\r"


@pytest.mark.parametrize("sequence", SHIFT_ENTER_SEQUENCES)
def test_real_windows_vt_reader(monkeypatch, sequence):
    reader = _console_reader(monkeypatch, vt=True, records=[(c, 0, 0) for c in sequence])
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + reader.flush_keys()
    assert keys == [KeyPress(Keys.ControlM, "\r")]
    assert is_shift_enter(keys[0])


@pytest.mark.parametrize(
    "character,virtual_key,modifiers,key_down,event_type",
    [
        ("\r", 0x0D, 0, True, 1),
        ("\r", 0x0D, 0x11, True, 1),
        ("\r", 0x0D, 0x12, True, 1),
        ("\r", 0x0D, 0x14, True, 1),
        ("\r", 0x0D, 0x18, True, 1),
        ("\n", 0x4A, 0x08, True, 1),
        ("\n", 0x0D, 0x10, True, 1),
        ("\r", 0, 0x10, True, 1),
        ("a", 0x41, 0x10, True, 1),
        ("x", 0x0D, 0x10, True, 1),
        ("\x00", 0x0D, 0x10, True, 1),
        ("\r", 0x0D, 0x10, False, 1),
        ("\r", 0x0D, 0x10, True, 0),
        ("\r", 0x0D, 0x10, True, 2),
    ],
)
def test_real_windows_vt_reader_delegates_other_events(
    monkeypatch, character, virtual_key, modifiers, key_down, event_type
):
    record = _key_record(character, virtual_key, modifiers, key_down=key_down, event_type=event_type)
    reader = _console_reader(monkeypatch, vt=True, records=[record])
    baseline = list(reader.read()) + reader.flush_keys()
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + reader.flush_keys()
    assert keys == baseline
    assert not any(is_shift_enter(key) for key in keys)


@pytest.mark.parametrize("split", range(5))
def test_real_windows_vt_reader_preserves_raw_key_order(monkeypatch, split):
    records = [("A", 0x41, 0), ("\r", 0x0D, 0x10), ("B", 0x42, 0), ("\r", 0x0D, 0)]
    reader = _console_reader(monkeypatch, vt=True, batches=[records[:split], records[split:]])
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + list(reader.read()) + reader.flush_keys()
    assert keys == [KeyPress("A"), KeyPress(Keys.ControlM, "\r"), KeyPress("B"), KeyPress(Keys.ControlM, "\r")]
    assert [is_shift_enter(key) for key in keys] == [False, True, False, False]


@pytest.mark.parametrize("split", range(len("\x1b[200~a\rb\x1b[201~\r") + 1))
def test_real_windows_vt_reader_keeps_raw_shift_enter_in_paste(monkeypatch, split):
    records = [(c, 0x0D, 0x10) if c == "\r" else (c, 0, 0) for c in "\x1b[200~a\rb\x1b[201~\r"]
    reader = _console_reader(monkeypatch, vt=True, batches=[records[:split], records[split:]])
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + list(reader.read()) + reader.flush_keys()
    assert keys == [KeyPress(Keys.BracketedPaste, "a\rb"), KeyPress(Keys.ControlM, "\r")]
    assert not is_shift_enter(keys[0]) and is_shift_enter(keys[1])


@pytest.mark.parametrize("prefix", ["\x1b", "\x1b[", "\x1b[1"])
def test_real_windows_vt_reader_flushes_pending_input_before_raw_shift_enter(monkeypatch, prefix):
    from prompt_toolkit.input.vt100_parser import Vt100Parser

    expected = []
    Vt100Parser(expected.append).feed_and_flush(prefix)
    reader = _console_reader(
        monkeypatch,
        vt=True,
        batches=[[(c, 0, 0) for c in prefix], [("\r", 0x0D, 0x10), ("b", 0x42, 0)]],
    )
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + list(reader.read()) + reader.flush_keys()
    assert keys == [*expected, KeyPress(Keys.ControlM, "\r"), KeyPress("b")]
    assert is_shift_enter(keys[-2])


@pytest.mark.parametrize("expired", [False, True])
def test_real_windows_vt_reader_keeps_responses_private_around_raw_shift_enter(monkeypatch, expired):
    clock = [0.0]
    monkeypatch.setattr("austere.tui.controls.input_compat.time.monotonic", lambda: clock[0])
    reader = _console_reader(
        monkeypatch,
        vt=True,
        batches=[[(c, 0, 0) for c in "\x1b[?1"], [("\r", 0x0D, 0x10)], [(c, 0, 0) for c in "uok"]],
    )
    responses = []
    with compatible_input(SimpleNamespace(console_input_reader=reader), lambda *args: responses.append(args)):
        assert list(reader.read()) == []
        clock[0] = 1.0 if expired else 0.1
        keys = list(reader.read()) + reader.flush_keys() + list(reader.read()) + reader.flush_keys()
    assert keys == [KeyPress(Keys.ControlM, "\r"), KeyPress("o"), KeyPress("k")]
    assert is_shift_enter(keys[0])
    assert responses == ([] if expired else [("u", 1)])


@pytest.mark.parametrize("failure", [None, RuntimeError, asyncio.CancelledError])
@pytest.mark.parametrize("instance_override", [False, True])
def test_real_windows_vt_reader_restores_hooks(monkeypatch, failure, instance_override):
    reader = _console_reader(monkeypatch, vt=True, records=[("\r", 0x0D, 0x10)])
    if instance_override:
        reader._get_keys = reader._get_keys
    original = reader._get_keys
    reader_attrs = set(vars(reader))
    parser_attrs = set(vars(reader._vt100_parser))
    input = SimpleNamespace(console_input_reader=reader)
    try:
        with compatible_input(input):
            outer = reader._get_keys
            assert outer != original
            with compatible_input(input):
                keys = list(reader.read()) + reader.flush_keys()
                assert len(keys) == 1 and is_shift_enter(keys[0])
            assert reader._get_keys is outer
            if failure:
                raise failure()
    except (RuntimeError, asyncio.CancelledError):
        assert failure is not None
    assert reader._get_keys == original
    assert set(vars(reader)) == reader_attrs
    assert set(vars(reader._vt100_parser)) == parser_attrs
    assert not any(is_shift_enter(key) for key in [*reader.read(), *reader.flush_keys()])
    with compatible_input(input):
        keys = list(reader.read()) + reader.flush_keys()
    assert len(keys) == 1 and is_shift_enter(keys[0])


def test_real_windows_vt_reader_hook_is_instance_local(monkeypatch):
    reader = _console_reader(monkeypatch, vt=True, records=[("\r", 0x0D, 0x10)])
    other = _console_reader(monkeypatch, vt=True, records=[("\r", 0x0D, 0x10)])
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = list(reader.read()) + reader.flush_keys()
        other_keys = list(other.read()) + other.flush_keys()
    assert len(keys) == len(other_keys) == 1
    assert is_shift_enter(keys[0]) and not is_shift_enter(other_keys[0])


@pytest.mark.asyncio
async def test_real_windows_vt_reader_shift_enter_edits_before_enter_submits(monkeypatch):
    from prompt_toolkit.application.current import set_app

    from tests.helpers.tui_input_app import _controller

    controller = _controller()
    controller._buffer.text = "draft"
    controller._buffer.cursor_position = 5
    reader = _console_reader(monkeypatch, vt=True, batches=[[("\r", 0x0D, 0x10)], [("\r", 0x0D, 0)]])
    with set_app(controller._app), compatible_input(SimpleNamespace(console_input_reader=reader)):
        for key in [*reader.read(), *reader.flush_keys()]:
            controller._app.key_processor.feed(key)
        controller._app.key_processor.process_keys()
        assert controller._buffer.text == "draft\n"
        assert controller.pending() == []
        for key in [*reader.read(), *reader.flush_keys()]:
            controller._app.key_processor.feed(key)
        controller._app.key_processor.process_keys()
    submission = await asyncio.wait_for(controller.next_submission(), 2)
    assert submission.text == "draft\n"
    assert controller._buffer.text == ""
