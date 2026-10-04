"""Decode extended keyboard packets into prompt_toolkit's existing key model.

Only the disambiguation enhancement is requested. Unsupported functional keys
and modifier combinations are consumed, never inserted as escape-code text.
"""

from __future__ import annotations

import re

from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys


class ShiftEnter(KeyPress):
    """A modified Enter, with ordinary text data safe for paste aggregation."""


_PACKET = re.compile(r"\x1b\[([\d:;]*)([u~ABCDEFHPQS])\Z")
_NAVIGATION = {
    57417: Keys.Left,
    57418: Keys.Right,
    57419: Keys.Up,
    57420: Keys.Down,
    57421: Keys.PageUp,
    57422: Keys.PageDown,
    57423: Keys.Home,
    57424: Keys.End,
    57425: Keys.Insert,
    57426: Keys.Delete,
}
_TILDE = {2: Keys.Insert, 3: Keys.Delete, 5: Keys.PageUp, 6: Keys.PageDown, 7: Keys.Home, 8: Keys.End}
_TILDE.update(zip((11, 12, 13, 14, 15, 17, 18, 19, 20, 21, 23, 24), (Keys(f"f{i}") for i in range(1, 13)), strict=True))
_LETTER = dict(zip("ABCDHF", (Keys.Up, Keys.Down, Keys.Right, Keys.Left, Keys.Home, Keys.End), strict=True))
_LETTER.update(P=Keys.F1, Q=Keys.F2, S=Keys.F4)
# Flag 1 need not include the layout's shifted key. Use the conventional US
# ASCII shift pairs only as a fallback; an explicit Kitty shifted key wins.
_ASCII_SHIFT = str.maketrans("`1234567890-=[]\\;',./", '~!@#$%^&*()_+{}|:"<>?')


def _functional(key: Keys, modifiers: int) -> list[KeyPress]:
    alt = bool(modifiers & 2)
    name = ("c-" if modifiers & 4 else "") + ("s-" if modifiers & 1 else "") + key.value
    try:
        normalized = Keys(name)
    except ValueError:
        return []
    result = [KeyPress(normalized, "")]
    return [KeyPress(Keys.Escape, "\x1b"), *result] if alt else result


def decode_keyboard(sequence: str) -> list[KeyPress] | None:
    """None delegates to VT parsing; an empty list consumes an unsupported key."""
    match = _PACKET.fullmatch(sequence)
    if match is None:
        return None
    # PTK has four historical Ctrl+5 CSI-u aliases whose codepoint is 1.
    # They are outside Kitty's printable-key encoding; retain them verbatim.
    if sequence in ANSI_SEQUENCES and sequence.endswith("u"):
        return None
    body, final = match.groups()
    kitty = final == "u"
    fields = body.split(";")
    # Ordinary VT sequences (including paste boundaries) belong to the library.
    if final == "~" and fields[0] in {"200", "201"}:
        return None
    if (final in "ABCDEFHPQS" or (final == "~" and fields[0] != "27")) and sequence in ANSI_SEQUENCES:
        return None
    try:
        key_fields = fields[0].split(":")
        code = int(key_fields[0] or "1")
        shifted = int(key_fields[1]) if len(key_fields) > 1 and key_fields[1] else None
        modifier_field = fields[1].split(":") if len(fields) > 1 else ["1"]
        modifiers = int(modifier_field[0] or "1") - 1
        event = int(modifier_field[1]) if len(modifier_field) > 1 else 1
        if final == "~" and code == 27:
            if len(fields) != 3:
                return []
            code = int(fields[2])
            final = "u"
    except ValueError:
        return []
    # No releases, unknown event types or super/hyper/meta shortcuts may turn
    # into an ordinary Enter/Ctrl+C. Lock bits do not affect shortcut matching.
    if event not in (1, 2) or modifiers < 0 or modifiers & ~0xC7:
        return []
    modifiers &= 7
    if final == "~":
        return _functional(_TILDE[code], modifiers) if code in _TILDE else []
    if final != "u":
        return _functional(_LETTER[final], modifiers) if final in _LETTER else []
    if code in _NAVIGATION:
        return _functional(_NAVIGATION[code], modifiers)
    if 57364 <= code <= 57387:
        return _functional(Keys(f"f{code - 57363}"), modifiers)
    keypad = 57399 <= code <= 57416
    if keypad:
        code = ord("0123456789./*-+\r=,"[code - 57399])
    if code in (13, 9, 127, 27):
        if code == 13 and modifiers == 1:
            return [ShiftEnter(Keys.ControlM, "\r")]
        key = {13: Keys.ControlM, 9: Keys.ControlI, 127: Keys.ControlH, 27: Keys.Escape}[code]
        if code == 27 and modifiers & 1:
            key = Keys.ShiftEscape
        if code == 9 and modifiers & 1:
            key = Keys.BackTab
        # Match legacy Ctrl+Enter, Ctrl+Tab and Ctrl+Backspace behavior.
        result = [KeyPress(key, chr(8 if code == 127 and modifiers & 4 else code))]
    elif code < 32 or code > 0x10FFFF or 0xD800 <= code <= 0xF8FF:
        return []
    else:
        char = chr(code)
        if modifiers & 4:
            lower = char.lower()
            if "a" <= lower <= "z":
                char = chr(ord(lower) - 96)
            elif char in " @2[3\\4]5^6~_7/?8":
                codes = dict(
                    zip(
                        " @2[3\\4]5^6~_7/?8",
                        (0, 0, 0, 27, 27, 28, 28, 29, 29, 30, 30, 30, 31, 31, 31, 127, 127),
                        strict=True,
                    )
                )
                char = chr(codes[char])
            else:
                try:
                    key = Keys(("c-s-" if modifiers & 1 else "c-") + char)
                except ValueError:
                    return []
                return [KeyPress(Keys.Escape, "\x1b"), KeyPress(key, "")] if modifiers & 2 else [KeyPress(key, "")]
        elif modifiers & 1 and kitty and not keypad:
            if shifted is not None:
                # Invalid alternate text must not synthesize Enter/Esc or a
                # surrogate. The base key still owns functional-key dispatch.
                if shifted < 32 or shifted == 127 or shifted > 0x10FFFF or 0xD800 <= shifted <= 0xF8FF:
                    return []
                char = chr(shifted)
            else:
                char = char.translate(_ASCII_SHIFT).upper()
        if len(char) != 1:
            return []
        key = ANSI_SEQUENCES.get(char, char)
        result = [KeyPress(key, char)]
    return [KeyPress(Keys.Escape, "\x1b"), *result] if modifiers & 2 else result
