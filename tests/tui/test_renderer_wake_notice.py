from __future__ import annotations

from rich.cells import cell_len

from austere.app.views import WakeNoticeView, WakeTaskRow
from austere.tui.renderer import (
    _wake_style,
    print_wake_notice,
)
from austere.tui.theme import GLYPHS


def test_wake_notice_single_task_is_one_bulleted_line(recording_console):
    task = WakeTaskRow(task_id="b8bb766dc4b2", command="uv run pytest", exit_code=0)
    print_wake_notice(WakeNoticeView(tasks=(task,)))

    # The trailing blank separates the notice from the wake turn's first block.
    assert recording_console.export_text() == (
        f"{GLYPHS['response_prefix']} Background task 'b8bb766dc4b2' · uv run pytest · exit 0\n\n"
    )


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
        f"{GLYPHS['sub_item']} task 'aaa' · uv run pytest · exit 0",
        f"{GLYPHS['sub_item']} task 'bbb' · npm run dev · killed by signal 9",
        f"{GLYPHS['sub_item']} task 'ccc' · make build · exit 3",
        "",
    ]


def test_wake_notice_keeps_exit_status_when_the_command_is_too_long(recording_console):
    recording_console.width = 60
    long_command = "npm run dev -- --watch --host 0.0.0.0 --port 5173 --strictPort"

    print_wake_notice(WakeNoticeView(tasks=(WakeTaskRow(task_id="abc", command=long_command, exit_code=0),)))

    lines = recording_console.export_text().splitlines()
    assert lines[1:] == [""]
    assert "'abc'" in lines[0]
    assert lines[0].endswith("exit 0")
    assert all(cell_len(line) <= recording_console.width for line in lines)


def test_wake_notice_without_pending_tasks_falls_back_to_a_plain_line(recording_console):
    print_wake_notice(WakeNoticeView(tasks=()))

    assert recording_console.export_text() == "background task finished\n\n"


def test_wake_bullet_style_follows_the_exit_code():
    assert _wake_style(0) == "success"
    assert _wake_style(1) == "danger"
    assert _wake_style(-9) == "danger"
