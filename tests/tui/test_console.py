from __future__ import annotations

from rich.control import Control

from austere.tui.console import OUTPUT_MARGIN_COLUMNS, OutputMargin, without_output_margin

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def test_recording_console_indents_visible_output(recording_console):
    recording_console.print("alpha\nbeta")

    assert recording_console.export_text() == f"{_MARGIN}alpha\n{_MARGIN}beta\n"


def test_recording_console_reserves_right_output_margin_for_wrapping(recording_console):
    recording_console.width = 10
    recording_console.print("abcdefgh")

    assert recording_console.export_text() == f"{_MARGIN}abcdef\n{_MARGIN}gh\n"


def test_recording_console_does_not_indent_rich_control_sequences(recording_console):
    recording_console.print(Control())

    assert recording_console.export_text() == ""


def test_recording_console_can_temporarily_disable_output_margin(recording_console):
    with without_output_margin(recording_console):
        recording_console.print("alpha\nbeta")

    assert recording_console.export_text() == "alpha\nbeta\n"


def test_recording_console_does_not_double_wrap_explicit_output_margin(recording_console):
    recording_console.print(OutputMargin("alpha\nbeta", OUTPUT_MARGIN_COLUMNS, marker="●"))

    assert recording_console.export_text() == f"● alpha\n{_MARGIN}beta\n"
