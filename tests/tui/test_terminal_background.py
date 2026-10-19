"""Environment-only theme selection for the `auto` mode (D61)."""

import os
import sys

import pytest

from austere.tui import terminal_background
from austere.tui.terminal_background import detect_theme, parse_colorfgbg, resolve_theme


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("15;0", "dark"),
        ("0;15", "light"),
        ("0;default;15", "light"),
        ("7;8", "dark"),
        ("0;7", "light"),
        ("15;default;0", "dark"),
        ("0;default", None),
        ("0;16", None),
        ("0;-1", None),
        ("0;²", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_colorfgbg_reads_the_last_field_as_background(value, expected):
    assert parse_colorfgbg(value) == expected


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "dark"),
        ({"COLORFGBG": "invalid"}, "dark"),
        ({"COLORFGBG": "15;0"}, "dark"),
        ({"COLORFGBG": "0;15"}, "light"),
        # NO_COLOR controls rendering, independently of palette selection.
        ({"NO_COLOR": "1", "COLORFGBG": "0;15"}, "light"),
    ],
)
def test_detect_theme_uses_only_colorfgbg_with_dark_fallback(env, expected):
    assert detect_theme(env) == expected


@pytest.mark.parametrize(("value", "expected"), [(None, "dark"), ("0;15", "light"), ("15;0", "dark")])
def test_auto_reads_the_process_environment(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("COLORFGBG", raising=False)
    else:
        monkeypatch.setenv("COLORFGBG", value)
    assert resolve_theme("auto") == expected


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_explicit_theme_bypasses_environment_detection(monkeypatch, mode):
    def fail_if_called():
        raise AssertionError("explicit themes must not use auto detection")

    monkeypatch.setattr(terminal_background, "detect_theme", fail_if_called)
    assert resolve_theme(mode) == mode


def test_auto_never_reads_or_writes_the_terminal(monkeypatch):
    class UnavailableTerminal:
        def __getattr__(self, name):
            raise AssertionError(f"theme selection must not access the terminal: {name}")

    def fail_if_opened(*args, **kwargs):
        raise AssertionError("theme selection must not open a terminal device")

    with monkeypatch.context() as patch:
        patch.setenv("COLORFGBG", "0;15")
        patch.setattr(sys, "stdin", UnavailableTerminal())
        patch.setattr(sys, "stdout", UnavailableTerminal())
        patch.setattr(os, "open", fail_if_opened)
        assert resolve_theme("auto") == "light"


def test_resolve_theme_rejects_unknown_modes():
    with pytest.raises(ValueError, match="unknown theme mode"):
        resolve_theme("solarized")
