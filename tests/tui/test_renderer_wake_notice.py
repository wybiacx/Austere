from __future__ import annotations

from rich.cells import cell_len

from austere.app.views import WakeNoticeView, WakeTaskRow
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.display import get_display
from austere.tui.screens import print_wake_notice
from austere.tui.screens.notices import _wake_style
from austere.tui.theme import GLYPHS


def test_wake_notice_single_task_is_one_bulleted_line(recording_console):
    task = WakeTaskRow(task_id="b8bb766dc4b2", command="uv run pytest", exit_code=0)
    print_wake_notice(WakeNoticeView(tasks=(task,)))

    # The separating blank is owed, not printed (D21): the notice ends
    # blank-less and the next renderer settles it. The line reads like a tool
    # head (D49); the task id trails while there is room for it.
    assert recording_console.export_text() == (
        f"{GLYPHS['response_prefix']} Bash · uv run pytest · exit 0 · b8bb766dc4b2\n"
    )
    assert get_display().owes_transcript_gap()


def test_wake_notice_reports_signal_termination_instead_of_negative_code(recording_console):
    print_wake_notice(WakeNoticeView(tasks=(WakeTaskRow(task_id="abc", command="npm run dev", exit_code=-9),)))

    output = recording_console.export_text()
    assert "killed by signal 9" in output
    assert "-9" not in output


def test_wake_notice_multiple_tasks_expand_one_branch_row_each(recording_console):
    print_wake_notice(
        WakeNoticeView(
            tasks=(
                WakeTaskRow(task_id="aaa", command="uv run pytest", exit_code=0),
                WakeTaskRow(task_id="bbb", command="npm run dev", exit_code=-9),
                WakeTaskRow(task_id="ccc", command="make build", exit_code=3),
            )
        )
    )

    lines = recording_console.export_text().splitlines()
    assert lines[0] == f"{GLYPHS['response_prefix']} 3 background tasks finished"
    assert [line.strip() for line in lines[1:]] == [
        f"{GLYPHS['sub_item']} Bash · uv run pytest · exit 0 · aaa",
        f"{GLYPHS['sub_item']} Bash · npm run dev · killed by signal 9 · bbb",
        f"{GLYPHS['sub_item']} Bash · make build · exit 3 · ccc",
    ]
    # Rows hang two cells in like every other ⎿ branch (D20) — after the
    # margin the bullet line occupies.
    indent = " " * (OUTPUT_MARGIN_COLUMNS + 2)
    assert all(line.startswith(f"{indent}{GLYPHS['sub_item']} ") for line in lines[1:])


def test_wake_notice_keeps_exit_status_when_the_command_is_too_long(recording_console):
    recording_console.width = 60
    long_command = "npm run dev -- --watch --host 0.0.0.0 --port 5173 --strictPort"

    print_wake_notice(WakeNoticeView(tasks=(WakeTaskRow(task_id="abc", command=long_command, exit_code=0),)))

    lines = recording_console.export_text().splitlines()
    assert lines[1:] == []
    # The id is the first thing to give way; the exit status never does.
    assert "abc" not in lines[0]
    assert lines[0].endswith("exit 0")
    assert all(cell_len(line) <= recording_console.width for line in lines)


def test_wake_notice_without_pending_tasks_falls_back_to_a_plain_line(recording_console):
    print_wake_notice(WakeNoticeView(tasks=()))

    assert recording_console.export_text() == "background task finished\n"
    assert get_display().owes_transcript_gap()


def test_wake_bullet_style_follows_the_exit_code():
    assert _wake_style(0) == "success"
    assert _wake_style(1) == "danger"
    assert _wake_style(-9) == "danger"
