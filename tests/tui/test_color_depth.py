from __future__ import annotations

from io import StringIO
from threading import Event

import pytest
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import to_formatted_text
from prompt_toolkit.input import DummyInput
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import FormattedTextControl, Window
from prompt_toolkit.output import ColorDepth, DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.renderer import print_formatted_text
from prompt_toolkit.styles import Style
from rich.text import Text

from austere.tui.blocks import render_review_diff
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.console import OutputMargin
from austere.tui.controls.modal import ModalPanel
from austere.tui.controls.style import PROMPT_STYLE_TRANSFORMATION, prompt_color_depth
from austere.tui.menu_header import capture_menu_header
from austere.tui.theme import PALETTE, apply_theme
from austere.tui.transcript.detail_layout import index_details
from austere.tui.transcript.model import TranscriptBlock, TranscriptStore
from austere.tui.transcript.render import ansi_rows, render_block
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


def _app(kind):
    if kind == "repl":
        return _controller()._app
    control = FormattedTextControl("", focusable=True)
    panel = ModalPanel(Window(control), control, KeyBindings())
    return panel.standalone(input=DummyInput(), output=DummyOutput())


def _row_fragments(rows):
    return [fragment for row in rows for fragment in [*row, ("", "\n")]]


def _print_app_fragments(app, fragments):
    stream = StringIO()
    app.output = Vt100_Output(stream, lambda: Size(rows=24, columns=80), term="xterm-256color")
    with set_app(app):
        print_formatted_text(
            app.output,
            fragments,
            app.style,
            style_transformation=app.style_transformation,
            color_depth=app.color_depth,
        )
    return stream.getvalue()


@pytest.mark.parametrize("kind", ["repl", "modal"])
def test_diff_add_background_stays_green_without_colorterm(clean_color_env, kind):
    app = _app(kind)
    diff = render_review_diff("@@ -1 +1 @@\n-old\n+new\n")
    rows = render_block(TranscriptBlock(0, 0, (diff,), {}), 40)
    ansi = _print_app_fragments(app, _row_fragments(rows))

    assert app.color_depth is ColorDepth.DEPTH_8_BIT
    assert "48;5;22m" in ansi
    assert "48;5;234m" not in ansi
    assert "48;5;52m" in ansi


@pytest.mark.parametrize("surface", ["transcript", "details", "approval"])
@pytest.mark.parametrize("truecolor", [False, True])
def test_diff_surfaces_preserve_background_at_output_depth(clean_color_env, recording_console, surface, truecolor):
    if truecolor:
        clean_color_env.setenv("COLORTERM", "truecolor")
    app = _app("repl")
    text = "@@ -1 +1 @@\n-old\n+" + "new_" * 30 + "\n"
    diff = render_review_diff(text)
    if surface == "transcript":
        rows = render_block(TranscriptBlock(0, 0, (diff,), {}), 40)
        fragments = _row_fragments(rows)
    elif surface == "details":
        source = ExecutionDetails(Text(""), "", "", chunks=(text,), ready=True, body_format="diff")
        layout = index_details(source, OutputMargin(source, 2), 40, Event())
        fragments = _row_fragments(layout.rows())
    else:
        clean_color_env.setattr("austere.tui.menu_header.interactive_terminal", lambda: True)
        recording_console.transcript = TranscriptStore()
        recording_console.width = 40
        fragments = to_formatted_text(capture_menu_header(lambda console: console.print(diff, margin=False)))

    ansi = _print_app_fragments(app, fragments)
    expected = "0b3a0b" if truecolor else "005f00"
    added_rows = [row for row in ansi_rows(ansi) if "new_" in "".join(value for _, value in row)]
    assert len(added_rows) > 1
    style = Style.from_dict({})
    for row in added_rows:
        for token, value in row:
            if value.strip():
                assert style.get_attrs_for_style_str(token).bgcolor == expected
    assert PALETTE["diff_add_bg"] == "#0b3a0b"
    if truecolor:
        assert "48;2;11;58;11m" in ansi
    else:
        assert "48;5;22m" in ansi


@pytest.mark.parametrize(
    ("override", "expected"),
    [("DEPTH_8_BIT", "48;5;22m"), ("DEPTH_24_BIT", "48;2;11;58;11m")],
)
def test_diff_background_respects_explicit_depth(clean_color_env, override, expected):
    clean_color_env.setenv("COLORTERM", "truecolor")
    clean_color_env.setenv("PROMPT_TOOLKIT_COLOR_DEPTH", override)
    ansi = _print_app_fragments(_app("repl"), [("bg:#0b3a0b", "new")])
    assert expected in ansi


def test_diff_background_does_not_override_no_color(clean_color_env):
    clean_color_env.setenv("COLORTERM", "truecolor")
    clean_color_env.setenv("NO_COLOR", "1")
    ansi = _print_app_fragments(_app("repl"), [("bg:#0b3a0b", "new")])
    assert "new" in ansi
    assert "48;" not in ansi
    assert all(not token for row in ansi_rows(ansi) for token, _ in row)


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("depth", list(ColorDepth))
def test_diff_transformation_only_changes_dark_256_background(clean_color_env, theme, depth):
    apply_theme(theme)
    clean_color_env.setenv("PROMPT_TOOLKIT_COLOR_DEPTH", depth.value)
    app = _app("repl")
    style = Style.from_dict({})
    with set_app(app):
        for background in ("#0b3a0b", PALETTE["diff_add_bg"], PALETTE["diff_remove_bg"], PALETTE["highlight_bg"]):
            attrs = style.get_attrs_for_style_str(f"fg:#abcdef bg:{background} bold italic underline reverse")
            expected = (
                attrs._replace(bgcolor="005f00")
                if theme == "dark" and depth == ColorDepth.DEPTH_8_BIT and background == "#0b3a0b"
                else attrs
            )
            assert PROMPT_STYLE_TRANSFORMATION.transform_attrs(attrs) == expected


def test_diff_transformation_cache_tracks_theme_and_resolved_depth(clean_color_env):
    app = _app("repl")
    with set_app(app):
        base = PROMPT_STYLE_TRANSFORMATION.invalidation_hash()
        clean_color_env.setenv("COLORTERM", "truecolor")
        truecolor = PROMPT_STYLE_TRANSFORMATION.invalidation_hash()
        assert truecolor != base
        apply_theme("light")
        assert PROMPT_STYLE_TRANSFORMATION.invalidation_hash() != truecolor
