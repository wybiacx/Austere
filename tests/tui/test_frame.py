"""The docked-panel frame (controls/frame.py, D47)."""

from __future__ import annotations

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.input import DummyInput
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.utils import get_cwidth

from austere.tui.controls.frame import (
    bottom_border,
    fit_legend,
    framed,
    top_border,
)
from austere.tui.controls.style import PROMPT_STYLE
from austere.tui.theme import GLYPHS
from tests.helpers.tui_snapshot.harness import SizedDummyOutput, render_app_grid


def _text(fragments) -> str:
    return "".join(text for _style, text, *_rest in fragments)


def _grid(container, columns: int, rows: int) -> list[str]:
    app = Application(
        layout=Layout(container),
        style=PROMPT_STYLE,
        input=DummyInput(),
        output=SizedDummyOutput(columns, rows),
    )
    return render_app_grid(app, columns=columns, rows=rows)


def _body(*lines: str) -> Window:
    return Window(FormattedTextControl("\n".join(lines)), dont_extend_height=True)


def test_top_border_fills_the_width_and_carries_the_title():
    line = _text(top_border(30, "Background commands", mode="box", border="class:frame.border"))
    assert get_cwidth(line) == 30
    assert line.startswith(f"{GLYPHS['frame_top_left']}{GLYPHS['section_rule']} Background commands ")
    assert line.endswith(GLYPHS["frame_top_right"])


def test_top_border_clips_a_wide_cjk_title_by_cells():
    line = _text(top_border(20, "对比两份回放产物的差异并列出不一致的块", mode="box", border=""))
    assert get_cwidth(line) == 20
    assert GLYPHS["ellipsis"] in line
    assert line.endswith(GLYPHS["frame_top_right"])


def test_top_border_shrinks_the_title_name_before_its_details():
    title = [("class:frame.title", "a very long task label " * 4), ("class:frame.title.detail", " · running · 12s")]
    line = _text(top_border(40, title, mode="box", border=""))
    assert get_cwidth(line) == 40
    assert f"{GLYPHS['ellipsis']} · running · 12s " in line
    # Details too wide even after the name is down to its ellipsis: clipped
    # from the end, the name's ellipsis kept.
    line = _text(top_border(12, title, mode="box", border=""))
    assert get_cwidth(line) == 12
    assert line.startswith(f"{GLYPHS['frame_top_left']}{GLYPHS['section_rule']} {GLYPHS['ellipsis']} · ")


def test_tail_fit_keeps_the_title_name_and_clips_its_details():
    # Approval titles (D53): the tool name stays, the target clips from the end.
    title = [("class:frame.title", "Update"), ("class:frame.title.detail", " · /a/very/long/path/to/config.toml")]
    line = _text(top_border(30, title, mode="box", border="", title_fit="tail"))
    assert get_cwidth(line) == 30
    assert line.startswith(f"{GLYPHS['frame_top_left']}{GLYPHS['section_rule']} Update · /a/")
    assert GLYPHS["ellipsis"] in line
    assert line.endswith(GLYPHS["frame_top_right"])
    fitting = _text(top_border(60, title, mode="box", border="", title_fit="tail"))
    assert "Update · /a/very/long/path/to/config.toml " in fitting


def test_title_mode_is_a_bare_full_width_rule():
    line = _text(top_border(24, "Plan", mode="title", border=""))
    assert get_cwidth(line) == 24
    assert line.startswith(GLYPHS["section_rule"] * 2 + " Plan ")
    assert GLYPHS["frame_top_left"] not in line and GLYPHS["frame_top_right"] not in line


def test_legend_drops_items_before_the_last_and_keeps_escape():
    items = [("↑↓", "select"), ("enter", "open"), ("x", "kill"), ("←→", "switch"), ("esc", "close")]
    assert _text(fit_legend(items, 80)) == "↑↓ select · enter open · x kill · ←→ switch · esc close"
    narrow = _text(fit_legend(items, 30))
    assert narrow.endswith("esc close")
    assert get_cwidth(narrow) <= 30
    assert _text(fit_legend(items, 9)) == "esc close"


def test_legend_keys_and_actions_carry_their_own_styles():
    styles = {style for style, _text_ in fit_legend([("esc", "close"), "plain note"], 80)}
    assert {"class:frame.legend.key", "class:frame.legend"} <= styles


def test_bottom_border_puts_note_left_and_legend_right():
    line = _text(bottom_border(40, [("esc", "close")], "↓ 2 more", mode="box", border=""))
    assert get_cwidth(line) == 40
    assert line.startswith(f"{GLYPHS['frame_bottom_left']}{GLYPHS['section_rule']} ↓ 2 more ")
    assert line.endswith(f" esc close {GLYPHS['section_rule']}{GLYPHS['frame_bottom_right']}")


def test_framed_box_wraps_the_body_with_rounded_corners_and_sides():
    grid = _grid(framed(_body("row one", "row two"), title="Title", legend=[("esc", "close")]), 40, 12)
    assert grid[0].startswith(GLYPHS["frame_top_left"]) and grid[0].endswith(GLYPHS["frame_top_right"])
    assert grid[1] == f"{GLYPHS['frame_side']} row one".ljust(39) + GLYPHS["frame_side"]
    assert grid[2].startswith(f"{GLYPHS['frame_side']} row two")
    assert grid[3].startswith(GLYPHS["frame_bottom_left"]) and grid[3].endswith(GLYPHS["frame_bottom_right"])
    assert "esc close" in grid[3]


def test_framed_steps_down_to_title_mode_on_a_small_terminal():
    for columns, rows in ((36, 12), (60, 8)):
        grid = _grid(framed(_body("row one"), title="Title", legend=[("esc", "close")]), columns, rows)
        assert grid[0].startswith(GLYPHS["section_rule"] * 2 + " Title ")
        assert grid[1] == "row one"
        assert grid[2] == "  esc close"
        assert not any(GLYPHS["frame_side"] in line for line in grid)


def test_framed_title_mode_without_a_legend_has_no_bottom_row():
    grid = _grid(framed(_body("row one"), title="Plan", mode="title"), 60, 20)
    assert grid == [grid[0], "row one"]


def test_framed_reads_callables_at_render_time():
    state = {"title": "first", "danger": False}
    container = framed(
        _body("row"),
        title=lambda: state["title"],
        border_style=lambda: "class:frame.border.danger" if state["danger"] else "class:frame.border",
    )
    assert " first " in _grid(container, 40, 12)[0]
    state["title"] = "second"
    assert " second " in _grid(container, 40, 12)[0]


def test_framed_steps_aside_entirely_when_even_the_rules_do_not_fit():
    grid = _grid(framed(_body("row one"), title="Title", legend=[("esc", "close")]), 40, 3)
    assert grid == ["row one"]


def test_framed_select_panel_moves_title_and_legend_onto_the_frame():
    from austere.tui.controls.select import build_select_panel

    panel = build_select_panel("select model", [("a", "alpha"), ("b", "beta")], framed=True)
    grid = _grid(panel.container, 60, 20)
    assert grid[0].startswith(f"{GLYPHS['frame_top_left']}{GLYPHS['section_rule']} select model ")
    assert "1-2 / enter confirm · esc cancel" in grid[-1]
    body = "\n".join(grid[1:-1])
    # Neither the title nor the hint is repeated inside the menu.
    assert "select model" not in body and "esc cancel" not in body
    assert grid[-2].strip(f" {GLYPHS['frame_side']}").endswith("beta")


@pytest.mark.asyncio
async def test_framed_input_panel_titles_the_frame_with_its_label():
    from austere.tui.controls.modal import input_panel

    panel = input_panel("feedback ", allow_rollback_shortcut=False, framed=True, hint="enter submit")
    panel.focus.buffer.text = "more retries"
    grid = _grid(panel.container, 60, 20)
    assert " feedback " in grid[0]
    assert grid[1].startswith(f"{GLYPHS['frame_side']} {GLYPHS['prompt_prefix']} more retries")
    assert "enter submit" in grid[2]
