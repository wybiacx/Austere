"""单行输出与通知：info/error/blank、后台任务完成气泡（wake notice）。"""

from __future__ import annotations

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.text import Text

from austere.app.notices import NoticeView
from austere.app.views import WakeNoticeView, WakeTaskRow
from austere.tui import messages
from austere.tui.blocks import branch_row
from austere.tui.console import create_console, get_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, count_phrase, display_tool_name, truncate
from austere.tui.theme import GLYPHS


def print_error(message: str) -> None:
    get_console().print(_prefixed_line("screens.notice.error_prefix", "danger", message), margin=False)
    _note_notice_printed()


def print_warning(message: str) -> None:
    """One-line warning in the notice grammar (log records routed by the session)."""
    get_console().print(_prefixed_line("screens.notice.warning_prefix", "warning", message), margin=False)
    _note_notice_printed()


def print_info(message: str) -> None:
    get_console().print(Text(message, style="muted"), margin=False)
    _note_notice_printed()


def print_notice(view: NoticeView) -> None:
    """App-issued notice: wording from `notice.<code>`, style from its level."""
    message = messages.text(f"notice.{view.code}", **view.params)
    if view.level == "error":
        print_error(message)
    else:
        print_info(message)


def print_fatal(message: str) -> None:
    """Error line for the CLI's last word, after the terminal session is gone.

    Goes to stderr like any fatal diagnostic, in the same error-notice grammar.
    """
    create_console(stderr=True).print(_prefixed_line("screens.notice.error_prefix", "danger", message), margin=False)


def _prefixed_line(prefix_key: str, prefix_style: str, message: str) -> Text:
    line = Text()
    line.append(f"{messages.text(prefix_key)}  ", style=prefix_style)
    line.append(message, style="body")
    return line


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
        body: RenderableType = _WakeLine(task)
        marker_style = _wake_style(task.exit_code)
    else:
        rows = [branch_row(_WakeLine(task), rule_style=_wake_style(task.exit_code)) for task in view.tasks]
        tasks = count_phrase(len(view.tasks), "background task")
        head_text = messages.text("screens.wake.finished_count", tasks=tasks)
        head = Text(head_text, style="muted", no_wrap=True, overflow="ellipsis")
        body = Group(head, *rows)
        marker_style = "muted"

    console.print(body, marker=GLYPHS["response_prefix"], marker_style=marker_style)
    get_display().end_screen()


class _WakeLine:
    """One task's status line, always exactly one row, in the tool-head
    grammar (D49): `Bash · <label> · exit N`.

    The label — the call's explanation, or its command when none was recorded
    — is the elastic part: it shrinks to whatever the terminal leaves after
    the tool name and the exit status, and is dropped before the status is
    touched. The task id trails in the quietest style while there is room, so
    the line can still be matched against the model's own messages; it is the
    first thing to go. Below roughly 30 columns the row ends in the line-level
    ellipsis — the ● colour stays the width-proof signal.
    """

    def __init__(self, task: WakeTaskRow) -> None:
        self.task = task

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        sep = LABEL_SEP
        name = display_tool_name("bash")
        status = _wake_status_text(self.task.exit_code)
        budget = options.max_width - cell_len(name) - cell_len(status) - 2 * cell_len(sep)
        task_id = f"{sep}{self.task.task_id}" if self.task.task_id else ""
        label_source = self.task.explanation or self.task.command
        # The id only rides along when the label keeps its full (capped) width.
        label_want = min(_WAKE_COMMAND_LIMIT, cell_len(" ".join(label_source.split())))
        if task_id and budget - cell_len(task_id) >= label_want:
            budget -= cell_len(task_id)
        else:
            task_id = ""

        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(name, style="label.tool")
        # Same identity as the kill bubble and the panel row: why the task was
        # started outlives the call block that showed the command.
        command = _fit_command(label_source, budget)
        if command:
            line.append(sep, style="muted")
            line.append(command, style="muted")
        line.append(sep, style="muted")
        line.append(status, style=_wake_style(self.task.exit_code))
        if task_id:
            line.append(task_id, style="subtle")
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
