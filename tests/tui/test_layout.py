from __future__ import annotations

from rich.text import Text

from austere.tui.layout import left_ruled


def test_left_ruled_prefixes_every_rendered_line(recording_console):
    recording_console.print(left_ruled(Text("alpha\nbeta\ngamma"), rule_style="left_rule.tool"))

    lines = recording_console.export_text().splitlines()
    assert lines == [" ▎ alpha", " ▎ beta", " ▎ gamma"]


def test_left_ruled_prefixes_wrapped_lines(recording_console):
    recording_console.width = 12
    recording_console.print(left_ruled(Text("alpha beta gamma"), rule_style="left_rule.tool"))

    lines = recording_console.export_text().splitlines()
    assert len(lines) > 1
    assert all(line.startswith(" ▎ ") for line in lines)
