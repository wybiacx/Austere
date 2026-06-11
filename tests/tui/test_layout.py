from __future__ import annotations

from rich.text import Text

from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.layout import left_ruled

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def test_left_ruled_prefixes_every_rendered_line(recording_console):
    recording_console.print(left_ruled(Text("alpha\nbeta\ngamma"), rule_style="left_rule.tool"))

    lines = recording_console.export_text().splitlines()
    assert lines == [f"{_MARGIN}▎ alpha", f"{_MARGIN}▎ beta", f"{_MARGIN}▎ gamma"]


def test_left_ruled_prefixes_wrapped_lines(recording_console):
    recording_console.width = 12
    recording_console.print(left_ruled(Text("alpha beta gamma"), rule_style="left_rule.tool"))

    lines = recording_console.export_text().splitlines()
    assert len(lines) > 1
    assert all(line.startswith(f"{_MARGIN}▎ ") for line in lines)
