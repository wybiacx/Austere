from __future__ import annotations

from rich.control import Control

from austere.tui.console import without_output_margin


def test_recording_console_indents_visible_output(recording_console):
    recording_console.print("alpha\nbeta")

    assert recording_console.export_text() == " alpha\n beta\n"


def test_recording_console_does_not_indent_rich_control_sequences(recording_console):
    recording_console.print(Control())

    assert recording_console.export_text() == ""


def test_recording_console_can_temporarily_disable_output_margin(recording_console):
    with without_output_margin(recording_console):
        recording_console.print("alpha\nbeta")

    assert recording_console.export_text() == "alpha\nbeta\n"
