"""Exercise the actual Win32 reader, with only the console system calls replaced."""

import asyncio
import sys
from contextlib import contextmanager, nullcontext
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


def _mode_input(monkeypatch, reader, initial=0x3F7):
    from prompt_toolkit.input.win32 import Win32Input

    input = Win32Input.__new__(Win32Input)
    input.console_input_reader = reader
    mode = [initial]

    @contextmanager
    def raw_mode():
        previous = mode[0]
        mode[0] = (previous & ~7) | 0x200
        try:
            yield
        finally:
            mode[0] = previous

    @contextmanager
    def cooked_mode():
        previous = mode[0]
        mode[0] |= 7
        try:
            yield
        finally:
            mode[0] = previous

    input.raw_mode = raw_mode
    input.cooked_mode = cooked_mode
    console = SimpleNamespace(get=lambda: mode[0], set=lambda value: mode.__setitem__(0, value))
    monkeypatch.setattr("austere.tui.controls.input_compat._Win32ConsoleMode", lambda handle: console)
    return input, mode


@pytest.mark.parametrize("initial", [0x1F7, 0x3F7])
@pytest.mark.parametrize("failure", [None, RuntimeError, asyncio.CancelledError])
def test_windows_raw_mode_retains_events_and_restores_modes(monkeypatch, initial, failure):
    reader = _console_reader(monkeypatch, vt=True)
    input, mode = _mode_input(monkeypatch, reader, initial)
    original_raw = input.raw_mode
    original_keys = reader._get_keys
    try:
        with compatible_input(input):
            for _ in range(2):
                with input.raw_mode():
                    assert mode[0] == (initial & ~0x207)
                    with input.cooked_mode():
                        assert mode[0] & 7 == 7
                    assert mode[0] == (initial & ~0x207)
                    with compatible_input(input), input.raw_mode():
                        assert mode[0] == (initial & ~0x207)
                    assert mode[0] == (initial & ~0x207)
                    if failure:
                        raise failure()
                assert mode[0] == initial
    except (RuntimeError, asyncio.CancelledError):
        assert failure is not None
    assert mode[0] == initial
    assert input.raw_mode is original_raw
    assert reader._get_keys == original_keys


@pytest.mark.parametrize("encoding", ["native", "kitty"])
@pytest.mark.asyncio
async def test_physical_report_sequences_through_windows_raw_mode(monkeypatch, encoding):
    from prompt_toolkit.application.current import set_app

    from tests.helpers.tui_input_app import _controller

    shift = [("\r", 13, 16)] if encoding == "native" else [(c, 0, 0) for c in "\x1b[13;2u"]
    reader = _console_reader(
        monkeypatch,
        vt=True,
        batches=[[("A", 65, 16), *shift, ("B", 66, 16)], [("\r", 13, 0)]],
    )
    input, mode = _mode_input(monkeypatch, reader)
    controller = _controller()
    with set_app(controller._app), compatible_input(input), input.raw_mode():
        assert not mode[0] & 0x200
        for key in [*reader.read(), *reader.flush_keys()]:
            controller._app.key_processor.feed(key)
        controller._app.key_processor.process_keys()
        assert controller._buffer.text == "A\nB"
        assert controller.pending() == []
        for key in [*reader.read(), *reader.flush_keys()]:
            controller._app.key_processor.feed(key)
        controller._app.key_processor.process_keys()
    assert (await asyncio.wait_for(controller.next_submission(), 2)).text == "A\nB"


@pytest.mark.parametrize(
    "record,sequence",
    [
        (("\x00", 37, 0), "\x1b[D"),
        (("\x00", 37, 8), "\x1b[1;5D"),
        (("\x00", 39, 16), "\x1b[1;2C"),
        (("\x00", 36, 24), "\x1b[1;6H"),
        (("\x00", 35, 2), "\x1b\x1b[F"),
        (("\x00", 46, 8), "\x1b[3;5~"),
        (("\x00", 46, 24), "\x1b[3;6~"),
        (("\x00", 46, 20), "\x1b[3;6~"),
        (("\x00", 46, 26), "\x1b[3;8~"),
        (("\x00", 33, 16), "\x1b[5;2~"),
        (("\x00", 112, 0), "\x1bOP"),
        (("\x00", 112, 8), "\x1b[1;5P"),
        (("\x00", 112, 16), "\x1b[1;2P"),
        (("\x00", 112, 24), "\x1b[1;6P"),
        (("\x00", 123, 16), "\x1b[24;2~"),
        (("\t", 9, 16), "\x1b[Z"),
        (("\t", 9, 18), "\x1b\x1b[Z"),
        (("\n", 13, 8), "\n"),
        (("\n", 74, 8), "\n"),
        (("x", 88, 2), "\x1bx"),
        (("@", 81, 9), "@"),
        (("!", 49, 16), "!"),
        (("\x1b", 27, 0), "\x1b"),
        (("\x08", 8, 0), "\x08"),
    ],
)
def test_native_windows_keys_keep_vt_semantics(monkeypatch, record, sequence):
    from prompt_toolkit.input.vt100_parser import Vt100Parser

    expected = []
    parser = Vt100Parser(expected.append)
    with compatible_input(SimpleNamespace(vt100_parser=parser)):
        parser.feed(sequence)
        parser.flush()
    reader = _console_reader(monkeypatch, vt=True, records=[record])
    input, _ = _mode_input(monkeypatch, reader)
    with compatible_input(input), input.raw_mode():
        actual = [*reader.read(), *reader.flush_keys()]
    assert [key.key for key in actual] == [key.key for key in expected]


@pytest.mark.parametrize("split", range(13))
def test_native_mode_keeps_paste_and_responses_separate(monkeypatch, split):
    records = [(c, 0, 0) for c in "\x1b[?0u\x1b[200~"]
    records += [("A", 65, 16), ("\r", 13, 16), ("\t", 9, 16), ("x", 88, 2)]
    records += [(c, 0, 0) for c in "\x1b[13;2u\x1b[201~"]
    records += [("\r", 13, 16), ("\x00", 37, 8)]
    reader = _console_reader(monkeypatch, vt=True, batches=[records[:split], records[split:]])
    input, _ = _mode_input(monkeypatch, reader)
    responses = []
    with compatible_input(input, lambda *args: responses.append(args)), input.raw_mode():
        keys = [*reader.read(), *reader.read(), *reader.flush_keys()]
    assert responses == [("u", 0)]
    assert keys[0] == KeyPress(Keys.BracketedPaste, "A\r\tx\x1b[13;2u")
    assert len(keys) == 3 and is_shift_enter(keys[1])
    assert keys[2].key == Keys.ControlLeft


@pytest.mark.parametrize(
    "flags,buttons,event_type,button",
    [
        (0, 1, "MOUSE_DOWN", "LEFT"),
        (0, 0, "MOUSE_UP", "UNKNOWN"),
        (1, 1, "MOUSE_MOVE", "LEFT"),
        (1, 0, "MOUSE_MOVE", "NONE"),
        (4, 120 << 16, "SCROLL_UP", "NONE"),
        (4, -(120 << 16), "SCROLL_DOWN", "NONE"),
    ],
)
@pytest.mark.asyncio
async def test_native_mouse_reaches_actual_layout_handler(monkeypatch, flags, buttons, event_type, button):
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.data_structures import Point
    from prompt_toolkit.mouse_events import MouseEventType
    from prompt_toolkit.output.windows10 import Windows10_Output
    from prompt_toolkit.win32_types import INPUT_RECORD

    from tests.helpers.tui_input_app import _controller

    record = INPUT_RECORD()
    record.EventType = 2
    event = record.Event.MouseEvent
    event.MousePosition.X = 3
    event.MousePosition.Y = 12
    event.EventFlags = flags
    event.ButtonState = buttons
    reader = _console_reader(monkeypatch, vt=True, records=[record])
    input, _ = _mode_input(monkeypatch, reader)
    controller = _controller()
    output = Windows10_Output.__new__(Windows10_Output)
    output.get_win32_screen_buffer_info = lambda: SimpleNamespace(dwCursorPosition=SimpleNamespace(X=0, Y=10))
    controller._app.renderer.output = output
    controller._app.renderer._cursor_pos = Point(x=0, y=0)
    received = []
    controller._app.renderer.mouse_handlers.mouse_handlers[2][3] = received.append
    with set_app(controller._app), compatible_input(input), input.raw_mode():
        for key in reader.read():
            controller._app.key_processor.feed(key)
        controller._app.key_processor.process_keys()
    assert len(received) == 1
    assert received[0].event_type == MouseEventType[event_type]
    assert received[0].button.value == button
    assert received[0].position == Point(x=3, y=2)


@pytest.mark.parametrize("split", range(4))
@pytest.mark.parametrize("gesture", ["drag", "click", "outside-release", "right-click"])
@pytest.mark.asyncio
async def test_native_mouse_drag_reaches_clipboard_without_changing_draft(monkeypatch, split, gesture):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.output.windows10 import Windows10_Output
    from prompt_toolkit.win32_types import INPUT_RECORD

    from austere.tui.controls import chat_copy
    from austere.tui.controls.input_app import ReplInputController
    from austere.tui.controls.input_compat import _replace_method
    from tests.helpers.tui_snapshot.harness import SizedDummyOutput

    for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "TMUX", "STY", "AUSTERE_OSC52"):
        monkeypatch.delenv(name, raising=False)
    written = []
    monkeypatch.setattr(chat_copy, "write_clipboard", lambda text: written.append(text) or "ok")
    output = SizedDummyOutput(40, 12)
    rendered = asyncio.Event()
    batches = []
    reader = _console_reader(monkeypatch, vt=True, batches=batches)
    input, _ = _mode_input(monkeypatch, reader)
    input.attach = lambda callback: nullcontext()
    input.detach = nullcontext
    with create_app_session(input=input, output=output):
        controller = ReplInputController(
            status_row=lambda: [],
            exec_region=lambda: [],
            cycle_approval_mode=lambda: None,
            on_first_render=rendered.set,
        )
        for index in range(20):
            controller.transcript.append((f"line {index}",), {})
        controller.viewport.home()
        controller.set_draft("draft")
        controller.start()
        try:
            await asyncio.wait_for(rendered.wait(), 2)
            bounds = controller.chat_selection.window.bounds
            button = 2 if gesture == "right-click" else 1
            points = [(1, 0, button, 0)]
            if gesture != "click":
                points.append((4, 1, button, 1))
            if gesture == "outside-release":
                points.append((4, 1, 0, 1))
            points.append((1 if gesture == "click" else 4, 0 if gesture == "click" else 1, 0, 0))
            records = []
            for x, y, buttons, flags in points:
                record = INPUT_RECORD()
                record.EventType = 2
                event = record.Event.MouseEvent
                event.MousePosition.X = bounds.xpos + x
                event.MousePosition.Y = 10 + bounds.ypos + y
                event.ButtonState = buttons
                event.EventFlags = flags
                records.append(record)
            batches.extend([records[:split], records[split:]])
            app = controller._app
            native_output = Windows10_Output.__new__(Windows10_Output)
            native_output.get_win32_screen_buffer_info = lambda: SimpleNamespace(
                dwCursorPosition=SimpleNamespace(X=0, Y=10 + app.renderer._cursor_pos.y)
            )
            with (
                _replace_method(app.renderer, "output", native_output),
                set_app(app),
            ):
                for _ in range(2):
                    for key in [*reader.read(), *reader.flush_keys()]:
                        app.key_processor.feed(key)
                    app.key_processor.process_keys()
            worker = controller.chat_copy._worker
            if worker is not None:
                await asyncio.wait_for(worker, 2)
            assert written == (["ine 0\nline"] if gesture == "drag" else [])
            assert not controller.chat_selection.active
            assert controller._buffer.text == "draft"
            assert controller.pending() == []
        finally:
            await controller.stop()


@pytest.mark.parametrize("failure", ["set", "unchanged", "get"])
def test_native_mode_failure_restores_shell_and_hooks(monkeypatch, failure):
    reader = _console_reader(monkeypatch, vt=True)
    input, mode = _mode_input(monkeypatch, reader)
    raw = input.raw_mode
    calls = []

    def get():
        if failure == "get":
            raise OSError("GetConsoleMode failure")
        return mode[0]

    def set_mode(value):
        calls.append(value)
        if not value & 0x200:
            if failure == "set":
                raise OSError("SetConsoleMode failure")
            if failure == "unchanged":
                return
        mode[0] = value

    monkeypatch.setattr(
        "austere.tui.controls.input_compat._Win32ConsoleMode", lambda handle: SimpleNamespace(get=get, set=set_mode)
    )
    with pytest.raises(OSError):
        with compatible_input(input), input.raw_mode():
            pytest.fail("failed mode change must not start reading")
    assert mode[0] == 0x3F7
    assert input.raw_mode is raw
    if failure != "get":
        assert calls[-1] == 0x3F0


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["normal", "cancel", "exception", "first_render"])
async def test_windows_application_restores_mode_after_pause_and_exit(monkeypatch, ending):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.application.run_in_terminal import in_terminal
    from prompt_toolkit.output import DummyOutput

    from austere.tui.controls.input_app import ReplInputController

    reader = _console_reader(monkeypatch, vt=True)
    input, mode = _mode_input(monkeypatch, reader)
    input.attach = lambda callback: nullcontext()
    input.detach = nullcontext
    rendered = asyncio.Event()
    raw = input.raw_mode

    def status():
        if ending == "first_render":
            raise RuntimeError("first render")
        return []

    with create_app_session(input=input, output=DummyOutput()):
        controller = ReplInputController(
            status_row=status,
            exec_region=lambda: [],
            cycle_approval_mode=lambda: None,
            on_first_render=rendered.set,
        )
        controller.start()
        try:
            if ending == "first_render":
                await asyncio.wait_for(controller._loop_task, 2)
            else:
                await asyncio.wait_for(rendered.wait(), 2)
                assert mode[0] == 0x1F0
                with set_app(controller._app):
                    async with in_terminal():
                        assert mode[0] == 0x1F7
                assert mode[0] == 0x1F0
                if ending == "cancel":
                    controller._loop_task.cancel()
                elif ending == "exception":
                    controller._app.exit(exception=RuntimeError("test failure"))
        finally:
            await controller.stop()
    assert mode[0] == 0x3F7
    assert input.raw_mode is raw


@pytest.mark.parametrize("split", range(6))
def test_native_direct_events_do_not_release_pending_protocol_text(monkeypatch, split):
    records = [(c, 0, 0) for c in "\x1b[?1"]
    records += [("\x00", 37, 0), ("\r", 13, 16)]
    records += [(c, 0, 0) for c in "uok"]
    reader = _console_reader(monkeypatch, vt=True, batches=[records[:split], records[split:]])
    input, _ = _mode_input(monkeypatch, reader)
    responses = []
    with compatible_input(input, lambda *args: responses.append(args)), input.raw_mode():
        keys = [*reader.read(), *reader.read(), *reader.flush_keys()]
    assert responses == [("u", 1)]
    assert [key.key for key in keys] == [Keys.Left, Keys.ControlM, "o", "k"]
    assert is_shift_enter(keys[1])


def test_native_event_mode_is_local_and_releases_do_not_generate_keys(monkeypatch):
    reader = _console_reader(
        monkeypatch, vt=True, records=[_key_record("\r", 13, 16, key_down=False), ("\x00", 16, 16), ("x", 88, 2)]
    )
    other = _console_reader(monkeypatch, vt=True, records=[("x", 88, 2)])
    input, _ = _mode_input(monkeypatch, reader)
    with compatible_input(input), input.raw_mode(), compatible_input(input), input.raw_mode():
        keys = [*reader.read(), *reader.flush_keys()]
        assert [key.key for key in keys] == [Keys.Escape, "x"]
        assert [key.key for key in other.read()] == ["x"]
