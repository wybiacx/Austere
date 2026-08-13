"""单行输出与通知：info/error/blank、后台任务完成气泡（wake notice）。"""

from __future__ import annotations

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.text import Text

from austere.app.views import WakeNoticeView, WakeTaskRow
from austere.tui.console import OUTPUT_MARGIN_COLUMNS, OutputMargin, get_console, without_output_margin
from austere.tui.layout import branch_ruled
from austere.tui.theme import GLYPHS


def print_error(message: str) -> None:
    console = get_console()
    line = Text()
    line.append("error  ", style="danger")
    line.append(message, style="body")
    with without_output_margin(console):
        console.print(line)


def print_info(message: str) -> None:
    console = get_console()
    with without_output_margin(console):
        console.print(Text(message, style="muted"))


_WAKE_COMMAND_LIMIT = 48
_WAKE_COMMAND_MIN = 8


def print_wake_notice(view: WakeNoticeView) -> None:
    """Background-task completion notice: a ● bullet colored by exit status.

    One task is one line. Several tasks become a neutral head line with one
    ⎿ row per task, each row carrying its own exit colour.

    Rendered by the BACKGROUND_TASK_NOTIFIED event handler (live and replay
    alike); the leading gap comes from the handler's transcript-gap flush.
    Always ends on a blank line so the following block never glues onto it.
    """
    console = get_console()
    if not view.tasks:
        print_info("background task finished")
        console.print()
        return

    if len(view.tasks) == 1:
        task = view.tasks[0]
        body: RenderableType = _WakeLine(task, prefix="Background task")
        marker_style = _wake_style(task.exit_code)
    else:
        rows = [
            branch_ruled(_WakeLine(task, prefix="task"), glyph_style=_wake_style(task.exit_code)) for task in view.tasks
        ]
        head = Text(f"{len(view.tasks)} background tasks finished", style="muted", no_wrap=True, overflow="ellipsis")
        body = Group(head, *rows)
        marker_style = "tool"

    with without_output_margin(console):
        console.print(
            OutputMargin(
                body,
                OUTPUT_MARGIN_COLUMNS,
                marker=GLYPHS["response_prefix"],
                marker_style=marker_style,
            )
        )
    console.print()


class _WakeLine:
    """One task's status line, always exactly one row.

    The task's label — the call's explanation, or its command when none was
    recorded — is the only elastic part: it shrinks to whatever the terminal
    leaves after the task id and the exit status, and is dropped entirely
    before the status is touched. Task id and status are fixed, so below
    roughly 52 columns the row still ends in the line-level ellipsis and the
    status is cropped with it — the ● colour stays the width-proof signal.
    """

    def __init__(self, task: WakeTaskRow, *, prefix: str) -> None:
        self.task = task
        self.prefix = prefix

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        sep = f" {GLYPHS['label_sep']} "
        head = f"{self.prefix} '{self.task.task_id}'"
        status = _wake_status_text(self.task.exit_code)
        budget = options.max_width - cell_len(head) - cell_len(status) - 2 * cell_len(sep)

        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(head, style="muted")
        # Same identity as the kill bubble and the panel row: why the task was
        # started outlives the call block that showed the command.
        command = _fit_command(self.task.explanation or self.task.command, budget)
        if command:
            line.append(sep, style="muted")
            line.append(command, style="muted")
        line.append(sep, style="muted")
        line.append(status, style=_wake_style(self.task.exit_code))
        yield line


def _fit_command(command: str, budget: int) -> str:
    text = " ".join((command or "").split())
    limit = min(_WAKE_COMMAND_LIMIT, budget)
    if not text or limit < _WAKE_COMMAND_MIN:
        return ""
    if cell_len(text) <= limit:
        return text
    kept = ""
    for char in text:
        if cell_len(kept) + cell_len(char) > limit - 1:
            break
        kept += char
    return f"{kept}…"


def _wake_status_text(exit_code: int) -> str:
    # POSIX subprocess convention: a negative return code is -signal. Windows
    # exit codes are never negative, so this stays a POSIX-only reading.
    if exit_code < 0:
        return f"killed by signal {abs(exit_code)}"
    return f"exit {exit_code}"


def _wake_style(exit_code: int) -> str:
    return "success" if exit_code == 0 else "danger"


def print_blank() -> None:
    get_console().print()
