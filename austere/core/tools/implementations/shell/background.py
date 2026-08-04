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
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from austere.core.tools.contracts.result import ToolResult, ToolResultOutput
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.implementations.shell.runner import _format_output

logger = logging.getLogger(__name__)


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


@dataclass(frozen=True)
class BackgroundTaskExit:
    """Snapshot of one exited background task for completion notification."""

    task_id: str
    command: str
    pid: int
    exit_code: int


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


def _task_status(task: _BackgroundTask) -> str:
    code = task.proc.poll()
    return "running" if code is None else f"exited with code {code}"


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


def read_task_output(
    registry: BackgroundRegistry,
    task_id: str,
    *,
    preserve_full_output: bool,
) -> str | ToolResult:
    """Return output produced since the last read for a background task."""
    task = registry.tasks.get(task_id)
    if task is None:
        return f"Error: unknown background task '{task_id}'"
    owner_error = _check_task_owner(task)
    if owner_error is not None:
        return owner_error
    try:
        with open(task.log_path, encoding="utf-8", errors="replace") as log_file:
            log_file.seek(task.read_offset)
            chunk = log_file.read()
            task.read_offset = log_file.tell()
    except OSError as e:
        return f"Error: {e}"
    status = _task_status(task)
    if status != "running":
        # The model has now seen the exit; the completion reminder must not
        # repeat it.
        task.exit_notified = True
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
