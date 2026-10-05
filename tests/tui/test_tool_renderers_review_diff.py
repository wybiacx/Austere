from __future__ import annotations

from austere.tui.blocks import render_review_diff
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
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
