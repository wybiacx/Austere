from __future__ import annotations

import pytest
from prompt_toolkit.output import ColorDepth

from austere.tui.controls.style import prompt_color_depth
from tests.helpers.tui_input_app import _controller


@pytest.fixture
def clean_color_env(monkeypatch):
    for name in ("COLORTERM", "NO_COLOR", "PROMPT_TOOLKIT_COLOR_DEPTH"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("value", ["truecolor", "24bit", " TrueColor "])
def test_colorterm_opts_into_truecolor(clean_color_env, value):
    clean_color_env.setenv("COLORTERM", value)
    assert prompt_color_depth() is ColorDepth.TRUE_COLOR


@pytest.mark.parametrize("value", [None, "", "yes", "256"])
def test_without_truecolor_signal_defers_to_output_default(clean_color_env, value):
    if value is not None:
        clean_color_env.setenv("COLORTERM", value)
    assert prompt_color_depth() is None


def test_no_color_wins_over_colorterm(clean_color_env):
    clean_color_env.setenv("COLORTERM", "truecolor")
    clean_color_env.setenv("NO_COLOR", "1")
    assert prompt_color_depth() is ColorDepth.DEPTH_1_BIT


def test_explicit_prompt_toolkit_depth_wins_over_colorterm(clean_color_env):
    clean_color_env.setenv("COLORTERM", "truecolor")
    clean_color_env.setenv("PROMPT_TOOLKIT_COLOR_DEPTH", "DEPTH_8_BIT")
    assert prompt_color_depth() is ColorDepth.DEPTH_8_BIT


def test_input_app_renders_in_truecolor_when_terminal_supports_it(clean_color_env):
    # Without this the persistent Application quantizes truecolor styles to the
    # 256-color palette and the dark diff grounds turn gray.
    clean_color_env.setenv("COLORTERM", "truecolor")
    controller = _controller()
    assert controller._app.color_depth is ColorDepth.TRUE_COLOR
