"""Terminal ownership, output routing and presentation replacement."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import sys
import threading
from contextlib import asynccontextmanager, contextmanager
from io import TextIOBase
from pathlib import Path

from rich.console import Group
from rich.text import Text

from austere.app.frontend import TASK_TOOL_NAMES, Event, EventKind
from austere.app.replay import ReplayView
from austere.app.session import SessionStatus
from austere.app.views import ResumeHintView, TaskPanelRow
from austere.tui import messages
from austere.tui.blocks.session_status import TaskList, TurnActivity
from austere.tui.console import OutputMargin, get_console, interactive_terminal, terminal_title
from austere.tui.controls.input_app import ReplInputController
from austere.tui.display import get_display
from austere.tui.screens.notices import print_info, print_warning
from austere.tui.stream import print_run_replay, reset_event_stream_v2
from austere.tui.transcript.model import TranscriptBlock, TranscriptStore


class TranscriptOutput(TextIOBase):
    """Serialize incidental stdout/stderr writes onto the UI event loop."""

    def __init__(self, stream, loop: asyncio.AbstractEventLoop, store: TranscriptStore) -> None:
        self.stream, self.loop, self.store = stream, loop, store
        self._lock = threading.Lock()
        self._pending = ""
        self._ready: list[str] = []
        self._routing = True

    def close(self) -> None:
        self._routing = False
        super().close()

    def isatty(self) -> bool:
        return self.stream.isatty()

    @property
    def encoding(self):
        return getattr(self.stream, "encoding", "utf-8")

    def fileno(self) -> int:
        return self.stream.fileno()

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if not self._routing:
            return self.stream.write(text)
        with self._lock:
            self._pending += text
            lines = self._pending.split("\n")
            self._pending = lines.pop()
            self._ready.extend(lines)
        self.loop.call_soon_threadsafe(self.drain)
        return len(text)

    def flush(self) -> None:
        if not self._routing:
            return
        with self._lock:
            if self._pending:
                self._ready.append(self._pending)
                self._pending = ""
        self.loop.call_soon_threadsafe(self.drain)

    def drain(self) -> None:
        with self._lock:
            ready, self._ready = self._ready, []
        for line in ready:
            # Stray writes (third-party prints, child chatter) carry no styling
            # contract: show them plain in the notice tone, not in their colors.
            self.store.append((Text(Text.from_ansi(line).plain, style="muted"),), {})


class NoticeLogHandler(logging.Handler):
    """Render log records as warning notices.

    Never a timestamp, logger name or ANSI. With ``details_in_file`` only the
    message's first line reaches the screen, because the log file keeps the
    full record; without a log file the notice carries the whole message and
    any traceback, since nothing else would. One instance replaces every
    terminal-bound handler, so a record propagating through several of them
    is shown once.
    """

    _FULL = logging.Formatter("%(message)s")

    def __init__(self, loop: asyncio.AbstractEventLoop | None, *, details_in_file: bool) -> None:
        super().__init__(logging.WARNING)
        self._loop = loop
        self._details_in_file = details_in_file
        self._owner = threading.get_ident()
        self._last_record: logging.LogRecord | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if record is self._last_record:
            return
        self._last_record = record
        try:
            if self._details_in_file:
                lines = record.getMessage().strip().splitlines()
                message = lines[0] if lines else record.levelname.lower()
            else:
                message = self._FULL.format(record).strip() or record.levelname.lower()
            if self._loop is None or threading.get_ident() == self._owner:
                print_warning(message)
            else:
                self._loop.call_soon_threadsafe(print_warning, message)
        except Exception:
            self.handleError(record)


def _terminal_handlers() -> list[tuple[logging.Logger, logging.Handler]]:
    streams = {id(sys.stdout), id(sys.stderr), id(sys.__stdout__), id(sys.__stderr__)}
    found = []
    for logger in (logging.getLogger(), *logging.Logger.manager.loggerDict.values()):
        if not isinstance(logger, logging.Logger):
            continue
        for handler in logger.handlers:
            if (
                isinstance(handler, logging.StreamHandler)
                and not isinstance(handler, logging.FileHandler)
                and id(handler.stream) in streams
            ):
                found.append((logger, handler))
    return found


@contextmanager
def notice_logging(*, details_in_file: bool = False):
    """Swap terminal-bound log handlers for the notice handler.

    ``details_in_file`` says a log file holds the full records, so notices
    may shrink to one line; the default keeps every detail on screen. The root
    logger gets the notice handler too, so third-party records never fall
    through to ``logging.lastResort`` (raw stderr). Re-entrant: an inner scope
    inside an active one changes nothing.
    """
    root = logging.getLogger()
    if any(isinstance(handler, NoticeLogHandler) for handler in root.handlers):
        yield
        return
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    notice_handler = NoticeLogHandler(loop, details_in_file=details_in_file)
    replaced = _terminal_handlers()
    for logger, handler in replaced:
        logger.removeHandler(handler)
    hosts = {id(logger): logger for logger, _handler in replaced}
    hosts[id(root)] = root
    for logger in hosts.values():
        logger.addHandler(notice_handler)
    try:
        yield
    finally:
        for logger in hosts.values():
            logger.removeHandler(notice_handler)
        for logger, handler in replaced:
            logger.addHandler(handler)


@contextmanager
def routed_output(store: TranscriptStore, *, details_in_file: bool = False):
    stdout, stderr = sys.stdout, sys.stderr
    loop = asyncio.get_running_loop()
    out, err = TranscriptOutput(stdout, loop, store), TranscriptOutput(stderr, loop, store)
    with notice_logging(details_in_file=details_in_file):
        sys.stdout, sys.stderr = out, err
        try:
            yield
        finally:
            sys.stdout, sys.stderr = stdout, stderr
            out.flush()
            err.flush()
            out.drain()
            err.drain()
            out.close()
            err.close()


class TerminalPresentation:
    def __init__(self, *, log_file: Path | None = None) -> None:
        # Where full log records go; None means the terminal is the only place
        # diagnostics land, so log notices keep their details.
        self.log_file = log_file
        self.store = TranscriptStore()
        self.active = False
        self.opened = False
        self.exit_hint: ResumeHintView | None = None
        self._bootstrap_blocks: tuple[TranscriptBlock, ...] = ()
        self._tasks: tuple[TaskPanelRow, ...] | None = None
        self._status_label = ""

    @property
    def retained(self) -> bool:
        return get_console().transcript is self.store

    def update_task_event(self, event: Event) -> tuple[TaskPanelRow, ...] | None:
        if event.kind is not EventKind.TOOL_CALL_COMPLETED or event.payload.get("name") not in TASK_TOOL_NAMES:
            return None
        metadata = event.payload.get("provider_metadata")
        tasks = metadata.get("tasks") if isinstance(metadata, dict) else None
        if not isinstance(tasks, list):
            return None
        rows = tuple(
            TaskPanelRow(str(task.get("id", "")), str(task.get("status", "")), str(task.get("subject", "")))
            for task in tasks
            if isinstance(task, dict)
        )
        self.update_tasks(rows)
        return rows

    def update_tasks(self, tasks: tuple[TaskPanelRow, ...]) -> None:
        if tasks == self._tasks:
            return
        self._tasks = tasks
        body = (OutputMargin(TaskList(tasks), get_console().output_margin_columns),) if tasks else None
        self.store.set_tail("tasks", body)

    def update_turn_status(self, *, active: bool, elapsed: float) -> None:
        if not self.retained:
            return
        if not active:
            self.store.set_tail("status", None)
            self._status_label = ""
            return
        status = get_display().status_line()
        label = status.label if status is not None else messages.text("display.status.working")
        activity = TurnActivity(label, elapsed)
        body = Group(Text(""), activity) if get_display().owes_transcript_gap() else activity
        self.store.set_tail("status", (body,), content=label != self._status_label)
        self._status_label = label

    def preserve_bootstrap(self) -> None:
        # Startup replay can replace the transcript before the UI gets a frame.
        # Capture only pre-UI notices, not the banner or ordinary chat history.
        self._bootstrap_blocks = tuple(self.store.blocks[: self.store.body_count])

    def finish_bootstrap(self) -> None:
        self._bootstrap_blocks = ()

    @contextmanager
    def output_session(self):
        """Capture bootstrap notices before the alternate screen exists."""
        if not interactive_terminal():
            yield
            return
        console = get_console()
        previous = console.transcript
        console.transcript = self.store
        try:
            with notice_logging(details_in_file=self.log_file is not None):
                yield
        finally:
            console.transcript = previous
            if not self.opened:
                for block in self.store.blocks:
                    objects, options = block.render_inputs()
                    console.print(*objects, margin=False, **options)

    def replace(self, view: ReplayView | None) -> None:
        console = get_console()
        if console.transcript is None:
            if view is not None:
                print_run_replay(view)
            return
        get_display().reset()
        reset_event_stream_v2()
        original = console.transcript
        replacement = TranscriptStore()
        console.transcript = replacement
        try:
            if view is not None:
                print_run_replay(view)
                for block in self._bootstrap_blocks:
                    replacement.append(block.objects, block.options)
            else:
                self.finish_bootstrap()
        finally:
            console.transcript = original
        original.replace(replacement)
        if view is None:
            # A new conversation starts in summaries; a resumed or rolled-back
            # one keeps the reader's mode (D51).
            original.set_expanded(False)
        self._tasks = None
        self._status_label = ""

    def print_exit_hint(self, view: ResumeHintView) -> None:
        if self.active:
            self.exit_hint = view
        else:
            print_exit_hint(view)


def print_exit_hint(view: ResumeHintView) -> None:
    if not view.resumable:
        print_info(messages.text("screens.exit.memory_only", run_id=view.run_id))
        return
    command = subprocess.list2cmdline(list(view.command_argv)) if os.name == "nt" else shlex.join(view.command_argv)
    print_info(messages.text("screens.exit.resume"))
    print_info(command)


def replace_transcript(ui, view: ReplayView | None) -> None:
    ui.presentation.replace(view)
    if ui.session is not None:
        ui.apply_status(ui.session.status())
    elif view is None:
        ui._status["task_panel"] = ()
        ui.presentation.update_tasks(())
    if ui._controller is not None:
        ui._controller.viewport.reset()


def reset_conversation(ui, status: SessionStatus) -> bool:
    if not ui.presentation.retained:
        return False
    ui.presentation.replace(None)
    ui.apply_status(status)
    if ui._controller is not None:
        ui._controller.reset_conversation()
    ui.print_banner(status.model, mcp=status.mcp_enabled, reasoning=status.reasoning)
    if ui._controller is not None:
        ui._controller.viewport.reset()
        ui._controller.invalidate()
    return True


def apply_status(ui, status: SessionStatus) -> None:
    ui._status.update(
        {
            "model": status.model,
            "reasoning": status.reasoning,
            "mcp": status.mcp_enabled,
            "context_tokens": status.context_tokens,
            "context_limit_tokens": status.context_limit_tokens,
            "context_overflow_tokens": status.context_overflow_tokens,
            "task_panel": status.tasks,
            "plan_active": status.plan_active,
        }
    )
    ui.presentation.update_tasks(status.tasks)
    if ui._controller is not None:
        ui._controller.invalidate()


@asynccontextmanager
async def interactive_session(ui, session=None):
    if session is not None:
        ui.bind_session(session)
    if not interactive_terminal():
        yield
        return
    presentation = ui.presentation
    console = get_console()
    previous = console.transcript
    console.transcript = presentation.store
    presentation.preserve_bootstrap()
    controller = None
    try:
        controller = ReplInputController(
            transcript=presentation.store,
            on_first_render=presentation.finish_bootstrap,
            status_row=ui._bottom_toolbar,
            exec_region=ui._exec_region,
            cycle_approval_mode=ui.cycle_approval_mode,
            is_turn_active=lambda: ui._turn_active,
            notify=ui._notify_paste,
            nav_chips=ui._nav_chips,
            panel_task_ids=ui._panel_task_ids,
            request_kill=ui._request_kill,
            background_panel=ui._background_panel,
            open_task_detail=ui._open_task_detail,
            read_tool_output=getattr(session, "read_tool_output", None),
            steer=getattr(session, "accept_steer", None),
        )
        ui._controller = controller
        get_display().set_redraw_hook(controller.invalidate)
        with (
            terminal_title(),
            routed_output(presentation.store, details_in_file=presentation.log_file is not None),
        ):
            try:
                controller.start()
                presentation.active = presentation.opened = True
                yield
            finally:
                try:
                    ui._end_turn()
                finally:
                    ui._stop_live_ticker()
                    await controller.stop()
    finally:
        presentation.active = False
        get_display().set_redraw_hook(None)
        ui._controller = None
        presentation.store.on_change = None
        # After leaving the alternate screen, shutdown diagnostics are ordinary
        # terminal output, not invisible additions to a closed viewport.
        console.transcript = None if previous is presentation.store else previous
    if presentation.exit_hint is not None:
        view, presentation.exit_hint = presentation.exit_hint, None
        print_exit_hint(view)
