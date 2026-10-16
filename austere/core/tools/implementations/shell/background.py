"""Shared background-task registry for the shell execution servers.

Each platform facade owns one `BackgroundRegistry` instance, so bash and shell
tasks can never cross-contaminate. Process termination is a facade-provided
callable (resolved from the facade's module globals at call time) because the
strategy differs per platform (killpg vs taskkill tree) and must stay
monkeypatchable through the facade namespace.
"""

import atexit
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from austere.core.tools.contracts.result import ToolResult, ToolResultOutput
from austere.core.tools.flow.execution_context import (
    defer_tool_commit,
    emit_tool_output_delta,
    get_tool_execution_context,
    tool_execution_canceled,
)
from austere.core.tools.implementations.shell.runner import (
    OUTPUT_ENCODING_DATA_KEY,
    OUTPUT_ENCODING_HINT,
    OutputEncodingDiagnostics,
    _encoding_result,
    _format_output,
    decode_stream_chunk,
)

logger = logging.getLogger(__name__)

# Cap for the blocking wait of read_task_output. The tool body runs in
# asyncio.to_thread, which cannot be cancelled: a user stop lands only when the
# wait returns, so the cap IS the worst-case stop latency.
MAX_WAIT_SECONDS = 120
_WAIT_POLL_SECONDS = 0.1

# Confirmation grace for a user-initiated kill. Deliberately far below the
# tool path's 5s wait: the caller runs on the UI's worker thread, SIGKILL
# cannot be caught, and the exit watcher thread reaps a straggler.
_USER_KILL_GRACE_SECONDS = 1.0


@dataclass
class _BackgroundTask:
    task_id: str
    command: str
    proc: subprocess.Popen[str]
    log_path: str
    task_dir: str
    # Why the model started this command, for user-facing surfaces (task row,
    # user-kill bubble) that outlive the call block where it was rendered. The
    # command stays the model-facing identity; this never replaces it.
    explanation: str = ""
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
    # The creating tool invocation survives in conversation history. Unlike
    # owner_run_id, it distinguishes tasks discarded by a same-run rollback.
    spawn_invocation_id: str = ""
    # Set by kill_task_for_user before it signals the process; the task is
    # popped at the end of that kill. In between, a death the model observes
    # is the user's kill, never a normal exit (the user-kill notice owns it).
    user_kill_pending: bool = False
    # The agent has been shown this task's end (a delivered completion notice
    # or an output read that saw the exit). Unlike exit_notified, which also
    # marks suppressed exits (unconfirmed model kill, user kill, close), this
    # is what lets observers report each task's end exactly once.
    end_reported: bool = False
    # The model's kill signalled the task but could not confirm its death; a
    # later kill that finds it dead still reports the ending as the agent's.
    agent_kill_requested: bool = False
    warn_invalid_utf8: bool = False


@dataclass(frozen=True)
class BackgroundTaskExit:
    """Snapshot of one exited background task for completion notification."""

    task_id: str
    command: str
    pid: int
    exit_code: int
    explanation: str = ""


@dataclass(frozen=True)
class BackgroundTaskRow:
    """Display snapshot of one still-running background task."""

    task_id: str
    command: str
    elapsed_seconds: float
    explanation: str = ""


@dataclass(frozen=True)
class BackgroundTaskPeek:
    """Display snapshot of one task with the tail of its output.

    `exit_code` is None while the process runs. `lines` is the end of the log
    as it stands, independent of what the agent has already read.
    """

    task_id: str
    command: str
    elapsed_seconds: float
    lines: tuple[str, ...]
    exit_code: int | None = None
    explanation: str = ""


@dataclass(frozen=True)
class UserKillResult:
    """Outcome of a user-initiated kill, for the caller to act on.

    `log_text` is the full log snapshot (from offset 0) taken after the
    process was signalled: the kill reclaims the task dir, so this snapshot
    is the only surviving copy of the output.
    """

    status: Literal["killed", "already_exited", "not_found", "not_owner"]
    command: str = ""
    exit_code: int | None = None
    log_text: str = ""
    explanation: str = ""
    spawn_invocation_id: str = ""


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


def clear_task_exit_listener(listener: Callable[[BackgroundTaskExit], None]) -> None:
    """Uninstall ``listener`` only while it is still the installed one."""
    global _task_exit_listener
    if _task_exit_listener is listener:
        _task_exit_listener = None


def _task_exit_snapshot(task: _BackgroundTask, exit_code: int) -> BackgroundTaskExit:
    return BackgroundTaskExit(
        task_id=task.task_id,
        command=task.command,
        pid=task.proc.pid,
        exit_code=exit_code,
        explanation=task.explanation,
    )


def watch_task_exit(task: _BackgroundTask) -> None:
    """Spawn a daemon waiter thread that fires the exit listener on task exit.

    The waiter is a latency optimization for the caller's wake doorbell; the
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
                    explanation=task.explanation,
                )
            )
    return tuple(rows)


def _log_tail(
    log_path: str, *, max_bytes: int, max_lines: int, final: bool, warn_invalid_utf8: bool = False
) -> tuple[str, ...]:
    """The last `max_lines` lines within the last `max_bytes` of the log.

    A window that starts mid-file drops its first, cut-off line so it never
    opens on half a line or half a character; the end follows
    `decode_stream_chunk`, holding back an unfinished character while the
    writer is alive.
    """
    try:
        with open(log_path, "rb") as log_file:
            size = log_file.seek(0, os.SEEK_END)
            start = max(0, size - max_bytes)
            log_file.seek(start)
            data = log_file.read()
    except OSError:
        return ()
    if start > 0:
        newline = data.find(b"\n")
        data = data[newline + 1 :] if newline >= 0 else b""
    diagnostics = OutputEncodingDiagnostics() if warn_invalid_utf8 else None
    text, _consumed = decode_stream_chunk(data, flush_partial=final, diagnostics=diagnostics)
    text = text.removesuffix("\n")
    lines = tuple(text.split("\n")[-max_lines:]) if text else ()
    if diagnostics is not None and diagnostics.invalid_utf8:
        lines += (OUTPUT_ENCODING_HINT,)
    return lines


def peek_task_output_tail(
    run_id: str, task_id: str, *, max_bytes: int = 16_384, max_lines: int = 40
) -> BackgroundTaskPeek | None:
    """One task visible to ``run_id`` with the tail of its log (pure peek).

    For a frontend detail view. Same ownership rule and pure-peek discipline
    as running_task_rows: it reads the log through a handle of its own and
    never touches `read_offset`, `exit_notified` or `end_reported`, so looking
    at a task can neither consume output the agent has not read nor swallow
    the exit notification it is owed. None when the task is unknown (popped
    by a kill or a drain) or owned by another run.
    """
    now = time.monotonic()
    for registry in list(_REGISTRIES):
        task = registry.tasks.get(task_id)
        if task is None:
            continue
        if task.owner_run_id and task.owner_run_id != run_id:
            return None
        exit_code = task.proc.poll()
        return BackgroundTaskPeek(
            task_id=task.task_id,
            command=task.command,
            elapsed_seconds=max(0.0, now - task.started_at),
            lines=_log_tail(
                task.log_path,
                max_bytes=max_bytes,
                max_lines=max_lines,
                final=exit_code is not None,
                warn_invalid_utf8=task.warn_invalid_utf8,
            ),
            exit_code=exit_code,
            explanation=task.explanation,
        )
    return None


def running_task_count(run_id: str) -> int:
    """How many background tasks visible to ``run_id`` are still running.

    Derived from running_task_rows so the ownership rule and the poll that
    decides "still running" exist exactly once.
    """
    return len(running_task_rows(run_id))


@dataclass(frozen=True)
class BackgroundTaskState:
    """Point-in-time state of one registered task (pure peek, any owner)."""

    task_id: str
    command: str
    owner_run_id: str
    exit_code: int | None
    exit_notified: bool


def _task_state(task: _BackgroundTask) -> BackgroundTaskState:
    return BackgroundTaskState(
        task_id=task.task_id,
        command=task.command,
        owner_run_id=task.owner_run_id,
        exit_code=task.proc.poll(),
        exit_notified=task.exit_notified,
    )


def task_for_invocation(invocation_id: str) -> BackgroundTaskState | None:
    """The task a tool invocation spawned, matched by its spawn_invocation_id."""
    if not invocation_id:
        return None
    for registry in list(_REGISTRIES):
        for task in list(registry.tasks.values()):
            if task.spawn_invocation_id == invocation_id:
                return _task_state(task)
    return None


def terminate_tasks_for_runs(run_ids: Iterable[str]) -> tuple[str, ...]:
    """Terminate still-running tasks owned by ``run_ids`` (embedder close path).

    Unrestricted (empty-owner) tasks and tasks of other runs are left alone:
    the registry is process-wide and may serve other sessions. Blocks for the
    confirmation grace per task — call it off the event loop.
    """
    owners = {run_id for run_id in run_ids if run_id}
    terminated: list[str] = []
    for registry in list(_REGISTRIES):
        for task in list(registry.tasks.values()):
            if task.owner_run_id not in owners or task.proc.poll() is not None:
                continue
            # Same order as kill_task_for_user: suppress before the signal so
            # the exit watcher cannot surface the kill as a normal exit.
            task.exit_notified = True
            registry._terminate(task.proc)
            try:
                task.proc.wait(timeout=_USER_KILL_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            registry.tasks.pop(task.task_id, None)
            shutil.rmtree(task.task_dir, ignore_errors=True)
            terminated.append(task.task_id)
    return tuple(terminated)


def mark_exit_notified(task_ids: Iterable[str]) -> None:
    """Commit delivered completion notices: the agent has now seen these ends."""
    wanted = set(task_ids)
    for registry in list(_REGISTRIES):
        for task in list(registry.tasks.values()):
            if task.task_id in wanted:
                task.exit_notified = True
                task.end_reported = True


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


def _read_new_chunk(
    task: _BackgroundTask,
    offset: int,
    *,
    flush_partial: bool,
    diagnostics: OutputEncodingDiagnostics | None = None,
) -> tuple[str, int]:
    """Log content written since `offset`, plus the offset after it.

    Reads bytes and decodes through the shared boundary-safe decoder, so a
    multi-byte character split across two writes survives the poll that lands
    between them. Deliberately does not touch `task.read_offset`: consumption is
    committed once, at the end of read_task_output, and only if the result
    survives.
    """
    try:
        with open(task.log_path, "rb") as log_file:
            log_file.seek(offset)
            data = log_file.read()
    except FileNotFoundError:
        if _task_registered(task):
            # Not the kill race: the only path that reclaims a log pops the
            # task first, so a missing log under a REGISTERED task is some
            # external cause and must keep erroring like any other OSError.
            raise
        # A user-initiated kill popped the task and reclaimed its dir while a
        # reader was still polling; a missing file is "no new data" — the
        # popped-task check in read_task_output owns the honest ending.
        return "", offset
    chunk, consumed = decode_stream_chunk(data, flush_partial=flush_partial, diagnostics=diagnostics)
    return chunk, offset + consumed


def _task_registered(task: _BackgroundTask) -> bool:
    return any(registry.tasks.get(task.task_id) is task for registry in list(_REGISTRIES))


def _wait_for_task_exit(
    task: _BackgroundTask, budget: float, offset: int, diagnostics: OutputEncodingDiagnostics | None = None
) -> tuple[str, int, bool]:
    """Block until the task exits or `budget` seconds elapse.

    Returns the output read while waiting, the offset after it, and whether the
    wait timed out with the task still running. Output found during the wait is streamed live
    through the same delta channel foreground bash uses, so a frontend tails the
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
        chunk, offset = _read_new_chunk(task, offset, flush_partial=False, diagnostics=diagnostics)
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
    diagnostics = OutputEncodingDiagnostics() if task.warn_invalid_utf8 else None
    try:
        if budget > 0 and task.proc.poll() is None:
            streamed, offset, wait_timed_out = _wait_for_task_exit(task, budget, offset, diagnostics)
        exit_code = task.proc.poll()
        chunk, offset = _read_new_chunk(task, offset, flush_partial=exit_code is not None, diagnostics=diagnostics)
        if exit_code is None:
            exit_code = task.proc.poll()
            if exit_code is not None:
                # Exited while reading: read again past that observation. A dead
                # process writes no more, so this read is complete — without it
                # the last output (and any held-back character) would wait for a
                # read the model has no reason to make, since the status it just
                # saw already said the task was over.
                tail, offset = _read_new_chunk(task, offset, flush_partial=True, diagnostics=diagnostics)
                chunk += tail
        chunk = streamed + chunk
    except OSError as e:
        return f"Error: {e}"
    if tool_execution_canceled():
        # The awaiting caller is gone and this return value is discarded, so
        # commit nothing: the output stays readable for the next read and the
        # exit still owes its notification.
        return f"[background read of task '{task_id}' canceled]"
    if task.user_kill_pending or registry.tasks.get(task_id) is not task:
        # The user killed the task while this read was waiting (the kill may
        # still be snapshotting the log before its pop): the user-kill notice
        # owns the exit story, so commit nothing and say what happened.
        return f"[background task '{task_id}' was terminated by the user]"
    exited = exit_code is not None
    status = _status_text(exit_code)
    if not exited and wait_timed_out:
        # Decorate only the running status: the model must be able to tell
        # "waited and it is still going" from a plain no-wait snapshot.
        status = f"{status} (wait timed out after {budget:g}s)"
    first_exit = exited and not task.end_reported

    def _commit() -> None:
        # Both mutations mean "the model received this": the output is consumed
        # and the exit has been seen, so the completion reminder must not
        # repeat it. They land only if the result reaches the model.
        task.read_offset = offset
        if exited:
            task.exit_notified = True
            task.end_reported = True

    if not defer_tool_commit(_commit):
        _commit()
    if preserve_full_output:
        text = _format_background_output(status, chunk)
        data = {"background_status": status, "output": chunk}
        if diagnostics is not None and diagnostics.invalid_utf8:
            text += f"\n{OUTPUT_ENCODING_HINT}"
            data[OUTPUT_ENCODING_DATA_KEY] = True
        return ToolResult(
            status="ok",
            text=text,
            data=data,
            output=ToolResultOutput(full_text=chunk, background_status=status),
            # Only the read that first shows the model the exit says so
            # structurally; later reads of the same exit are not a new end.
            display_metadata={"background_exit": {"task_id": task_id, "exit_code": exit_code}} if first_exit else {},
        )
    return _encoding_result(_format_output(chunk, "", f"[{status}]"), diagnostics, exit_code=exit_code)


def kill_task(
    registry: BackgroundRegistry,
    task_id: str,
    *,
    terminate: Callable[[subprocess.Popen[str]], None],
    wait_after_terminate: Callable[[subprocess.Popen[str]], bool],
    tool_name: str,
    structured: bool = False,
) -> str | ToolResult:
    """Terminate a background task started with run_in_background.

    `terminate`/`wait_after_terminate` come from the calling facade so its
    module globals stay the source of truth (and stay monkeypatchable).
    With `structured`, a kill that first shows the model the task's end says
    so structurally: ``display_metadata["background_kill"]`` when the agent's
    kill ended it, ``background_exit`` when it had already exited on its own
    (the pop below means no completion notice will follow). The text is the
    same either way.
    """
    task = registry.tasks.get(task_id)
    if task is None:
        return f"Error: unknown background task '{task_id}'"
    owner_error = _check_task_owner(task)
    if owner_error is not None:
        return owner_error
    if task.user_kill_pending:
        # The user's kill is already ending it and will notify the model.
        return f"[background task '{task_id}' was terminated by the user]"
    code_before = task.proc.poll()
    terminate(task.proc)
    wait_after_terminate(task.proc)
    code = task.proc.poll()
    if code is None:
        # Not confirmed dead: keep the task registered so it can be retried,
        # stay visible to the output tool, and still be reaped at exit. The
        # exit was explicitly requested, though — when the process eventually
        # dies it must not come back as a completion notification.
        task.exit_notified = True
        task.agent_kill_requested = True
        return f"[background task '{task_id}' still terminating; retry {tool_name}]"
    # A user kill that started meanwhile owns the ending (and its notice); the
    # pop settles the remaining race, so exactly one side claims the kill.
    if task.user_kill_pending or registry.tasks.pop(task_id, None) is not task:
        return f"[background task '{task_id}' was terminated by the user]"
    # The task is gone from the registry, so its log is no longer reachable via
    # the output tool; reclaim the task dir now instead of waiting for process
    # exit.
    shutil.rmtree(task.task_dir, ignore_errors=True)
    text = f"[killed background task '{task_id}'; exit code {code}]"
    if not structured:
        return text
    if task.end_reported:
        metadata: dict[str, Any] = {}
    elif code_before is None or task.agent_kill_requested:
        metadata = {"background_kill": {"task_id": task_id}}
    else:
        metadata = {"background_exit": {"task_id": task_id, "exit_code": code_before}}
    return ToolResult(status="ok", text=text, data=text, display_metadata=metadata)


def kill_task_for_user(task_id: str, *, caller_run_id: str) -> UserKillResult:
    """Terminate a background task on the user's behalf (no tool context).

    Unlike `kill_task` (the model's tool path, which suppresses the completion
    notification because the model already knows), this path serves a kill the
    MODEL did not ask for: the caller turns the returned data into a user-kill
    notice. Searches every registry so both platform facades are covered, and
    blocks (confirmation grace + file IO) — run it in a worker thread, never
    on the event loop.

    An already-exited task is left completely untouched, so its pending
    completion notification flows instead of a kill notice claiming an exit
    that was not the user's doing.
    """
    if not caller_run_id:
        # Fail closed, like the subagent registry: a caller that cannot prove
        # a run identity cannot own anything.
        return UserKillResult(status="not_owner")
    for registry in list(_REGISTRIES):
        task = registry.tasks.get(task_id)
        if task is None:
            continue
        if task.owner_run_id and task.owner_run_id != caller_run_id:
            return UserKillResult(status="not_owner")
        code = task.proc.poll()
        if code is not None:
            return UserKillResult(status="already_exited", command=task.command, exit_code=code)
        # Suppress BEFORE the signal (kill_task's discipline for unconfirmed
        # terminations): the exit watcher thread rings the wake doorbell the
        # instant the process dies, and an idle session's wake peek can land in
        # the window between the SIGKILL and the pop below — a dead-but-still-
        # registered task would read as a normal exit and deliver a "killed by
        # signal 9" completion notification alongside the user-kill notice.
        task.exit_notified = True
        task.user_kill_pending = True
        # The registry-held callable is the same facade lambda kill_task takes
        # as a parameter (deferring to the facade's module globals, so it
        # stays monkeypatchable); shutdown() terminates through it the same
        # way. No facade is in scope here to pass one explicitly.
        registry._terminate(task.proc)
        try:
            task.proc.wait(timeout=_USER_KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        try:
            diagnostics = OutputEncodingDiagnostics() if task.warn_invalid_utf8 else None
            log_text, _ = _read_new_chunk(task, 0, flush_partial=True, diagnostics=diagnostics)
            if diagnostics is not None and diagnostics.invalid_utf8:
                log_text += f"\n{OUTPUT_ENCODING_HINT}"
        except OSError:
            log_text = ""
        # Pop even when the exit is not confirmed yet: SIGKILL cannot be
        # caught, the popped task can never notify, and the registry root is
        # reaped at process exit. No "still terminating" retry state.
        if registry.tasks.pop(task_id, None) is not task:
            # The model's own kill removed it first and already told the
            # model; this kill must not stash a second, contradicting notice.
            return UserKillResult(status="already_exited", command=task.command, exit_code=task.proc.poll())
        shutil.rmtree(task.task_dir, ignore_errors=True)
        return UserKillResult(
            status="killed",
            command=task.command,
            exit_code=task.proc.poll(),
            log_text=log_text,
            explanation=task.explanation,
            spawn_invocation_id=task.spawn_invocation_id,
        )
    return UserKillResult(status="not_found")
