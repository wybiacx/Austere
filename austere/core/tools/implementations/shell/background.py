"""Shared background-task registry for the shell execution servers.

Each platform facade owns one `BackgroundRegistry` instance, so bash and shell
tasks can never cross-contaminate. Process termination is a facade-provided
callable (resolved from the facade's module globals at call time) because the
strategy differs per platform (killpg vs taskkill tree) and must stay
monkeypatchable through the facade namespace.
"""

import atexit
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass

from austere.core.tools.contracts.result import ToolResult, ToolResultOutput
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.implementations.shell.runner import _format_output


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
        # stay visible to the output tool, and still be reaped at exit.
        return f"[background task '{task_id}' still terminating; retry {tool_name}]"
    registry.tasks.pop(task_id, None)
    # The task is gone from the registry, so its log is no longer reachable via
    # the output tool; reclaim the task dir now instead of waiting for process
    # exit.
    shutil.rmtree(task.task_dir, ignore_errors=True)
    return f"[killed background task '{task_id}'; exit code {code}]"
