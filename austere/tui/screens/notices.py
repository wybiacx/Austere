"""单行输出与通知：info/error/blank、后台任务完成气泡（wake notice）。"""

from __future__ import annotations

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.text import Text

from austere.app.views import WakeNoticeView, WakeTaskRow
from austere.tui import messages
from austere.tui.blocks import branch_row
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, count_phrase, truncate
from austere.tui.theme import GLYPHS


def print_error(message: str) -> None:
    console = get_console()
    line = Text()
    line.append(f"{messages.text('screens.notice.error_prefix')}  ", style="danger")
    line.append(message, style="body")
    console.print(line, margin=False)
    _note_notice_printed()


def print_info(message: str) -> None:
    get_console().print(Text(message, style="muted"), margin=False)
    _note_notice_printed()


def _note_notice_printed() -> None:
    """Book the blank a one-line notice owes to whatever prints next.

    These lines are direct prints outside the block/stream protocols, so without
    this the transcript state would still claim it ends on a blank — and the
    next renderer that settles its debt lazily (a screen's `begin_screen`, the
    user echo) would glue onto the notice. That is what put the startup banner
    right under the `sandbox mode unavailable` warning.

    Only the trailing side is booked, never a leading flush: consecutive notice
    lines are meant to pack together.
    """
    get_display().note_transcript_text()


_WAKE_COMMAND_LIMIT = 48
_WAKE_COMMAND_MIN = 8


def print_wake_notice(view: WakeNoticeView) -> None:
    """Background-task completion notice: a ● bullet colored by exit status.

    One task is one line. Several tasks become a neutral head line with one
    ⎿ row per task, each row carrying its own exit colour.

    Rendered by the BACKGROUND_TASK_NOTIFIED event handler (live and replay
    alike). Asymmetric on purpose: the leading gap comes from the handler's own
    transcript-gap flush (it flushes before parsing the payload, which may yield
    no rows at all), so this only closes the block — ending blank-less and owing
    the separating blank to whatever prints next.
    """
    console = get_console()
    if not view.tasks:
        print_info(messages.text("screens.wake.finished"))
        get_display().end_screen()
        return

    if len(view.tasks) == 1:
        task = view.tasks[0]
        body: RenderableType = _WakeLine(task, prefix=messages.text("screens.wake.prefix.single"))
        marker_style = _wake_style(task.exit_code)
    else:
        rows = [
            branch_row(
                _WakeLine(task, prefix=messages.text("screens.wake.prefix.row")), rule_style=_wake_style(task.exit_code)
            )
            for task in view.tasks
        ]
        tasks = count_phrase(len(view.tasks), "background task")
        head_text = messages.text("screens.wake.finished_count", tasks=tasks)
        head = Text(head_text, style="muted", no_wrap=True, overflow="ellipsis")
        body = Group(head, *rows)
        marker_style = "muted"

    console.print(body, marker=GLYPHS["response_prefix"], marker_style=marker_style)
    get_display().end_screen()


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
        sep = LABEL_SEP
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
    return truncate(text, limit)


def _wake_status_text(exit_code: int) -> str:
    # POSIX subprocess convention: a negative return code is -signal. Windows
    # exit codes are never negative, so this stays a POSIX-only reading.
    if exit_code < 0:
        return messages.text("screens.wake.killed_by_signal", signal=abs(exit_code))
    # 跨节复用 `tools.*`：后台任务的退出码与工具块头行的是同一个读数，两处措辞
    # 必须一起变，所以是一条而不是两条。改 `tools.result.exit_code` 会牵动本屏。
    return messages.text("tools.result.exit_code", code=exit_code)


def _wake_style(exit_code: int) -> str:
    return "success" if exit_code == 0 else "danger"


def print_blank() -> None:
    """Separating blank between REPL steps — through the lazy-gap protocol.

    The REPL calls this to close a step (`/approval`, a usage error, the line
    before a turn's output). Printing unconditionally would double the blank a
    screen already owes, and leaving the tail state untouched would make the
    next renderer print a second one — so the debt is settled here, not stacked.
    Nothing is printed when the transcript already ends on a blank.
    """
    get_display().flush_transcript_gap(include_text=True)
