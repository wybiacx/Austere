"""
First-party Windows shell command execution implementation.

Two modes:
  sandbox: unsupported on Windows because this server does not provide OS-level
        network/process isolation.
  host: Works in --workspace directory, with the full user environment (opt
        into restriction with minimal_env), command blocklist, and
        process-tree timeout cleanup.

The command blocklist is a hard red line for disk/boot/backup destruction,
mounting, and privilege escalation. It is NOT a security boundary: this server
is host-only with no OS-level isolation, so the only real control is
per-command human approval — keep approval manual.

"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from typing import TypeVar

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.implementations.shell.background import (
    BackgroundRegistry,
    _BackgroundTask,
    kill_task,
    read_task_output,
    watch_task_exit,
)
from austere.core.tools.implementations.shell.guard_windows import (
    PathOps,
    _canonical_default,
    _normalize_workspace_paths,
    _path_lexists_default,
)
from austere.core.tools.implementations.shell.guard_windows import (
    _check_blocked as _check_blocked,
)
from austere.core.tools.implementations.shell.guard_windows import (
    _check_remove_targets as _guard_check_remove_targets,
)
from austere.core.tools.implementations.shell.runner import (
    _MAX_OUTPUT_CHARS as _MAX_OUTPUT_CHARS,
)
from austere.core.tools.implementations.shell.runner import (
    _TERMINATION_GRACE_SECONDS,
    _wait_after_terminate,
    run_foreground,
)
from austere.core.tools.implementations.shell.runner import (
    _format_output as _format_output,
)
from austere.core.tools.implementations.shell.state import (
    _ExecutionState,
)
from austere.core.tools.implementations.shell.state import (
    _windows_default_state as _default_state,
)
from austere.core.tools.implementations.shell.state import (
    _windows_state_var as _state_var,
)

T = TypeVar("T")


class WindowsExecutionToolset:
    """Bound first-party Windows execution tools with per-provider state."""

    def __init__(
        self,
        *,
        mode: str = "host",
        workspace: list[str] | None = None,
        minimal_env: bool = False,
        env_allow: list[str] | None = None,
        backend: str = "auto",
        preserve_full_output: bool = False,
    ) -> None:
        self._state = _ExecutionState()
        _apply_config(
            self._state,
            mode=mode,
            workspace=workspace,
            minimal_env=minimal_env,
            env_allow=env_allow,
            backend=backend,
            preserve_full_output=preserve_full_output,
        )

    def _call(self, func: Callable[..., T], *args, **kwargs) -> T:
        token = _state_var.set(self._state)
        try:
            return func(*args, **kwargs)
        finally:
            _state_var.reset(token)

    def shell(
        self, command: str, explanation: str, timeout: int = 30, run_in_background: bool = False
    ) -> str | ToolResult:
        return self._call(
            shell,
            command=command,
            explanation=explanation,
            timeout=timeout,
            run_in_background=run_in_background,
        )

    def shell_output(self, task_id: str, wait: int = 0) -> str | ToolResult:
        return self._call(shell_output, task_id=task_id, wait=wait)

    def shell_kill(self, task_id: str) -> str | ToolResult:
        return shell_kill(task_id, structured=True)


def _apply_config(
    state: _ExecutionState,
    *,
    mode: str = "host",
    workspace: list[str] | None = None,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    backend: str = "auto",
    preserve_full_output: bool = False,
) -> None:
    if mode != "host":
        raise RuntimeError("shell tool only supports host mode on Windows")
    if not workspace:
        raise ValueError("workspace is required for shell host mode")

    state.mode = mode
    state.minimal_env = minimal_env
    state.env_allow = list(env_allow or [])
    state.backend = backend
    state.preserve_full_output = bool(preserve_full_output)
    state.workspace = _normalize_workspace_paths(workspace)

    if "TMP" not in os.environ:
        os.environ["TMP"] = tempfile.gettempdir()
    if "TEMP" not in os.environ:
        os.environ["TEMP"] = tempfile.gettempdir()


def configure(
    *,
    mode: str = "host",
    workspace: list[str] | None = None,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    backend: str = "auto",
    preserve_full_output: bool = False,
) -> None:
    _apply_config(
        _default_state,
        mode=mode,
        workspace=workspace,
        minimal_env=minimal_env,
        env_allow=env_allow,
        backend=backend,
        preserve_full_output=preserve_full_output,
    )


_DEFAULT_WHITELIST = frozenset(
    {
        "ALLUSERSPROFILE",
        "APPDATA",
        "COMSPEC",
        "HOMEDRIVE",
        "HOMEPATH",
        "LANG",
        "LOCALAPPDATA",
        "NODE_PATH",
        "PATH",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PSMODULEPATH",
        "PYTHONPATH",
        "PYTHONUNBUFFERED",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USER",
        "USERNAME",
        "USERPROFILE",
        "VIRTUAL_ENV",
        "WINDIR",
    }
)

_MAX_TIMEOUT_HOST = 600


def _build_env(cwd: str, runtime_dir: str | None = None) -> dict[str, str]:
    state = _state_var.get()
    if state.minimal_env:
        env = {k: v for k, v in os.environ.items() if k.upper() in _DEFAULT_WHITELIST or k in state.env_allow}
    else:
        # This server is host-only, and host mode inherits the full user
        # environment: env filtering is not a security boundary (any approved
        # command can read .env anyway), and stripping DATABASE_URL/*_TOKEN
        # style dev config silently breaks real workflows. Opt into
        # restriction with minimal_env. The cost: secrets can reach LLM
        # context via commands like `set` — per-command approval remains the
        # real control.
        env = dict(os.environ)

    env["PYTHONIOENCODING"] = "utf-8"
    env["PWD"] = cwd
    runtime_dir = runtime_dir or tempfile.gettempdir()
    tmp_dir = os.path.join(runtime_dir, "tmp")
    tool_cache_dir = os.path.join(runtime_dir, "cache")
    for path in (tmp_dir, tool_cache_dir):
        os.makedirs(path, exist_ok=True)

    if "USERPROFILE" not in env:
        env["USERPROFILE"] = os.path.expanduser("~")
    if "HOME" not in env:
        env["HOME"] = env["USERPROFILE"]

    env["TEMP"] = tmp_dir
    env["TMP"] = tmp_dir
    env["TIKTOKEN_CACHE_DIR"] = os.path.join(tool_cache_dir, "tiktoken")
    env["DATA_GYM_CACHE_DIR"] = os.path.join(tool_cache_dir, "tiktoken")
    if "PATH" not in env:
        env["PATH"] = os.environ.get("PATH", r"C:\Windows\System32;C:\Windows")
    return env


_canonical = _canonical_default
_path_lexists = _path_lexists_default


def _path_ops() -> PathOps:
    # Built per call so monkeypatched _canonical/_path_lexists take effect.
    return PathOps(canonical=_canonical, lexists=_path_lexists)


def _check_remove_targets(command: str, roots: list[str]) -> None:
    _guard_check_remove_targets(command, roots, _path_ops())


def _select_backend(backend: str) -> str:
    if backend != "auto":
        return backend
    if shutil.which("pwsh"):
        return "powershell"
    if shutil.which("powershell.exe"):
        return "powershell"
    return "cmd"


def _command_argv(command: str) -> list[str]:
    backend = _select_backend(_state_var.get().backend)
    if backend == "powershell":
        executable = shutil.which("pwsh") or shutil.which("powershell.exe") or "powershell.exe"
        return [
            executable,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ]

    executable = os.environ.get("COMSPEC") or "cmd.exe"
    return [executable, "/d", "/s", "/c", command]


def _prepare_launch(command: str, cwd: str, runtime_dir: str) -> tuple[list[str], dict[str, str], dict]:
    env = _build_env(cwd, runtime_dir=runtime_dir)
    payload = os.path.join(runtime_dir, "command.json")
    with open(payload, "x", encoding="utf-8") as stream:
        json.dump(_command_argv(command), stream, ensure_ascii=True)
    bootstrap = os.path.join(os.path.dirname(__file__), "windows_bootstrap.py")
    argv = [sys.executable, "-I", "-S", bootstrap, payload]
    extra: dict = {"shell": False}
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        extra.update(creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
    return argv, env, extra


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=_TERMINATION_GRACE_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if proc.poll() is None:
        proc.kill()


# Termination goes through a lambda so the facade global stays the source of
# truth (monkeypatchable) even for the atexit shutdown path.
_background_registry = BackgroundRegistry(terminate=lambda proc: _terminate_process_tree(proc))
_background_tasks = _background_registry.tasks


def _run_background(command: str, explanation: str, state: _ExecutionState) -> str:
    task_id = uuid.uuid4().hex[:12]
    task_dir = os.path.join(_background_registry.root(), task_id)
    os.makedirs(task_dir, exist_ok=True)
    cwd = state.workspace[0]
    log_path = os.path.join(task_dir, "output.log")
    try:
        argv, env, popen_extra = _prepare_launch(command, cwd, task_dir)
        # Force unbuffered Python output so shell_output sees logs promptly
        # instead of waiting for the child's full stdout buffer to flush.
        env["PYTHONUNBUFFERED"] = "1"
        with open(log_path, "w", encoding="utf-8", errors="replace") as log_file:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=cwd,
                env=env,
                **popen_extra,
            )
    except Exception as exc:
        shutil.rmtree(task_dir, ignore_errors=True)
        return f"Error: {exc}"
    ctx = get_tool_execution_context()
    task = _BackgroundTask(
        task_id,
        command,
        proc,
        log_path,
        task_dir,
        explanation=explanation,
        owner_run_id=ctx.run_id if ctx is not None else "",
        spawn_invocation_id=ctx.invocation_id if ctx is not None else "",
        warn_invalid_utf8=True,
    )
    _background_tasks[task_id] = task
    watch_task_exit(task)
    return (
        f"[started background task '{task_id}' (pid {proc.pid})]\n"
        f"command: {command}\n"
        f"Use shell_output with task_id='{task_id}' to read new output, "
        f"or shell_kill with task_id='{task_id}' to stop it. "
        f"You will be notified automatically when this task exits — do not "
        f"poll shell_output in a loop just to wait for completion; if you must have "
        f"the result before continuing, call shell_output once with wait=<seconds>."
    )


def shell_output(task_id: str, wait: int = 0) -> str | ToolResult:
    """Return output produced since the last read for a background task.

    With `wait` > 0 the call blocks until the task exits or `wait` seconds
    elapse (capped at MAX_WAIT_SECONDS), streaming output live meanwhile.
    """
    state = _state_var.get()
    return read_task_output(
        _background_registry,
        task_id,
        preserve_full_output=state.preserve_full_output,
        wait_seconds=wait,
    )


def shell_kill(task_id: str, *, structured: bool = False) -> str | ToolResult:
    """Terminate a background task started with run_in_background."""
    return kill_task(
        _background_registry,
        task_id,
        terminate=_terminate_process_tree,
        wait_after_terminate=_wait_after_terminate,
        tool_name="shell_kill",
        structured=structured,
    )


def shell(command: str, explanation: str, timeout: int = 30, run_in_background: bool = False) -> str | ToolResult:
    """Execute a Windows shell command and capture stdout, stderr, and exit code.

    Host mode runs in the configured workspace directory with a restricted
    environment and a safety blocklist.

    Args:
        command: Shell command to execute.
        explanation: One short sentence stating why this command is being run.
            Shown to the user during approval. Required.
        timeout: Maximum execution time in seconds (default 30, max 600 host).
        run_in_background: If true, start the command and return a task id
            immediately instead of waiting. Read its output with shell_output and
            stop it with shell_kill. Use this for long-running processes such as
            dev servers and watchers.
    """
    if not command or not command.strip():
        return "Error: empty command"
    if not explanation or not explanation.strip():
        return "Error: explanation is required and must be non-empty"
    state = _state_var.get()
    if state.mode != "host":
        return "Error: shell sandbox mode is not supported on Windows; run with --tool-mode host"

    try:
        _check_blocked(command)
        _check_remove_targets(command, state.workspace)
    except ValueError as exc:
        return f"Error: {exc}"

    if run_in_background:
        return _run_background(command, explanation, state)

    timeout = min(timeout, _MAX_TIMEOUT_HOST)
    cwd = state.workspace[0]
    runtime_dir = tempfile.mkdtemp(prefix="austere_shell_host_")

    try:
        argv, env, popen_extra = _prepare_launch(command, cwd, runtime_dir)
        return run_foreground(
            argv,
            cwd=cwd,
            env=env,
            runtime_dir=runtime_dir,
            timeout=timeout,
            preserve_full_output=state.preserve_full_output,
            warn_invalid_utf8=True,
            popen_extra=popen_extra,
            terminate=_terminate_process_tree,
            wait_after_terminate=_wait_after_terminate,
        )
    except FileNotFoundError as exc:
        return f"Error: {exc}"
    except Exception as exc:
        return f"Error: {exc}"
    finally:
        shutil.rmtree(runtime_dir, ignore_errors=True)
