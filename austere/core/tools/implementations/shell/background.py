"""Shared background-task registry for the shell execution servers.

Each platform facade owns one `BackgroundRegistry` instance, so bash and shell
tasks can never cross-contaminate. Process termination is a facade-provided
callable (resolved from the facade's module globals at call time) because the
strategy differs per platform (killpg vs taskkill tree) and must stay
monkeypatchable through the facade namespace.
"""

import atexit
import logging
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from austere.core.tools.contracts.result import ToolResult, ToolResultOutput
from austere.core.tools.flow.execution_context import (
    defer_tool_commit,
    emit_tool_output_delta,
    get_tool_execution_context,
    tool_execution_canceled,
)
from austere.core.tools.implementations.shell.runner import _format_output, decode_stream_chunk

logger = logging.getLogger(__name__)

# Cap for the blocking wait of read_task_output. The tool body runs in
# asyncio.to_thread, which cannot be cancelled: a user stop lands only when the
# wait returns, so the cap IS the worst-case stop latency.
MAX_WAIT_SECONDS = 120
_WAIT_POLL_SECONDS = 0.1


@dataclass
class _BackgroundTask:
    task_id: str
    command: str
    proc: subprocess.Popen[str]
    log_path: str
    task_dir: str
    read_offset: int = 0
    # Run that created the task. Empty when created outside a tool execution
    # context (direct embedding/tests); such tasks stay unrestricted.
    owner_run_id: str = ""
    # Whether the task's exit has already reached the agent's context — set by
    # the completion reminder provider and by read_task_output when the model
    # reads an exited status. In-process only, like the registry itself.
    exit_notified: bool = False
    # When the task was launched, for the frontend's elapsed display. A default
    # factory rather than a facade argument: both platform facades construct
    # this positionally, and "the moment the record exists" is the same instant
    # as the spawn they wrap it around.
    started_at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class BackgroundTaskExit:
    """Snapshot of one exited background task for completion notification."""

    task_id: str
    command: str
    pid: int
    exit_code: int


@dataclass(frozen=True)
class BackgroundTaskRow:
    """Display snapshot of one still-running background task."""

    task_id: str
    command: str
    elapsed_seconds: float


# Every registry constructed in this process, so notification queries cover
# both platform facades (posix bash / windows shell) without background.py
# importing either facade module (which import this one).
_REGISTRIES: list["BackgroundRegistry"] = []

# Process-global exit listener invoked from waiter threads when a background
# task's process exits. App-layer wiring only; tests must reset it.
_task_exit_listener: Callable[[BackgroundTaskExit], None] | None = None


def set_task_exit_listener(listener: Callable[[BackgroundTaskExit], None] | None) -> None:
    global _task_exit_listener
    _task_exit_listener = listener


def _task_exit_snapshot(task: _BackgroundTask, exit_code: int) -> BackgroundTaskExit:
    return BackgroundTaskExit(
        task_id=task.task_id,
        command=task.command,
        pid=task.proc.pid,
        exit_code=exit_code,
    )


def watch_task_exit(task: _BackgroundTask) -> None:
    """Spawn a daemon waiter thread that fires the exit listener on task exit.

    The waiter is a latency optimization for the app-layer wake doorbell; the
    notification source of truth stays pending_exit_notifications (peek), so a
    missed or spurious fire is harmless. Popen.wait() is safe alongside the
    poll()/terminate calls elsewhere (CPython serializes waitpid internally).
    """

    def _wait_and_notify() -> None:
        try:
            exit_code = task.proc.wait()
        except Exception:
            return
        listener = _task_exit_listener
        if listener is None:
            return
        try:
            listener(_task_exit_snapshot(task, exit_code))
        except Exception:
            # Interpreter shutdown / closed event loop / listener bugs must
            # never surface from a daemon thread.
            logger.debug("background task exit listener failed", exc_info=True)

    threading.Thread(target=_wait_and_notify, daemon=True, name=f"austere-bg-wait-{task.task_id}").start()


def pending_exit_notifications(run_id: str) -> tuple[BackgroundTaskExit, ...]:
    """Exited-but-unnotified tasks visible to ``run_id`` (pure peek, no side effects).

    Ownership mirrors _check_task_owner: tasks with an empty owner_run_id stay
    unrestricted. Registries are iterated over snapshots because tool calls
    mutate the tasks dicts from worker threads.
    """
    pending: list[BackgroundTaskExit] = []
    for registry in list(_REGISTRIES):
        for task in list(registry.tasks.values()):
            if task.exit_notified:
                continue
            if task.owner_run_id and task.owner_run_id != run_id:
                continue
            code = task.proc.poll()
            if code is None:
                continue
            pending.append(_task_exit_snapshot(task, code))
    return tuple(pending)


def running_task_rows(run_id: str) -> tuple[BackgroundTaskRow, ...]:
    """Still-running background tasks visible to ``run_id`` (pure peek).

    Same ownership rule and same pure-peek discipline as
    pending_exit_notifications; the frontend asks so a turn marker can say what
    is still running instead of claiming the work is done, and so the status
    row can show what the session left behind. NOT a notification path — it
    never marks anything and never advances a read offset, so looking at a task
    here can not consume output or swallow the exit notification the model is
    still owed. An exited task simply stops appearing while its exit stays
    pending for the one drain source.
    """
    now = time.monotonic()
    rows: list[BackgroundTaskRow] = []
    for registry in list(_REGISTRIES):
        for task in list(registry.tasks.values()):
            if task.owner_run_id and task.owner_run_id != run_id:
                continue
            if task.proc.poll() is not None:
                continue
            rows.append(
                BackgroundTaskRow(
                    task_id=task.task_id,
                    command=task.command,
                    elapsed_seconds=max(0.0, now - task.started_at),
                )
            )
    return tuple(rows)


def running_task_count(run_id: str) -> int:
    """How many background tasks visible to ``run_id`` are still running.

    Derived from running_task_rows so the ownership rule and the poll that
    decides "still running" exist exactly once.
    """
    return len(running_task_rows(run_id))


def mark_exit_notified(task_ids: Iterable[str]) -> None:
    wanted = set(task_ids)
    for registry in list(_REGISTRIES):
        for task in list(registry.tasks.values()):
            if task.task_id in wanted:
                task.exit_notified = True


class BackgroundRegistry:
    """Registry of background tasks with a stable log root reaped at exit.

    Background tasks outlive the single call that launched them, so they live
    here with a log directory that is not removed until the process exits (or
    the task is killed). The `tasks` dict is mutated only in place — facades
    alias it as `_background_tasks` and rely on object identity.
    """

    def __init__(self, *, terminate: Callable[[subprocess.Popen[str]], None]) -> None:
        self.tasks: dict[str, _BackgroundTask] = {}
        self._root_dir: str | None = None
        self._terminate = terminate
        _REGISTRIES.append(self)

    def root(self) -> str:
        if self._root_dir is None:
            self._root_dir = tempfile.mkdtemp(prefix="austere_bg_")
            atexit.register(self.shutdown)
        return self._root_dir

    def shutdown(self) -> None:
        for task in list(self.tasks.values()):
            self._terminate(task.proc)
        self.tasks.clear()
        if self._root_dir is not None:
            shutil.rmtree(self._root_dir, ignore_errors=True)


def _status_text(exit_code: int | None) -> str:
    """Status line for an already-observed exit code.

    Takes the code rather than the task on purpose: the status a read reports
    must come from the same poll that decided whether the read was complete,
    never from a later one.
    """
    return "running" if exit_code is None else f"exited with code {exit_code}"


def _check_task_owner(task: _BackgroundTask) -> str | None:
    """Return an error message when the caller cannot prove task ownership.

    The registry is process-wide, so without this check any caller holding a
    task id could reach tasks another run started.
    """
    if not task.owner_run_id:
        return None
    ctx = get_tool_execution_context()
    if ctx is None or ctx.run_id != task.owner_run_id:
        return f"Error: background task '{task.task_id}' belongs to another run."
    return None


def _format_background_output(status: str, output: str) -> str:
    return f"status: {status}\noutput:\n{output}"


def _read_new_chunk(task: _BackgroundTask, offset: int, *, flush_partial: bool) -> tuple[str, int]:
    """Log content written since `offset`, plus the offset after it.

    Reads bytes and decodes through the shared boundary-safe decoder, so a
    multi-byte character split across two writes survives the poll that lands
    between them. Deliberately does not touch `task.read_offset`: consumption is
    committed once, at the end of read_task_output, and only if the result
    survives.
    """
    with open(task.log_path, "rb") as log_file:
        log_file.seek(offset)
        data = log_file.read()
    chunk, consumed = decode_stream_chunk(data, flush_partial=flush_partial)
    return chunk, offset + consumed


def _wait_for_task_exit(task: _BackgroundTask, budget: float, offset: int) -> tuple[str, int, bool]:
    """Block until the task exits or `budget` seconds elapse.

    Returns the output read while waiting, the offset after it, and whether the
    wait timed out with the task still running. Output found during the wait is streamed live
    through the same delta channel foreground bash uses, so the TUI tails the
    task while the call blocks; the returned text stays the single observation
    the model sees.

    `Popen.wait(timeout=...)` is safe alongside the always-on `watch_task_exit`
    waiter thread: CPython serializes reaping under `_waitpid_lock` and the
    timeout branch polls instead of blocking on it.

    A cancelled caller ends the wait at the next poll tick; the caller then
    discards everything read here (see read_task_output).
    """
    deadline = time.monotonic() + budget
    streamed: list[str] = []
    while True:
        # The task is still writing, so an incomplete tail waits for the write
        # that completes it rather than becoming a replacement character.
        chunk, offset = _read_new_chunk(task, offset, flush_partial=False)
        if chunk:
            streamed.append(chunk)
            emit_tool_output_delta("combined", chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0 or tool_execution_canceled():
            return "".join(streamed), offset, task.proc.poll() is None
        try:
            task.proc.wait(timeout=min(_WAIT_POLL_SECONDS, remaining))
        except subprocess.TimeoutExpired:
            continue
        return "".join(streamed), offset, False


def read_task_output(
    registry: BackgroundRegistry,
    task_id: str,
    *,
    preserve_full_output: bool,
    wait_seconds: float = 0.0,
) -> str | ToolResult:
    """Return output produced since the last read for a background task.

    With `wait_seconds` > 0 the read blocks until the task exits or the capped
    wait budget elapses. Existence and ownership are settled BEFORE the wait, so
    an unknown or foreign task fails fast instead of holding the turn.

    Nothing in the task is mutated until the very end: consuming the output and
    marking the exit as seen are deferred to the invoker (defer_tool_commit), so
    a caller cancelled anywhere — during the wait or after this body returned —
    loses neither the output nor the exit notification.
    """
    task = registry.tasks.get(task_id)
    if task is None:
        return f"Error: unknown background task '{task_id}'"
    owner_error = _check_task_owner(task)
    if owner_error is not None:
        return owner_error
    offset = task.read_offset
    budget = min(float(wait_seconds), float(MAX_WAIT_SECONDS))
    wait_timed_out = False
    streamed = ""
    try:
        if budget > 0 and task.proc.poll() is None:
            streamed, offset, wait_timed_out = _wait_for_task_exit(task, budget, offset)
        exit_code = task.proc.poll()
        chunk, offset = _read_new_chunk(task, offset, flush_partial=exit_code is not None)
        if exit_code is None:
            exit_code = task.proc.poll()
            if exit_code is not None:
                # Exited while reading: read again past that observation. A dead
                # process writes no more, so this read is complete — without it
                # the last output (and any held-back character) would wait for a
                # read the model has no reason to make, since the status it just
                # saw already said the task was over.
                tail, offset = _read_new_chunk(task, offset, flush_partial=True)
                chunk += tail
        chunk = streamed + chunk
    except OSError as e:
        return f"Error: {e}"
    if tool_execution_canceled():
        # The awaiting caller is gone and this return value is discarded, so
        # commit nothing: the output stays readable for the next read and the
        # exit still owes its notification.
        return f"[background read of task '{task_id}' canceled]"
    exited = exit_code is not None
    status = _status_text(exit_code)
    if not exited and wait_timed_out:
        # Decorate only the running status: the model must be able to tell
        # "waited and it is still going" from a plain no-wait snapshot.
        status = f"{status} (wait timed out after {budget:g}s)"

    def _commit() -> None:
        # Both mutations mean "the model received this": the output is consumed
        # and the exit has been seen, so the completion reminder must not
        # repeat it. They land only if the result reaches the model.
        task.read_offset = offset
        if exited:
            task.exit_notified = True

    if not defer_tool_commit(_commit):
        _commit()
    if preserve_full_output:
        return ToolResult(
            status="ok",
            text=_format_background_output(status, chunk),
            data={"background_status": status, "output": chunk},
            output=ToolResultOutput(full_text=chunk, background_status=status),
        )
    return _format_output(chunk, "", f"[{status}]")


def kill_task(
    registry: BackgroundRegistry,
    task_id: str,
    *,
    terminate: Callable[[subprocess.Popen[str]], None],
    wait_after_terminate: Callable[[subprocess.Popen[str]], bool],
    tool_name: str,
) -> str:
    """Terminate a background task started with run_in_background.

    `terminate`/`wait_after_terminate` come from the calling facade so its
    module globals stay the source of truth (and stay monkeypatchable).
    """
    task = registry.tasks.get(task_id)
    if task is None:
        return f"Error: unknown background task '{task_id}'"
    owner_error = _check_task_owner(task)
    if owner_error is not None:
        return owner_error
    terminate(task.proc)
    wait_after_terminate(task.proc)
    code = task.proc.poll()
    if code is None:
        # Not confirmed dead: keep the task registered so it can be retried,
        # stay visible to the output tool, and still be reaped at exit. The
        # exit was explicitly requested, though — when the process eventually
        # dies it must not come back as a completion notification.
        task.exit_notified = True
        return f"[background task '{task_id}' still terminating; retry {tool_name}]"
    registry.tasks.pop(task_id, None)
    # The task is gone from the registry, so its log is no longer reachable via
    # the output tool; reclaim the task dir now instead of waiting for process
    # exit.
    shutil.rmtree(task.task_dir, ignore_errors=True)
    return f"[killed background task '{task_id}'; exit code {code}]"
