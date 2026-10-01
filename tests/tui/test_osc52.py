import base64

import pytest

from austere.tui.osc52 import Osc52Error, build_sequence, is_ssh_session, resolve_route


@pytest.mark.parametrize("key", ["SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"])
def test_ssh_detection(key):
    assert is_ssh_session({key: "present"})
    assert not is_ssh_session({key: ""})
    assert not is_ssh_session({})


@pytest.mark.parametrize(
    ("env", "route"),
    [
        ({}, ()),
        ({"TERM": "xterm-256color"}, ()),
        ({"TMUX": "socket", "TERM": "screen-256color"}, ("tmux",)),
        ({"TERM": "tmux-256color"}, ("tmux",)),
        ({"STY": "session", "TERM": "screen"}, ("screen",)),
        ({"TERM": "screen-256color"}, ("screen",)),
        ({"AUSTERE_OSC52": "direct", "TMUX": "socket", "STY": "session"}, ()),
        ({"AUSTERE_OSC52": "tmux,screen"}, ("tmux", "screen")),
        ({"AUSTERE_OSC52": "screen,screen"}, ("screen", "screen")),
    ],
)
def test_routes(env, route):
    assert resolve_route(env) == route


@pytest.mark.parametrize(
    "env",
    [
        {"AUSTERE_OSC52": "unknown"},
        {"AUSTERE_OSC52": "tmux,"},
        {"AUSTERE_OSC52": "direct,screen"},
        {"TMUX": "socket", "STY": "session"},
        {"STY": "session", "TERM": "tmux-256color"},
    ],
)
def test_bad_or_ambiguous_routes_fail_closed(env):
    with pytest.raises(Osc52Error, match="configuration"):
        resolve_route(env)


def test_disabled_route():
    with pytest.raises(Osc52Error, match="disabled"):
        resolve_route({"AUSTERE_OSC52": "off"})


def test_literal_utf8_and_control_characters():
    text = "中文\n    'literal' $data\n\x1b]52;c;not-a-command\x07\n"
    sequence = build_sequence(text, ())
    assert sequence.startswith("\x1b]52;c;") and sequence.endswith("\x07")
    assert base64.b64decode(sequence[7:-1]).decode() == text
    assert sequence.count("\x1b") == 1
    assert "\n" not in sequence
    assert build_sequence("", ()) == ""


def test_exact_direct_and_single_wrappers():
    assert build_sequence("test", ()) == "\x1b]52;c;dGVzdA==\x07"
    assert build_sequence("test", ("tmux",)) == "\x1bPtmux;\x1b\x1b]52;c;dGVzdA==\x07\x1b\\"
    assert build_sequence("test", ("screen",)) == "\x1bP\x1b]52;c;dGVzdA==\x07\x1b\\"


def test_utf8_size_limit_is_not_character_count():
    assert build_sequence("x" * 65536, ())
    with pytest.raises(Osc52Error, match="too_large"):
        build_sequence("x" * 65537, ())
    with pytest.raises(Osc52Error, match="too_large"):
        build_sequence("中" * 21846, ())


def test_wrapped_size_limit():
    with pytest.raises(Osc52Error, match="too_large"):
        build_sequence("x" * 65536, ("tmux",) * 20)


def _unwrap_tmux(sequence):
    assert sequence.startswith("\x1bPtmux;") and sequence.endswith("\x1b\\")
    data = sequence[7:-2]
    result = []
    index = 0
    while index < len(data):
        char = data[index]
        index += 1
        if char == "\x1b":
            assert data[index] == "\x1b"
            index += 1
        result.append(char)
    return "".join(result)


def _unwrap_screen(sequence):
    result = []
    while sequence:
        assert sequence.startswith("\x1bP")
        end = sequence.index("\x1b\\", 2)
        frame, sequence = sequence[: end + 2], sequence[end + 2 :]
        assert len(frame) <= 256
        result.append(frame[2:-2])
    return "".join(result)


@pytest.mark.parametrize(
    "route",
    [
        ("screen",),
        ("tmux", "tmux"),
        ("screen", "screen"),
        ("screen", "tmux"),
        ("tmux", "screen"),
        ("screen", "tmux", "screen"),
    ],
)
@pytest.mark.parametrize("length", [1, 183, 184, 185, 3000])
def test_nested_wrappers_roundtrip_without_crossing_screen_boundaries(route, length):
    text = "中" * length
    sequence = build_sequence(text, route)
    for layer in route:
        sequence = _unwrap_tmux(sequence) if layer == "tmux" else _unwrap_screen(sequence)
    assert base64.b64decode(sequence[7:-1]).decode() == text
    assert sequence[:7] == "\x1b]52;c;" and sequence[-1:] == "\x07"
