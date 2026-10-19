"""Dark/light palettes and the startup theme switch (D61)."""

from io import StringIO

import pytest
from rich.color import Color

from austere.tui import theme
from austere.tui.console import create_console
from austere.tui.controls.style import PROMPT_STYLE
from austere.tui.layout.animation import pulse_bullet_fragment, shimmer_fragments
from austere.tui.markdown import CompactMarkdown
from austere.tui.theme import DARK_PALETTE, LIGHT_PALETTE, PALETTE, apply_theme

# Tokens read as text on the terminal ground (AA 4.5:1) versus structure only
# (rules, separators, the shimmer trough: 3:1), as D30 split them.
_TEXT_TOKENS = (
    "muted",
    "accent",
    "tool",
    "tool_text",
    "thinking_color",
    "success",
    "warning",
    "danger",
    "mode_auto_edits",
    "inline_code",
    "control_bright",
    "control_completion_accent",
    "control_ghost",
)
_STRUCTURE_TOKENS = ("subtle", "shimmer_base")


def _luminance(color: str) -> float:
    def linear(channel: int) -> float:
        value = channel / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = Color.parse(color).get_truecolor()
    return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue)


def _contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_palettes_define_the_same_tokens():
    assert DARK_PALETTE.keys() == LIGHT_PALETTE.keys()


@pytest.mark.parametrize("token", _TEXT_TOKENS)
def test_light_text_tokens_are_readable_on_white(token):
    assert _contrast(LIGHT_PALETTE[token], "#ffffff") >= 4.5


@pytest.mark.parametrize("token", _STRUCTURE_TOKENS)
def test_light_structure_tokens_stay_visible_on_white(token):
    assert _contrast(LIGHT_PALETTE[token], "#ffffff") >= 3.0


def test_light_hierarchy_recedes_by_getting_lighter():
    # ghost < muted < body in emphasis; on a light ground less emphasis = lighter.
    assert _luminance(LIGHT_PALETTE["control_ghost"]) > _luminance(LIGHT_PALETTE["muted"])
    assert _luminance(LIGHT_PALETTE["control_bright"]) < _luminance(LIGHT_PALETTE["muted"])


def test_apply_theme_switches_every_derived_surface_and_back():
    dark_prompt = PROMPT_STYLE.get_attrs_for_style_str("class:prompt").color

    apply_theme("light")
    assert theme.active_theme() == "light"
    assert PALETTE == LIGHT_PALETTE
    assert theme.syntax_theme() == "ansi_light"
    assert theme.rich_theme().styles["muted"].color.name == LIGHT_PALETTE["muted"]
    assert PROMPT_STYLE.get_attrs_for_style_str("class:prompt").color == LIGHT_PALETTE["control_bright"].lstrip("#")
    console = create_console(file=StringIO(), width=40, force_terminal=True, color_system="truecolor")
    assert console.get_style("diff.add").bgcolor.name == LIGHT_PALETTE["diff_add_bg"]
    assert CompactMarkdown("x").code_theme == "ansi_light"

    apply_theme("dark")
    assert PALETTE == DARK_PALETTE
    assert theme.syntax_theme() == "ansi_dark"
    assert PROMPT_STYLE.get_attrs_for_style_str("class:prompt").color == dark_prompt


def test_animation_endpoints_follow_the_active_palette():
    def colors(fragments):
        return {style.removeprefix("fg:") for style, _char in fragments}

    dark_crest = pulse_bullet_fragment(_crest_elapsed())[0]
    dark_text = colors(shimmer_fragments("x" * 40, 0.0))
    apply_theme("light")

    assert pulse_bullet_fragment(_crest_elapsed())[0] == f"fg:{LIGHT_PALETTE['tool']}"
    assert pulse_bullet_fragment(0.0)[0] == f"fg:{LIGHT_PALETTE['pulse_base']}"
    assert LIGHT_PALETTE["shimmer_base"] in colors(shimmer_fragments("x" * 40, 0.0))
    assert dark_crest == f"fg:{DARK_PALETTE['tool']}"
    assert DARK_PALETTE["shimmer_base"] in dark_text


def test_dark_pulse_trough_keeps_the_previous_dimmed_crest():
    # pulse_base replaced "crest × 0.45"; the dark value must reproduce it.
    crest = Color.parse(DARK_PALETTE["tool"]).get_truecolor()
    assert Color.parse(DARK_PALETTE["pulse_base"]).get_truecolor() == tuple(round(c * 0.45) for c in crest)


def test_apply_theme_rejects_unknown_names():
    with pytest.raises(ValueError, match="unknown theme"):
        apply_theme("solarized")
    assert theme.active_theme() == "dark"


def _crest_elapsed() -> float:
    from austere.tui.layout.animation import PULSE_PERIOD

    return PULSE_PERIOD / 2
