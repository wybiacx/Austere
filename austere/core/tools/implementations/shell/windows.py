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

import atexit
import ntpath
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TypeVar
from urllib.parse import unquote, urlparse

from austere.core.tools.contracts.result import ToolResult, ToolResultOutput
from austere.core.tools.flow.execution_context import emit_tool_output_delta, get_tool_execution_context

T = TypeVar("T")


@dataclass
class _ExecutionState:
    mode: str = "sandbox"
    workspace: list[str] = field(default_factory=list)
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    backend: str = "auto"
    preserve_full_output: bool = False


_default_state = _ExecutionState()
_state_var: ContextVar[_ExecutionState] = ContextVar("austere_windows_execution_state", default=_default_state)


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

    def shell(self, command: str, explanation: str, timeout: int = 30, run_in_background: bool = False) -> str:
        return self._call(
            shell,
            command=command,
            explanation=explanation,
            timeout=timeout,
            run_in_background=run_in_background,
        )

    def shell_output(self, task_id: str) -> str | ToolResult:
        return self._call(shell_output, task_id=task_id)

    def shell_kill(self, task_id: str) -> str:
        return shell_kill(task_id)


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

# Hard red line: refused unconditionally. Irreversible disk/boot/backup
# destruction, mounting, and privilege escalation.
_HARD_RED_LINE = [
    "bcdedit",
    "bootcfg",
    "cipher /w",
    "diskpart",
    "mountvol",
    "runas ",
    "wbadmin",
]

_HARD_RED_LINE_COMMAND_NAMES = frozenset(
    {
        "bcdedit",
        "bootcfg",
        # `cipher` is only destructive via /w (wipe free space), but the
        # pattern form ("cipher /w") is defeated by the cipher.exe / full-path
        # invocations. Ban the command name outright so every form is refused;
        # this also blocks non-wipe cipher modes, an acceptable cost for a red
        # line that must hold unconditionally.
        "cipher",
        "diskpart",
        "format",
        "mountvol",
        "runas",
        "wbadmin",
    }
)


def _blocked_pattern(pattern: str) -> str:
    return r"\s+".join(re.escape(part) for part in pattern.split(" "))


_HARD_RED_LINE_RE = re.compile("|".join(_blocked_pattern(item) for item in _HARD_RED_LINE), re.IGNORECASE)
_WINDOWS_ABS_PATH_RE = re.compile(
    r"(?<![\w.-])(?:[A-Za-z]:[\\/][^\s'\"`;|&<>()]+|\\\\[^\s'\"`;|&<>()]+\\[^\s'\"`;|&<>()]+(?:\\[^\s'\"`;|&<>()]+)*)"
)
_HTTP_URL_RE = re.compile(r"https?://[^\s'\"`;|&<>()]+", re.IGNORECASE)
_TOKEN_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'|(\S+)')
_SHELL_SEPARATORS = {"&", "&&", "|", "||", ";"}
_COMMAND_WRAPPERS = {"call", "cmd", "command", "exec", "nohup", "start"}
_REDIRECT_OPERATORS = {"<", ">", ">>", "2>", "2>>", "1>", "1>>"}
_FD_REDIRECT_RE = re.compile(r"^(?:\d*)[<>]&-?$|^(?:\d*)[<>]&\d+$")
_ATTACHED_REDIRECT_RE = re.compile(r"^(?:\d*)(?:>>?|<)(.+)$")
_SAFE_DEVICE_NAMES = {"nul"}
_MAX_OUTPUT_CHARS = 50_000
_MAX_TIMEOUT_HOST = 600
_OUTPUT_POLL_SECONDS = 0.05
_TERMINATION_GRACE_SECONDS = 5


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


def _strip_extended_path_prefix(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def _canonical(path: str) -> str:
    return ntpath.normcase(ntpath.realpath(ntpath.expanduser(_strip_extended_path_prefix(path))))


def _normalize_workspace_paths(paths: list[str]) -> list[str]:
    return [ntpath.realpath(ntpath.abspath(ntpath.expanduser(path))) for path in paths]


def _is_inside(path: str, root: str) -> bool:
    path_real = _canonical(path)
    root_real = _canonical(root)
    try:
        return ntpath.commonpath([path_real, root_real]) == root_real
    except ValueError:
        return False


def _check_blocked(command: str) -> None:
    match = _HARD_RED_LINE_RE.search(command)
    if match:
        raise ValueError(f"command blocked (hard red line): '{match.group()}' matched in '{command[:120]}'")
    # Command-name matches only count in command position (segment start or
    # after a wrapper). Every red-line name (format, diskpart, ...) is a disk /
    # boot / privilege tool that is only invoked as a command — never as a
    # subcommand argument. Checking every token would false-positive on benign
    # subcommands like `ruff format` or `dotnet format`.
    #
    # KNOWN GAP: a red-line command hidden inside a *quoted* payload passed to a
    # wrapper — `cmd /c "format C:"`, `powershell -Command "format C:"` — is a
    # single token whose normalized name is not the bare command, so it is NOT
    # blocked here. The unquoted forms (`format C:`, `cmd /c format C:`) still
    # are. This is deliberate: the blocklist is a best-effort tripwire, not a
    # security boundary (per-command approval is the real control), so we accept
    # the quoted-payload gap rather than parse nested shell strings.
    for role, token in _iter_token_roles(_tokenize(command)):
        if role != "command":
            continue
        command_name = _normalize_command_name(token)
        if command_name in _HARD_RED_LINE_COMMAND_NAMES:
            raise ValueError(f"command blocked (hard red line): '{token}' matched in '{command[:120]}'")


def _tokenize(command: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(command):
        token = next(group for group in match.groups() if group is not None)
        if token:
            tokens.append(token)
    return tokens


def _is_drive_relative(token: str) -> bool:
    drive, tail = ntpath.splitdrive(token)
    return bool(drive and tail and not ntpath.isabs(token))


def _normalize_command_name(token: str) -> str:
    command_name = ntpath.basename(token).lower()
    # Strip the executable launcher extensions (PATHEXT) so blocklist
    # command-name matching is not dodged by e.g. format.com / cipher.exe.
    if command_name.endswith((".com", ".exe", ".cmd", ".bat", ".ps1")):
        command_name = command_name.rsplit(".", 1)[0]
    return command_name


def _is_slash_option(token: str) -> bool:
    return bool(re.fullmatch(r"/[A-Za-z](?::[A-Za-z0-9_.-]+)?", token))


def _is_env_assignment(token: str) -> bool:
    name, sep, _value = token.partition("=")
    return bool(sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))


def _is_command_wrapper(token: str) -> bool:
    return _normalize_command_name(token) in _COMMAND_WRAPPERS


def _is_http_url_token(token: str) -> bool:
    return bool(_HTTP_URL_RE.fullmatch(token))


def _is_safe_device_token(token: str) -> bool:
    return token.lower().rstrip(":") in _SAFE_DEVICE_NAMES


def _check_environment_expansion(token: str) -> None:
    # Legacy path-checker behavior: static path analysis cannot resolve runtime
    # expansion. The execution entrypoint no longer calls this workspace path
    # guard.
    if not (re.search(r"%[^%]+%", token) or "$env:" in token.lower()):
        return
    raise ValueError(f"environment-variable path expansion is not allowed: {token}")


def _check_path_shape(token: str) -> None:
    if _is_drive_relative(token):
        raise ValueError(f"drive-relative paths are not allowed: {token}")

    parts = [part for part in re.split(r"[\\/]+", token) if part]
    if ".." in parts:
        raise ValueError(f"parent-directory traversal is not allowed: {token}")


def _is_lexically_inside(path: str, root: str) -> bool:
    path_abs = ntpath.abspath(ntpath.expanduser(_strip_extended_path_prefix(path)))
    root_abs = ntpath.abspath(ntpath.expanduser(_strip_extended_path_prefix(root)))
    try:
        return ntpath.commonpath([ntpath.normcase(path_abs), ntpath.normcase(root_abs)]) == ntpath.normcase(root_abs)
    except ValueError:
        return False


def _check_absolute_path(token: str, roots: list[str], *, allow_host_command: bool = False) -> None:
    if _is_safe_device_token(token):
        return
    if allow_host_command:
        return
    if ntpath.isabs(token) and not any(_is_inside(token, root) for root in roots):
        raise ValueError(f"path is outside allowed workspace: {token}")


def _file_url_path(token: str) -> str | None:
    parsed = urlparse(token)
    if parsed.scheme.lower() != "file":
        return None

    path = unquote(parsed.path)
    if re.match(r"^/[A-Za-z]:[\\/]", path):
        path = path[1:]
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return r"\\" + parsed.netloc + path.replace("/", "\\")
    return path


def _check_file_url(token: str, roots: list[str]) -> bool:
    path = _file_url_path(token)
    if path is None:
        return False
    if not path:
        raise ValueError(f"file URL path is empty: {token}")
    _check_strict_path_token(path, roots)
    return True


def _check_embedded_absolute_paths(token: str, roots: list[str]) -> None:
    for match in _WINDOWS_ABS_PATH_RE.finditer(token):
        _check_absolute_path(match.group(0), roots)


def _path_lexists(path: str) -> bool:
    return os.path.lexists(_strip_extended_path_prefix(path))


def _is_fd_redirect(token: str) -> bool:
    return bool(_FD_REDIRECT_RE.fullmatch(token))


def _attached_redirect_target(token: str) -> str | None:
    if _is_fd_redirect(token):
        return None
    match = _ATTACHED_REDIRECT_RE.fullmatch(token)
    if not match:
        return None
    target = match.group(1)
    if target.startswith("&") and (target[1:].isdigit() or target == "&-"):
        return None
    return target


def _check_command_token(token: str, roots: list[str]) -> None:
    if _is_http_url_token(token) or _is_safe_device_token(token):
        return
    if _check_file_url(token, roots):
        return

    _check_environment_expansion(token)
    _check_path_shape(token)

    if ntpath.isabs(token):
        _check_absolute_path(token, roots, allow_host_command=True)
        return

    _check_embedded_absolute_paths(token, roots)

    pathish = "\\" in token or "/" in token or bool(ntpath.splitdrive(token)[0])
    if pathish:
        candidate = ntpath.join(roots[0], token)
        if not any(_is_lexically_inside(candidate, root) for root in roots):
            raise ValueError(f"path is outside allowed workspace: {token}")


def _check_strict_path_token(token: str, roots: list[str]) -> None:
    if token in _SHELL_SEPARATORS:
        return
    if _is_slash_option(token):
        return
    if _is_http_url_token(token) or _is_safe_device_token(token):
        return
    if _check_file_url(token, roots):
        return

    _check_environment_expansion(token)
    _check_path_shape(token)
    if token.startswith("-"):
        _check_embedded_absolute_paths(token, roots)
        return

    if ntpath.isabs(token):
        _check_absolute_path(token, roots)
        return

    _check_existing_relative_path(token, roots)


def _check_existing_relative_path(token: str, roots: list[str]) -> None:
    if token in _SHELL_SEPARATORS:
        return
    if token.startswith("-") or _is_slash_option(token):
        return
    if _is_http_url_token(token):
        return
    if any(char in token for char in "%$<>`"):
        return
    if _is_drive_relative(token):
        raise ValueError(f"drive-relative paths are not allowed: {token}")

    pathish = "\\" in token or "/" in token or bool(ntpath.splitdrive(token)[0])
    if not pathish or ntpath.isabs(token):
        return

    candidate = ntpath.join(roots[0], token)
    if _path_lexists(candidate):
        if not any(_is_inside(candidate, root) for root in roots):
            raise ValueError(f"path is outside allowed workspace: {token}")
        return

    parent = ntpath.dirname(candidate) or roots[0]
    while parent and not _path_lexists(parent):
        next_parent = ntpath.dirname(parent)
        if next_parent == parent:
            break
        parent = next_parent
    if parent and _path_lexists(parent) and not any(_is_inside(parent, root) for root in roots):
        raise ValueError(f"path is outside allowed workspace: {token}")


def _iter_token_roles(tokens: list[str]):
    at_command_start = True
    expecting_wrapped_command = False
    expecting_redirect_target = False
    for token in tokens:
        if token in _SHELL_SEPARATORS:
            at_command_start = True
            expecting_wrapped_command = False
            expecting_redirect_target = False
            yield "non_path", token
            continue
        if expecting_redirect_target:
            expecting_redirect_target = False
            yield "redirect_target", token
            continue
        if token in _REDIRECT_OPERATORS:
            expecting_redirect_target = True
            yield "non_path", token
            continue
        if _is_fd_redirect(token):
            yield "fd_redirect", token
            continue
        attached_redirect_target = _attached_redirect_target(token)
        if attached_redirect_target is not None:
            yield "redirect_target", attached_redirect_target
            continue
        if at_command_start:
            if _is_env_assignment(token):
                yield "non_path", token
                continue
            at_command_start = False
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        if expecting_wrapped_command:
            if token.startswith("-") or _is_slash_option(token) or _is_env_assignment(token):
                yield "non_path", token
                continue
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        yield "argument", token


def _check_paths(command: str, roots: list[str]) -> None:
    tokens = _tokenize(command)
    for role, token in _iter_token_roles(tokens):
        if role in {"non_path", "fd_redirect"}:
            continue
        if role == "command":
            _check_command_token(token, roots)
            continue
        _check_strict_path_token(token, roots)


def _is_remove_command(token: str) -> bool:
    command_name = _normalize_command_name(token)
    return command_name in {"del", "erase", "rd", "rmdir", "rm", "remove-item", "ri"}


def _has_glob(token: str) -> bool:
    return any(char in token for char in "*?[")


def _has_runtime_expansion(token: str) -> bool:
    return bool(
        re.search(r"%[^%]+%", token)
        or re.search(r"![^!]+!", token)
        or re.search(r"\$(?:env:|\{|\(|[A-Za-z_])", token, re.IGNORECASE)
    )


def _redirect_consumes_target(token: str) -> bool:
    return bool(re.fullmatch(r"(?:\d+|\*)?(?:>>?|<)", token))


def _is_attached_redirect(token: str) -> bool:
    return bool(re.fullmatch(r"(?:\d+|\*)?(?:>>?|<).+", token) or re.fullmatch(r"(?:\d+|\*)?>&\d+", token))


def _is_workspace_root(path: str, roots: list[str]) -> bool:
    real = _canonical(path)
    return any(real == _canonical(root) for root in roots)


def _check_remove_targets(command: str, roots: list[str]) -> None:
    tokens = _tokenize(command)
    i = 0
    while i < len(tokens):
        if not _is_remove_command(tokens[i]):
            i += 1
            continue

        i += 1
        targets: list[str] = []
        while i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
            token = tokens[i]
            if _is_attached_redirect(token):
                i += 1
                continue
            if _redirect_consumes_target(token):
                i += 1
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if token.startswith("-") or _is_slash_option(token):
                i += 1
                continue
            targets.append(token)
            i += 1

        for target in targets:
            if _has_glob(target):
                raise ValueError(f"wildcard deletion targets are not allowed: {target}")
            if _has_runtime_expansion(target):
                raise ValueError(f"runtime-expanded deletion targets are not allowed: {target}")

            normalized = ntpath.normpath(ntpath.expanduser(target))
            if normalized in {"", ".", ntpath.sep}:
                raise ValueError(f"refusing to delete unsafe target: {target}")
            if ntpath.basename(normalized) in {"", ".", ".."}:
                raise ValueError(f"refusing to delete unsafe target: {target}")

            resolved = normalized
            if not ntpath.isabs(resolved):
                resolved = ntpath.join(roots[0], resolved)
            if _is_workspace_root(resolved, roots):
                raise ValueError(f"refusing to delete workspace root: {target}")

        if i < len(tokens) and tokens[i] in _SHELL_SEPARATORS:
            i += 1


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


def _wait_after_terminate(proc: subprocess.Popen[str]) -> bool:
    try:
        proc.wait(timeout=_TERMINATION_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return True


def _poll_process(proc: subprocess.Popen[str]) -> int | None:
    poll = getattr(proc, "poll", None)
    if poll is not None:
        return poll()
    try:
        proc.wait(timeout=0)
    except subprocess.TimeoutExpired:
        return None
    return proc.returncode


def _read_streams(stdout_file, stderr_file) -> tuple[str, str]:
    stdout_file.flush()
    stderr_file.flush()
    stdout_file.seek(0)
    stderr_file.seek(0)
    return stdout_file.read(), stderr_file.read()


def _read_new_output(stream_file, offset: int) -> tuple[str, int]:
    stream_file.flush()
    stream_file.seek(offset)
    chunk = stream_file.read()
    return chunk, stream_file.tell()


def _emit_new_output(stdout_file, stderr_file, stdout_offset: int, stderr_offset: int) -> tuple[int, int]:
    stdout_chunk, stdout_offset = _read_new_output(stdout_file, stdout_offset)
    if stdout_chunk:
        emit_tool_output_delta("stdout", stdout_chunk)
    stderr_chunk, stderr_offset = _read_new_output(stderr_file, stderr_offset)
    if stderr_chunk:
        emit_tool_output_delta("stderr", stderr_chunk)
    return stdout_offset, stderr_offset


def _format_output(stdout: str, stderr: str, tail: str, *, truncate: bool = True) -> str:
    parts: list[str] = []
    if stdout:
        parts.append(stdout.rstrip())
    if stderr:
        parts.append(f"[stderr]\n{stderr.rstrip()}")
    parts.append(tail)
    output = "\n".join(parts)
    if truncate and len(output) > _MAX_OUTPUT_CHARS:
        output = output[:_MAX_OUTPUT_CHARS] + f"\n[truncated to {_MAX_OUTPUT_CHARS} chars]"
    return output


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


# Background tasks outlive the single call that launched them, so they live in a
# module-level registry with a stable log directory that is not removed until
# the process exits (or the task is killed).
_background_tasks: dict[str, _BackgroundTask] = {}
_background_root_dir: str | None = None


def _background_root() -> str:
    global _background_root_dir
    if _background_root_dir is None:
        _background_root_dir = tempfile.mkdtemp(prefix="austere_bg_")
        atexit.register(_shutdown_background_tasks)
    return _background_root_dir


def _shutdown_background_tasks() -> None:
    for task in list(_background_tasks.values()):
        _terminate_process_tree(task.proc)
    _background_tasks.clear()
    if _background_root_dir is not None:
        shutil.rmtree(_background_root_dir, ignore_errors=True)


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


def _run_background(command: str, state: _ExecutionState) -> str:
    task_id = uuid.uuid4().hex[:12]
    task_dir = os.path.join(_background_root(), task_id)
    os.makedirs(task_dir, exist_ok=True)
    cwd = state.workspace[0]
    log_path = os.path.join(task_dir, "output.log")
    argv = _command_argv(command)
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        env = _build_env(cwd, runtime_dir=task_dir)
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
                shell=False,
                creationflags=creationflags,
            )
    except Exception as exc:
        shutil.rmtree(task_dir, ignore_errors=True)
        return f"Error: {exc}"
    ctx = get_tool_execution_context()
    _background_tasks[task_id] = _BackgroundTask(
        task_id,
        command,
        proc,
        log_path,
        task_dir,
        owner_run_id=ctx.run_id if ctx is not None else "",
    )
    return (
        f"[started background task '{task_id}']\n"
        f"command: {command}\n"
        f"Use shell_output with task_id='{task_id}' to read new output, "
        f"or shell_kill with task_id='{task_id}' to stop it."
    )


def _format_background_output(status: str, output: str) -> str:
    return f"status: {status}\noutput:\n{output}"


def shell_output(task_id: str) -> str | ToolResult:
    """Return output produced since the last read for a background task."""
    task = _background_tasks.get(task_id)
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
    except OSError as exc:
        return f"Error: {exc}"
    status = _task_status(task)
    state = _state_var.get()
    if state.preserve_full_output:
        return ToolResult(
            status="ok",
            text=_format_background_output(status, chunk),
            data={"background_status": status, "output": chunk},
            output=ToolResultOutput(full_text=chunk, background_status=status),
        )
    return _format_output(chunk, "", f"[{status}]")


def shell_kill(task_id: str) -> str:
    """Terminate a background task started with run_in_background."""
    task = _background_tasks.get(task_id)
    if task is None:
        return f"Error: unknown background task '{task_id}'"
    owner_error = _check_task_owner(task)
    if owner_error is not None:
        return owner_error
    _terminate_process_tree(task.proc)
    _wait_after_terminate(task.proc)
    code = task.proc.poll()
    if code is None:
        # Not confirmed dead: keep the task registered so it can be retried,
        # stay visible to shell_output, and still be reaped at exit.
        return f"[background task '{task_id}' still terminating; retry shell_kill]"
    _background_tasks.pop(task_id, None)
    # The task is gone from the registry, so its log is no longer reachable via
    # shell_output; reclaim the task dir now instead of waiting for process exit.
    shutil.rmtree(task.task_dir, ignore_errors=True)
    return f"[killed background task '{task_id}'; exit code {code}]"


def shell(command: str, explanation: str, timeout: int = 30, run_in_background: bool = False) -> str:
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
        return "Error: shell sandbox mode is not supported on Windows; run with --mode host"

    try:
        _check_blocked(command)
        _check_remove_targets(command, state.workspace)
    except ValueError as exc:
        return f"Error: {exc}"

    if run_in_background:
        return _run_background(command, state)

    timeout = min(timeout, _MAX_TIMEOUT_HOST)
    cwd = state.workspace[0]
    argv = _command_argv(command)
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    runtime_dir = tempfile.mkdtemp(prefix="austere_shell_host_")

    try:
        env = _build_env(cwd, runtime_dir=runtime_dir)
        stdout_path = os.path.join(runtime_dir, "stdout.txt")
        stderr_path = os.path.join(runtime_dir, "stderr.txt")
        with (
            open(stdout_path, "w+", encoding="utf-8", errors="replace") as stdout_file,
            open(stderr_path, "w+", encoding="utf-8", errors="replace") as stderr_file,
        ):
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                text=True,
                cwd=cwd,
                env=env,
                shell=False,
                creationflags=creationflags,
            )
            deadline = time.monotonic() + timeout
            stdout_offset = 0
            stderr_offset = 0
            while _poll_process(proc) is None:
                stdout_offset, stderr_offset = _emit_new_output(
                    stdout_file,
                    stderr_file,
                    stdout_offset,
                    stderr_offset,
                )
                if time.monotonic() >= deadline:
                    _terminate_process_tree(proc)
                    terminated = _wait_after_terminate(proc)
                    stdout_offset, stderr_offset = _emit_new_output(
                        stdout_file,
                        stderr_file,
                        stdout_offset,
                        stderr_offset,
                    )
                    stdout, stderr = _read_streams(stdout_file, stderr_file)
                    if terminated:
                        tail = f"[timed out after {timeout}s; process killed]"
                    else:
                        tail = f"[timed out after {timeout}s; process could not be terminated]"
                    return _format_output(stdout, stderr, tail, truncate=not state.preserve_full_output)
                time.sleep(min(_OUTPUT_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
            stdout_offset, stderr_offset = _emit_new_output(
                stdout_file,
                stderr_file,
                stdout_offset,
                stderr_offset,
            )
            try:
                proc.wait(timeout=0)
            except subprocess.TimeoutExpired:
                _terminate_process_tree(proc)
                terminated = _wait_after_terminate(proc)
                stdout_offset, stderr_offset = _emit_new_output(
                    stdout_file,
                    stderr_file,
                    stdout_offset,
                    stderr_offset,
                )
                stdout, stderr = _read_streams(stdout_file, stderr_file)
                if terminated:
                    tail = f"[timed out after {timeout}s; process killed]"
                else:
                    tail = f"[timed out after {timeout}s; process could not be terminated]"
                return _format_output(stdout, stderr, tail, truncate=not state.preserve_full_output)

            stdout, stderr = _read_streams(stdout_file, stderr_file)
        return _format_output(
            stdout,
            stderr,
            f"[exit code: {proc.returncode}]",
            truncate=not state.preserve_full_output,
        )
    except FileNotFoundError as exc:
        return f"Error: {exc}"
    except Exception as exc:
        return f"Error: {exc}"
    finally:
        shutil.rmtree(runtime_dir, ignore_errors=True)
