"""Extended packets are normalized, never self-inserted as protocol text."""

from types import SimpleNamespace

import pytest
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys

from austere.tui.controls.input_compat import compatible_input, is_shift_enter


@pytest.mark.parametrize(
    "sequence,expected",
    [
        ("\x1b[27u", [(Keys.Escape, "\x1b")]),
        ("\x1b[99;5u", [(Keys.ControlC, "\x03")]),
        ("\x1b[106;5u", [(Keys.ControlJ, "\n")]),
        ("\x1b[99;6u", [(Keys.ControlC, "\x03")]),
        ("\x1b[27;5;106~", [(Keys.ControlJ, "\n")]),
        ("\x1b[118;3u", [(Keys.Escape, "\x1b"), ("v", "v")]),
        ("\x1b[98;4u", [(Keys.Escape, "\x1b"), ("B", "B")]),
        ("\x1b[44;4u", [(Keys.Escape, "\x1b"), ("<", "<")]),
        ("\x1b[46;4u", [(Keys.Escape, "\x1b"), (">", ">")]),
        ("\x1b[47;4u", [(Keys.Escape, "\x1b"), ("?", "?")]),
        ("\x1b[49;4u", [(Keys.Escape, "\x1b"), ("!", "!")]),
        ("\x1b[44:60;4u", [(Keys.Escape, "\x1b"), ("<", "<")]),
        ("\x1b[44:59;4u", [(Keys.Escape, "\x1b"), (";", ";")]),
        ("\x1b[44::46;4u", [(Keys.Escape, "\x1b"), ("<", "<")]),
        ("\x1b[44:60;3u", [(Keys.Escape, "\x1b"), (",", ",")]),
        ("\x1b[44;68u", [(Keys.Escape, "\x1b"), ("<", "<")]),
        ("\x1b[27;4;59~", [(Keys.Escape, "\x1b"), (";", ";")]),
        ("\x1b[57409;4u", [(Keys.Escape, "\x1b"), (".", ".")]),
        ("\x1b[44:13;4u", []),
        ("\x1b[44:55296;4u", []),
        ("\x1b[44:1114112;4u", []),
        ("\x1b[97;7u", [(Keys.Escape, "\x1b"), (Keys.ControlA, "\x01")]),
        ("\x1b[9;2u", [(Keys.BackTab, "\t")]),
        ("\x1b[127u", [(Keys.ControlH, "\x7f")]),
        ("\x1b[13;5u", [(Keys.ControlM, "\r")]),
        ("\x1b[57414;2u", [(Keys.ControlM, "\r")]),
        ("\x1b[57399u", [("0", "0")]),
        ("\x1b[57417;5u", [(Keys.ControlLeft, "")]),
        ("\x1b[1;65A", [(Keys.Up, "")]),
        ("\x1b[3;5:1~", [(Keys.ControlDelete, "")]),
        ("\x1b[57376u", [(Keys.F13, "")]),
        ("\x1b[99;5:2u", [(Keys.ControlC, "\x03")]),
        ("\x1b[99;5:3u", []),
        ("\x1b[13;10u", []),
        ("\x1b[57441u", []),
        ("\x1b[57427~", []),
        ("\x1b[99999999u", []),
        ("\x1b[13;0u", []),
    ],
)
def test_extended_keys_at_every_split(sequence, expected):
    for cut in range(len(sequence) + 1):
        events = []
        parser = Vt100Parser(events.append)
        with compatible_input(SimpleNamespace(vt100_parser=parser)):
            parser.feed(sequence[:cut])
            parser.feed(sequence[cut:])
            parser.flush()
        assert events == [KeyPress(*item) for item in expected]


@pytest.mark.parametrize("modifiers", [2, 66, 130, 194])
@pytest.mark.parametrize("suffix", ["", ":1", ":2"])
def test_shift_enter_ignores_lock_bits(modifiers, suffix):
    events = []
    parser = Vt100Parser(events.append)
    with compatible_input(SimpleNamespace(vt100_parser=parser)):
        parser.feed(f"\x1b[13;{modifiers}{suffix}u")
    assert len(events) == 1 and is_shift_enter(events[0])
    assert events[0].data == "\r"


@pytest.mark.parametrize("reply", ["\x1b[?0u", "\x1b[?31u", "\x1b[?62;4c"])
def test_reply_splits_and_interleaved_user_input(reply):
    for cut in range(len(reply) + 1):
        events, responses = [], []
        parser = Vt100Parser(events.append)
        with compatible_input(SimpleNamespace(vt100_parser=parser), lambda *args, sink=responses: sink.append(args)):
            parser.feed("a" + reply[:cut])
            # Exercise PTK's Escape flush after an unambiguous reply prefix.
            if cut >= 3:
                parser.flush()
            parser.feed(reply[cut:] + "b\r")
            parser.flush()
        assert events == [KeyPress("a", "a"), KeyPress("b", "b"), KeyPress(Keys.ControlM, "\r")]
        assert len(responses) == 1


def test_paste_response_and_extended_keys_remain_literal():
    events, responses = [], []
    parser = Vt100Parser(events.append)
    payload = "hello\x1b[?1u\x1b[?62;4c\x1b[13;2u\x1b[99;5uworld"
    with compatible_input(SimpleNamespace(vt100_parser=parser), lambda *args, sink=responses: sink.append(args)):
        parser.feed("\x1b[200~")
        for char in payload + "\x1b[201~":
            parser.feed(char)
            parser.flush()
    assert events == [KeyPress(Keys.BracketedPaste, payload)]
    assert responses == []


def test_reply_timeout_and_overlong_reply_do_not_leak(monkeypatch):
    now = 0.0
    monkeypatch.setattr("austere.tui.controls.input_compat.time.monotonic", lambda: now)
    events, responses = [], []
    parser = Vt100Parser(events.append)
    with compatible_input(SimpleNamespace(vt100_parser=parser), lambda *args, sink=responses: sink.append(args)):
        parser.feed("\x1b[?1")
        now = 1.0
        parser.flush()
        parser.feed("23uok")
        parser.feed("\x1b[?" + "1" * 200 + "u!")
    assert "".join(key.data for key in events) == "ok!"
    assert responses == []


def test_existing_ansi_key_semantics_are_preserved():
    from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES

    for sequence in ANSI_SEQUENCES:
        expected, actual = [], []
        plain = Vt100Parser(expected.append)
        adapted = Vt100Parser(actual.append)
        plain.feed_and_flush(sequence)
        with compatible_input(SimpleNamespace(vt100_parser=adapted)):
            adapted.feed_and_flush(sequence)
        assert [key.key for key in actual] == [key.key for key in expected], repr(sequence)


@pytest.mark.parametrize("code,expected", [(32, "\x00"), (50, "\x00"), (91, "\x1b"), (47, "\x1f")])
def test_control_ascii_punctuation(code, expected):
    events = []
    parser = Vt100Parser(events.append)
    with compatible_input(SimpleNamespace(vt100_parser=parser)):
        parser.feed(f"\x1b[{code};5u")
    assert len(events) == 1 and events[0].data == expected
