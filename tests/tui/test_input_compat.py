import asyncio
from types import SimpleNamespace

import pytest
from prompt_toolkit.input import DummyInput
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys

from austere.tui.controls.input_compat import NativeShiftEnter, compatible_input, is_shift_enter
from austere.tui.keys import SHIFT_ENTER_SEQUENCES

SPLITS = [(sequence, cut) for sequence in SHIFT_ENTER_SEQUENCES for cut in range(len(sequence) + 1)]


@pytest.mark.parametrize(("sequence", "cut"), SPLITS)
def test_parser_accepts_every_split(sequence, cut):
    events = []
    parser = Vt100Parser(events.append)
    with compatible_input(SimpleNamespace(vt100_parser=parser)):
        parser.feed(sequence[:cut])
        parser.feed(sequence[cut:])
        parser.flush()
    assert events == [KeyPress(Keys.ControlM, "\r")]
    assert is_shift_enter(events[0])


@pytest.mark.parametrize("sequence", SHIFT_ENTER_SEQUENCES)
def test_character_by_character_and_consecutive_sequences(sequence):
    events = []
    parser = Vt100Parser(events.append)
    with compatible_input(SimpleNamespace(vt100_parser=parser)):
        for character in sequence * 2:
            parser.feed(character)
        parser.flush()
    assert events == [KeyPress(Keys.ControlM, "\r")] * 2


@pytest.mark.parametrize(
    "text",
    [
        "\r",
        "\n",
        "\x1b",
        "\x1b\r",
        "abc中文",
        "\x1b[A",
        "\x1b[13;2",
    ],
)
def test_other_input_and_flush_match_unmodified_parser(text):
    expected, actual = [], []
    original = Vt100Parser(expected.append)
    adapted = Vt100Parser(actual.append)
    original.feed(text)
    original.flush()
    with compatible_input(SimpleNamespace(vt100_parser=adapted)):
        adapted.feed(text)
        adapted.flush()
    assert actual == expected
    assert not any(is_shift_enter(key) for key in actual)


@pytest.mark.parametrize("sequence", SHIFT_ENTER_SEQUENCES)
def test_bracketed_paste_does_not_interpret_embedded_sequences(sequence):
    events = []
    parser = Vt100Parser(events.append)
    with compatible_input(SimpleNamespace(vt100_parser=parser)):
        for character in "\x1b[200~hello" + sequence + "world\x1b[201~":
            parser.feed(character)
        parser.feed(sequence)
        parser.flush()
    assert events == [KeyPress(Keys.BracketedPaste, "hello" + sequence + "world"), KeyPress(Keys.ControlM, "\r")]


@pytest.mark.parametrize("failure", [None, RuntimeError, asyncio.CancelledError])
def test_adapter_is_local_and_restores_on_exit(failure):
    events, other_events = [], []
    parser = Vt100Parser(events.append)
    other = Vt100Parser(other_events.append)
    original = parser._get_match
    sequences_before = ANSI_SEQUENCES.copy()
    try:
        with compatible_input(SimpleNamespace(vt100_parser=parser)):
            parser.feed(SHIFT_ENTER_SEQUENCES[1])
            other.feed(SHIFT_ENTER_SEQUENCES[1])
            other.flush()
            if failure:
                raise failure()
    except (RuntimeError, asyncio.CancelledError):
        assert failure is not None
    assert parser._get_match == original
    assert "_get_match" not in vars(parser)
    assert events == [KeyPress(Keys.ControlM, "\r")]
    assert other_events != events
    assert ANSI_SEQUENCES == sequences_before


def test_pending_state_nested_adapter_and_reinstall_are_preserved():
    events = []
    parser = Vt100Parser(events.append)
    input = SimpleNamespace(vt100_parser=parser)
    parser.feed("\x1b[")
    with compatible_input(input):
        outer = parser._get_match
        with compatible_input(input):
            parser.feed("13;2u")
        assert parser._get_match is outer
        parser.feed("\x1b[")
    # Restoring a method must not reset a partially received ordinary key.
    parser.feed("A")
    with compatible_input(input):
        parser.feed(SHIFT_ENTER_SEQUENCES[1])
    assert events == [
        KeyPress(Keys.ControlM, "\r"),
        KeyPress(Keys.Up, "\x1b[A"),
        KeyPress(Keys.ControlM, "\r"),
    ]


def test_windows_vt_reader_location():
    events = []
    parser = Vt100Parser(events.append)
    reader = SimpleNamespace(_vt100_parser=parser)
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        parser.feed(SHIFT_ENTER_SEQUENCES[1])
    assert events == [KeyPress(Keys.ControlM, "\r")]
    assert "_get_match" not in vars(parser)


def test_dummy_and_unknown_inputs_are_untouched():
    for input in (DummyInput(), SimpleNamespace()):
        before = vars(input).copy()
        with compatible_input(input):
            assert vars(input) == before
        assert vars(input) == before


class NativeReader:
    SHIFT_PRESSED = 0x10
    LEFT_CTRL_PRESSED = 0x8
    RIGHT_CTRL_PRESSED = 0x4
    LEFT_ALT_PRESSED = 0x2
    RIGHT_ALT_PRESSED = 0x1

    def _event_to_key_presses(self, event):
        return [KeyPress(Keys.ControlM, event.uChar.UnicodeChar)]


@pytest.mark.parametrize("modifiers", [0, 0x10, 0x90, 0x11, 0x12, 0x14, 0x18])
@pytest.mark.parametrize("virtual_key", [0x0D, 0x41])
def test_native_modifier_detection_and_method_restoration(modifiers, virtual_key):
    reader = NativeReader()
    original = reader._event_to_key_presses
    event = SimpleNamespace(
        KeyDown=True, VirtualKeyCode=virtual_key, ControlKeyState=modifiers, uChar=SimpleNamespace(UnicodeChar="\r")
    )
    with compatible_input(SimpleNamespace(console_input_reader=reader)):
        keys = reader._event_to_key_presses(event)
        expected_shift = virtual_key == 0x0D and modifiers in (0x10, 0x90)
        assert is_shift_enter(keys[0]) == expected_shift
        assert isinstance(keys[0], NativeShiftEnter) == expected_shift
        assert keys[0].data == "\r"  # Never put synthetic escapes into a paste batch.
    assert reader._event_to_key_presses == original
    assert "_event_to_key_presses" not in vars(reader)


def test_native_key_up_and_exception_restore_existing_override():
    reader = NativeReader()
    sentinel = [KeyPress("x", "x")]

    def override(event):
        return sentinel

    reader._event_to_key_presses = override
    event = SimpleNamespace(KeyDown=False, VirtualKeyCode=0x0D, ControlKeyState=0x10)
    with pytest.raises(RuntimeError), compatible_input(SimpleNamespace(console_input_reader=reader)):
        assert reader._event_to_key_presses(event) is sentinel
        raise RuntimeError()
    assert reader._event_to_key_presses is override
