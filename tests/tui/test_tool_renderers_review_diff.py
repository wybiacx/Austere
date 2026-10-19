from __future__ import annotations

from austere.tui.blocks import render_review_diff
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.theme import PALETTE
from tests.helpers.tui_tool_renderers import _render_to_text

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def test_review_diff_renders_real_line_numbers(recording_console):
    diff = "--- f (before)\n+++ f (after)\n@@ -10,3 +10,3 @@\n ctx\n-    removed\n+    added\n more\n"
    out = _render_to_text(recording_console, render_review_diff(diff))

    assert "removed" in out
    assert "added" in out
    # Hunk header line numbers are tracked through context/add/remove rows.
    assert "10" in out
    assert "11" in out


def test_review_diff_colors_whole_rows_without_word_emphasis(recording_console):
    # D53: a changed row carries one ground end to end; the changed words are
    # not picked out with a brighter one.
    diff = "@@ -1 +1 @@\n-status = pending\n+status = updated\n"
    table = render_review_diff(diff)
    grounds = {PALETTE["diff_remove_bg"].lower(), PALETTE["diff_add_bg"].lower()}
    seen: set[str] = set()
    for segment in recording_console.render(table, recording_console.options.update_width(40)):
        if segment.style is None or segment.style.bgcolor is None or not segment.text.strip():
            continue
        seen.add(segment.style.bgcolor.triplet.hex)
    assert seen == grounds


def test_review_diff_gutter_and_sign_carry_change_color(recording_console):
    # D60: the line number and +/- read in success/danger; the code keeps the
    # default foreground.
    diff = "@@ -7 +7 @@\n-old\n+new\n"
    lines = recording_console.render_lines(render_review_diff(diff), recording_console.options.update_width(40))
    expected = [("-", "old", PALETTE["danger"].lower()), ("+", "new", PALETTE["success"].lower())]
    assert len(lines) == len(expected)
    for line, (sign, code, color) in zip(lines, expected, strict=True):
        foreground = {
            segment.text.strip(): segment.style.color.triplet.hex if segment.style.color.triplet else None
            for segment in line
            if segment.text.strip()
        }
        assert foreground == {"7": color, sign: color, code: None}


def test_review_diff_wraps_long_lines_without_mixing_gutter(recording_console):
    recording_console.width = 32
    diff = "@@ -1 +1 @@\n-" + ("old_" * 20) + "\n+" + ("new_" * 20)

    out = _render_to_text(recording_console, render_review_diff(diff))
    lines = out.splitlines()

    assert lines[0].startswith(f"{_MARGIN}1 - old_")
    assert lines[1].startswith(f"{_MARGIN}    ")
    assert lines[1][0].isspace()
    assert not lines[1].lstrip().startswith(("-", "+"))
    added = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}1 + new_"))
    assert lines[added + 1].startswith(f"{_MARGIN}    ")
    assert lines[added][0].isspace()
    assert not lines[added + 1].lstrip().startswith(("-", "+"))
