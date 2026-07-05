"""
First-party POSIX shell command execution implementation.

Two modes:
  sandbox (default): Isolated temp directory, network namespace isolation
        (unshare --net), process group containment, resource limits,
        and restricted env.
  host: Works in --workspace directory, with resource limits, the full user
        environment (opt into restriction with minimal_env), command
        blocklist, and process group containment.

The command blocklist is a hard red line for irreversible disk/boot damage,
privilege escalation, fork bombs, mount/chroot, and system-config overwrite.
It is NOT a security boundary: host mode has no OS-level isolation, so the only
real control is per-command human approval — keep approval manual. For
untrusted automation use sandbox mode, which retains `unshare --net` and an
isolated temp dir, bounding the blast radius.

"""

import atexit
import os
import re
import shlex
import shutil
import signal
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

try:
    import resource
except ModuleNotFoundError:  # pragma: no cover - Windows import compatibility
    resource = None

T = TypeVar("T")


@dataclass
class _ExecutionState:
    mode: str = "sandbox"
    workspace: list[str] = field(default_factory=list)
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    preserve_full_output: bool = False


_default_state = _ExecutionState()
_state_var: ContextVar[_ExecutionState] = ContextVar("austere_posix_execution_state", default=_default_state)


class PosixExecutionToolset:
    """Bound first-party POSIX execution tools with per-provider state."""

    def __init__(
        self,
        *,
        mode: str = "sandbox",
        workspace: list[str] | None = None,
        minimal_env: bool = False,
        env_allow: list[str] | None = None,
        preserve_full_output: bool = False,
    ) -> None:
        self._state = _ExecutionState()
        _apply_config(
            self._state,
            mode=mode,
            workspace=workspace,
            minimal_env=minimal_env,
            env_allow=env_allow,
            preserve_full_output=preserve_full_output,
        )

    def _call(self, func: Callable[..., T], *args, **kwargs) -> T:
        token = _state_var.set(self._state)
        try:
            return func(*args, **kwargs)
        finally:
            _state_var.reset(token)

    def bash(self, command: str, explanation: str, timeout: int = 30, run_in_background: bool = False) -> str:
        return self._call(
            bash,
            command=command,
            explanation=explanation,
            timeout=timeout,
            run_in_background=run_in_background,
        )

    def bash_output(self, task_id: str) -> str | ToolResult:
        return self._call(bash_output, task_id=task_id)

    def bash_kill(self, task_id: str) -> str:
        return bash_kill(task_id)


def _apply_config(
    state: _ExecutionState,
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    preserve_full_output: bool = False,
) -> None:
    state.mode = mode
    state.minimal_env = minimal_env
    state.env_allow = list(env_allow or [])
    state.preserve_full_output = bool(preserve_full_output)
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for bash host mode")
        state.workspace = list(workspace)
    else:
        state.workspace = []
    if mode == "sandbox" and not _UNSHARE_AVAILABLE:
        raise RuntimeError(
            "--tool-mode sandbox requires the `unshare` binary for network isolation, but it was not found on PATH."
        )


def configure(
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    preserve_full_output: bool = False,
) -> None:
    _apply_config(
        _default_state,
        mode=mode,
        workspace=workspace,
        minimal_env=minimal_env,
        env_allow=env_allow,
        preserve_full_output=preserve_full_output,
    )


_DEFAULT_WHITELIST = frozenset(
    {
        "PATH",
        "HOME",
        "SHELL",
        "USER",
        "LOGNAME",
        "PWD",
        "LANG",
        "LC_ALL",
        "TERM",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV",
        "PYTHONPATH",
        "PYTHONUNBUFFERED",
        "NODE_PATH",
        "NVM_DIR",
        "CARGO_HOME",
        "RUSTUP_HOME",
        "GOPATH",
        "JAVA_HOME",
        "LD_LIBRARY_PATH",
        "SSH_AUTH_SOCK",
        "GPG_TTY",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "COLORTERM",
        "NO_COLOR",
        "EDITOR",
        "VISUAL",
        "PAGER",
        "MAKEFLAGS",
    }
)

_SENSITIVE_PATTERNS = re.compile(
    r"(?:^|[_-])(?:API[_-]?KEY|API[_-]?SECRET|ACCESS[_-]?KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|"
    r"CREDENTIALS|SECRET[_-]?KEY|DSN|CONNECTION[_-]?STRING)(?:$|[_-])",
    re.IGNORECASE,
)

_SENSITIVE_EXACT = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "DATABASE_URL",
        "DB_URL",
        "DATABASE_URL_PRIMARY",
        "DATABASE_URL_REPLICA",
        "DEEPSEEK_API_KEY",
        "REDIS_URL",
        "REDISCLOUD_URL",
        "RABBITMQ_URL",
        "MQ_URL",
        "SENTRY_DSN",
        "ELASTICSEARCH_URL",
        "OPENSEARCH_URL",
        "GCP_CREDENTIALS",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "API_KEY",
        "TOKEN",
        "PASSWORD",
        "SECRET",
        "DSN",
        "TAVILY_API_KEY",
        "AZURE_CONNECTION_STRING",
        "AZURE_STORAGE_CONNECTION_STRING",
    }
)


def _is_sensitive(name: str) -> bool:
    if name in _SENSITIVE_EXACT:
        return True
    return bool(_SENSITIVE_PATTERNS.search(name))


def _build_env(cwd: str, *, sandbox: bool, runtime_dir: str | None = None) -> dict[str, str]:
    state = _state_var.get()
    if state.minimal_env:
        env = {k: v for k, v in os.environ.items() if k in _DEFAULT_WHITELIST or k in state.env_allow}
    elif sandbox:
        env = {k: v for k, v in os.environ.items() if not _is_sensitive(k)}
    else:
        # Host mode inherits the full user environment: env filtering is not a
        # security boundary here (any approved command can read .env or
        # ~/.aws/credentials anyway), and stripping DATABASE_URL/*_TOKEN-style
        # dev config silently breaks real workflows. Opt into restriction with
        # minimal_env. The cost: secrets can reach LLM context via commands
        # like `env` — per-command approval remains the real control.
        env = dict(os.environ)

    env["PWD"] = cwd
    runtime_dir = runtime_dir or cwd
    tmp_dir = os.path.join(runtime_dir, "tmp")
    tool_cache_dir = os.path.join(runtime_dir, "cache")
    for path in (tmp_dir, tool_cache_dir):
        os.makedirs(path, exist_ok=True)

    if sandbox:
        home_dir = os.path.join(runtime_dir, "home")
        config_dir = os.path.join(runtime_dir, "config")
        data_dir = os.path.join(runtime_dir, "data")
        for path in (home_dir, config_dir, data_dir):
            os.makedirs(path, exist_ok=True)
        env["HOME"] = home_dir
        env["XDG_CACHE_HOME"] = tool_cache_dir
        env["XDG_CONFIG_HOME"] = config_dir
        env["XDG_DATA_HOME"] = data_dir
    elif "HOME" not in env:
        env["HOME"] = os.path.expanduser("~")

    env["TMPDIR"] = tmp_dir
    env["TMP"] = tmp_dir
    env["TEMP"] = tmp_dir
    env["TIKTOKEN_CACHE_DIR"] = os.path.join(tool_cache_dir, "tiktoken")
    env["DATA_GYM_CACHE_DIR"] = os.path.join(tool_cache_dir, "tiktoken")
    if "PATH" not in env:
        env["PATH"] = "/usr/bin:/bin"
    return env


_MAX_OUTPUT_CHARS = 50_000
_MAX_TIMEOUT_SANDBOX = 120
_MAX_TIMEOUT_HOST = 600
_OUTPUT_POLL_SECONDS = 0.05
_TERMINATION_GRACE_SECONDS = 5

if resource is None:
    _SANDBOX_RLIMITS = {}
    _HOST_RLIMITS = {}
else:
    _SANDBOX_RLIMITS = {
        resource.RLIMIT_CPU: (60, 60),
        resource.RLIMIT_AS: (536870912, 536870912),
        resource.RLIMIT_NOFILE: (256, 256),
    }

    _HOST_RLIMITS = {
        resource.RLIMIT_CPU: (300, 300),
        resource.RLIMIT_AS: (4294967296, 4294967296),  # 4 GB
        resource.RLIMIT_NOFILE: (1024, 1024),
    }

_UNSHARE_AVAILABLE = shutil.which("unshare") is not None


def _wrap_command(command: str, sandbox: bool) -> str:
    if sandbox and _UNSHARE_AVAILABLE:
        return f"unshare --net bash -c {shlex.quote(command)}"
    return command


# Hard red line: patterns refused unconditionally. These cause host-level
# irreversible damage or escape process/environment containment entirely.
_HARD_RED_LINE = [
    # Irreversible disk / partition destruction
    "mkfs",
    "mkswap",
    "swapon",
    "losetup",
    "dd if=",
    "of=/dev/sd",
    "of=/dev/hd",
    "of=/dev/xvd",
    "of=/dev/nvme",
    "> /dev/sd",
    "> /dev/hd",
    "> /dev/xvd",
    "> /dev/nvme",
    "fdisk ",
    "parted ",
    "sfdisk ",
    "write /dev",
    "cat /dev/sd",
    # Device memory
    "/dev/mem",
    "/dev/kmem",
    # Privilege escalation (defeats isolation once it succeeds)
    "sudo ",
    "su ",
    "pkexec ",
    "doas ",
    # Fork bomb
    ":(){",
    "forkbomb",
    # Mount / root pivot
    "mount ",
    "umount ",
    "chroot ",
    "pivot_root",
    # Overwrite system / user config
    "> /etc/",
    "> ~/",
    ">> /etc/",
]


def _blocked_pattern(pattern: str) -> str:
    return r"\s+".join(re.escape(part) for part in pattern.split(" "))


_HARD_RED_LINE_RE = re.compile("|".join(_blocked_pattern(p) for p in _HARD_RED_LINE), re.IGNORECASE)
_ABS_PATH_RE = re.compile(r"(?<![\w:.-])/(?:[^\s'\"`;|&<>()]+)")
_HTTP_URL_RE = re.compile(r"https?://[^\s'\"`;|&<>()]+", re.IGNORECASE)
_SHELL_PATH_EXPANSION_RE = re.compile(r"\$\(|\$\{|\$[A-Za-z_]")
_SHELL_SEPARATORS = {";", "&&", "||", "|", "&"}
_COMMAND_WRAPPERS = {"command", "exec", "nohup"}
_ENV_COMMANDS = {"env"}
_CONTROL_KEYWORDS = {"do", "then", "else"}
_TEXT_OUTPUT_COMMANDS = {"echo", "printf"}
_REDIRECT_OPERATORS = {"<", ">", ">>", ">|", "<>", "&>", "&>>"}
_FD_DUP_REDIRECT_OPERATORS = {">&", "<&"}
_FD_REDIRECT_RE = re.compile(r"^(?:\d*)[<>]&-?$|^(?:\d*)[<>]&\d+$")
_ATTACHED_REDIRECT_RE = re.compile(r"^(?:\d*)(?:>\||<>|>>?|<)(.+)$|^&>>(.+)$|^&>(.+)$")

_SAFE_PATHS: set[str] = {
    "/dev/null",
    "/dev/zero",
    "/dev/stdin",
    "/dev/stdout",
    "/dev/stderr",
    "/dev/random",
    "/dev/urandom",
}
_SAFE_PATH_PREFIXES: tuple[str, ...] = (
    "/dev/fd/",
    "/proc/self/fd/",
)


def _check_blocked(command: str) -> None:
    m = _HARD_RED_LINE_RE.search(command)
    if m:
        raise ValueError(f"command blocked (hard red line): '{m.group()}' matched in '{command[:120]}'")


def _is_inside(path: str, root: str) -> bool:
    path_real = os.path.realpath(os.path.expanduser(path))
    root_real = os.path.realpath(os.path.expanduser(root))
    return path_real == root_real or path_real.startswith(root_real + os.sep)


def _is_safe_path(token: str) -> bool:
    """Return True for well-known harmless absolute paths (e.g. /dev/null)."""
    if token in _SAFE_PATHS:
        return True
    if token.startswith(_SAFE_PATH_PREFIXES):
        return True
    return False


def _is_http_url_token(token: str) -> bool:
    return bool(_HTTP_URL_RE.fullmatch(token))


def _is_within_http_url(command: str, start: int) -> bool:
    for match in _HTTP_URL_RE.finditer(command):
        if match.start() <= start < match.end():
            return True
    return False


def _check_shell_expansion(token: str) -> None:
    # Legacy path-checker behavior: static path analysis cannot resolve runtime
    # expansion. The execution entrypoint no longer calls this workspace path
    # guard.
    if _SHELL_PATH_EXPANSION_RE.search(token):
        raise ValueError(f"shell expansion is not allowed in paths: {token}")


def _check_path_shape(token: str) -> None:
    if token.startswith("~"):
        raise ValueError(f"home-directory paths are not allowed: {token}")

    path_parts = [part for part in token.split("/") if part]
    if ".." in path_parts:
        raise ValueError(f"parent-directory traversal is not allowed: {token}")


def _is_lexically_inside(path: str, root: str) -> bool:
    path_abs = os.path.abspath(os.path.expanduser(path))
    root_abs = os.path.abspath(os.path.expanduser(root))
    return path_abs == root_abs or path_abs.startswith(root_abs + os.sep)


def _check_absolute_path(token: str, roots: list[str] | None, *, allow_host_command: bool = False) -> None:
    if _is_safe_path(token):
        return

    if roots is None:
        raise ValueError(f"absolute paths are not allowed in bash sandbox mode: {token}")

    if allow_host_command:
        return

    if not any(_is_inside(token, root) for root in roots):
        raise ValueError(f"path is outside allowed workspace: {token}")


def _file_url_path(token: str) -> str | None:
    parsed = urlparse(token)
    if parsed.scheme.lower() != "file":
        return None
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return "/" + parsed.netloc + unquote(parsed.path)
    return unquote(parsed.path)


def _check_file_url(token: str, roots: list[str] | None) -> bool:
    path = _file_url_path(token)
    if path is None:
        return False
    if not path:
        raise ValueError(f"file URL path is empty: {token}")
    _check_strict_path_token(path, roots)
    return True


def _check_embedded_absolute_paths(token: str, roots: list[str] | None) -> None:
    for match in _ABS_PATH_RE.finditer(token):
        if _is_within_http_url(token, match.start()):
            continue
        _check_absolute_path(match.group(0), roots)


def _is_option_token(token: str) -> bool:
    return token.startswith("-") and token != "-"


def _command_name(token: str) -> str:
    return os.path.basename(token)


def _is_env_assignment(token: str) -> bool:
    name, sep, _value = token.partition("=")
    return bool(sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))


def _is_command_wrapper(token: str) -> bool:
    name = _command_name(token)
    return name in _COMMAND_WRAPPERS or name in _ENV_COMMANDS


def _is_fd_redirect(token: str) -> bool:
    return bool(_FD_REDIRECT_RE.fullmatch(token))


def _tokenize_command(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;<>")
    lexer.whitespace_split = True
    return list(lexer)


def _attached_redirect_target(token: str) -> str | None:
    if _is_fd_redirect(token):
        return None
    match = _ATTACHED_REDIRECT_RE.fullmatch(token)
    if not match:
        return None
    target = next(group for group in match.groups() if group)
    if target.startswith("&") and (target[1:].isdigit() or target == "&-"):
        return None
    return target


def _check_command_token(token: str, roots: list[str] | None) -> None:
    if _is_http_url_token(token):
        return
    if _check_file_url(token, roots):
        return

    _check_shell_expansion(token)
    _check_path_shape(token)

    if os.path.isabs(token):
        _check_absolute_path(token, roots, allow_host_command=roots is not None)
        return

    _check_embedded_absolute_paths(token, roots)

    if "/" in token and roots is not None:
        candidate = os.path.join(roots[0], token)
        if not any(_is_lexically_inside(candidate, root) for root in roots):
            raise ValueError(f"path is outside allowed workspace: {token}")


def _check_strict_path_token(token: str, roots: list[str] | None) -> None:
    if token in _SHELL_SEPARATORS:
        return
    if _is_http_url_token(token):
        return
    if _check_file_url(token, roots):
        return

    _check_shell_expansion(token)
    _check_path_shape(token)
    if _is_option_token(token):
        _check_embedded_absolute_paths(token, roots)
        return

    if os.path.isabs(token):
        _check_absolute_path(token, roots)
        return

    if roots is not None:
        _check_existing_relative_path(token, roots)


def _check_existing_relative_path(token: str, roots: list[str]) -> None:
    if token in _SHELL_SEPARATORS or _is_option_token(token):
        return
    if _is_http_url_token(token):
        return
    if os.path.isabs(token) and _is_safe_path(token):
        return
    if any(char in token for char in "$<>`"):
        return
    candidate = token
    if not os.path.isabs(candidate):
        candidate = os.path.join(roots[0], candidate)
    if os.path.lexists(candidate):
        if not any(_is_inside(candidate, root) for root in roots):
            raise ValueError(f"path is outside allowed workspace: {token}")
        return

    parent = os.path.dirname(candidate) or roots[0]
    while parent and not os.path.lexists(parent):
        next_parent = os.path.dirname(parent)
        if next_parent == parent:
            break
        parent = next_parent
    if parent and os.path.lexists(parent) and not any(_is_inside(parent, root) for root in roots):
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
            if token in _CONTROL_KEYWORDS:
                at_command_start = True
                expecting_wrapped_command = False
                yield "non_path", token
                continue
            if _is_env_assignment(token):
                yield "non_path", token
                continue
            at_command_start = False
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        if expecting_wrapped_command:
            if _is_option_token(token) or _is_env_assignment(token):
                yield "non_path", token
                continue
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        yield "argument", token


def _check_paths(command: str, roots: list[str] | None) -> None:
    try:
        tokens = _tokenize_command(command)
    except ValueError as e:
        raise ValueError(f"invalid shell syntax: {e}") from e

    current_command = ""
    for role, token in _iter_token_roles(tokens):
        if role in {"non_path", "fd_redirect"}:
            if token in _SHELL_SEPARATORS:
                current_command = ""
            continue
        if role == "command":
            current_command = _command_name(token)
            _check_command_token(token, roots)
            continue
        if (
            role == "argument"
            and current_command in _TEXT_OUTPUT_COMMANDS
            and not _is_option_token(token)
            and not _SHELL_PATH_EXPANSION_RE.search(token)
        ):
            continue
        _check_strict_path_token(token, roots)


def _is_rm_command(token: str) -> bool:
    return token in {"rm", "rmdir"} or token.endswith("/rm") or token.endswith("/rmdir")


def _has_glob(token: str) -> bool:
    return any(char in token for char in "*?[")


def _has_runtime_expansion(token: str) -> bool:
    return "$" in token or "`" in token


def _is_home_deletion_target(token: str) -> bool:
    return token.startswith("~")


def _is_fd_redirect_prefix(token: str, next_token: str | None) -> bool:
    return token.isdigit() and next_token in _REDIRECT_OPERATORS | _FD_DUP_REDIRECT_OPERATORS


def _is_workspace_root(path: str, roots: list[str] | None) -> bool:
    if roots is None:
        return False
    real = os.path.realpath(os.path.expanduser(path))
    return any(real == os.path.realpath(os.path.expanduser(root)) for root in roots)


def _check_rm_targets(command: str, roots: list[str] | None) -> None:
    try:
        tokens = _tokenize_command(command)
    except ValueError as e:
        raise ValueError(f"invalid shell syntax: {e}") from e

    i = 0
    while i < len(tokens):
        if not _is_rm_command(tokens[i]):
            i += 1
            continue

        i += 1
        targets: list[str] = []
        parse_options = True
        while i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
            token = tokens[i]
            if token in _FD_DUP_REDIRECT_OPERATORS:
                i += 1
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if _is_fd_redirect(token):
                i += 1
                continue
            if _attached_redirect_target(token) is not None:
                i += 1
                continue
            if _is_fd_redirect_prefix(token, tokens[i + 1] if i + 1 < len(tokens) else None):
                i += 2
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if token in _REDIRECT_OPERATORS:
                i += 1
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if parse_options and token == "--":
                parse_options = False
                i += 1
                continue
            if parse_options and token.startswith("-") and token != "-":
                i += 1
                continue
            targets.append(token)
            i += 1

        for target in targets:
            if _has_glob(target):
                raise ValueError(f"wildcard deletion targets are not allowed: {target}")
            if _has_runtime_expansion(target):
                raise ValueError(f"runtime-expanded deletion targets are not allowed: {target}")
            if _is_home_deletion_target(target):
                raise ValueError(f"home-directory deletion targets are not allowed: {target}")

            normalized = os.path.normpath(os.path.expanduser(target))
            if normalized in {"", ".", os.sep}:
                raise ValueError(f"refusing to delete unsafe target: {target}")
            if os.path.basename(normalized) in {"", ".", ".."}:
                raise ValueError(f"refusing to delete unsafe target: {target}")

            if roots is not None:
                resolved = normalized
                if not os.path.isabs(resolved):
                    resolved = os.path.join(roots[0], resolved)
                if _is_workspace_root(resolved, roots):
                    raise ValueError(f"refusing to delete workspace root: {target}")

        if i < len(tokens) and tokens[i] in _SHELL_SEPARATORS:
            i += 1


def _set_limits(sandbox: bool, *, background: bool = False) -> None:
    if resource is None:
        return
    os.umask(0o077)
    limits = _SANDBOX_RLIMITS if sandbox else _HOST_RLIMITS
    for rlimit, soft_hard in limits.items():
        # Background tasks (dev servers, watchers) are meant to run
        # indefinitely, so the wall-clock-proxy CPU-time cap would wrongly kill
        # CPU-heavy ones. Keep the memory/fd caps; drop the CPU-time cap.
        if background and rlimit == resource.RLIMIT_CPU:
            continue
        try:
            resource.setrlimit(rlimit, soft_hard)
        except (ValueError, OSError):
            pass


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if hasattr(os, "killpg"):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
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
        _terminate_process_group(task.proc)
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


def _run_background(command: str, wrapped: str, state: _ExecutionState, sandbox: bool) -> str:
    task_id = uuid.uuid4().hex[:12]
    task_dir = os.path.join(_background_root(), task_id)
    os.makedirs(task_dir, exist_ok=True)
    cwd = task_dir if sandbox else state.workspace[0]
    log_path = os.path.join(task_dir, "output.log")
    try:
        env = _build_env(cwd, sandbox=sandbox, runtime_dir=task_dir)
        # Force unbuffered Python output so bash_output sees logs promptly
        # instead of waiting for the child's full stdout buffer to flush.
        env["PYTHONUNBUFFERED"] = "1"
        with open(log_path, "w", encoding="utf-8", errors="replace") as log_file:
            proc = subprocess.Popen(
                wrapped,
                shell=True,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=cwd,
                env=env,
                preexec_fn=lambda: (os.setpgrp(), _set_limits(sandbox, background=True)),
            )
    except Exception as e:
        shutil.rmtree(task_dir, ignore_errors=True)
        return f"Error: {e}"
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
        f"Use bash_output with task_id='{task_id}' to read new output, "
        f"or bash_kill with task_id='{task_id}' to stop it."
    )


def _format_background_output(status: str, output: str) -> str:
    return f"status: {status}\noutput:\n{output}"


def bash_output(task_id: str) -> str | ToolResult:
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
    except OSError as e:
        return f"Error: {e}"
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


def bash_kill(task_id: str) -> str:
    """Terminate a background task started with run_in_background."""
    task = _background_tasks.get(task_id)
    if task is None:
        return f"Error: unknown background task '{task_id}'"
    owner_error = _check_task_owner(task)
    if owner_error is not None:
        return owner_error
    _terminate_process_group(task.proc)
    _wait_after_terminate(task.proc)
    code = task.proc.poll()
    if code is None:
        # Not confirmed dead: keep the task registered so it can be retried,
        # stay visible to bash_output, and still be reaped at exit.
        return f"[background task '{task_id}' still terminating; retry bash_kill]"
    _background_tasks.pop(task_id, None)
    # The task is gone from the registry, so its log is no longer reachable via
    # bash_output; reclaim the task dir now instead of waiting for process exit.
    shutil.rmtree(task.task_dir, ignore_errors=True)
    return f"[killed background task '{task_id}'; exit code {code}]"


def bash(command: str, explanation: str, timeout: int = 30, run_in_background: bool = False) -> str:
    """Execute a shell command and capture stdout, stderr, and exit code.

    Sandbox mode: runs in an isolated temp directory with tight resource limits.
    Host mode: runs in the workspace directory with generous limits and a
    safety blocklist.

    Args:
        command: Shell command to execute.
        explanation: One short sentence stating why this command is being run.
            Shown to the user during approval. Required.
        timeout: Maximum execution time in seconds (default 30, max 120 sandbox / 600 host).
        run_in_background: If true, start the command and return a task id
            immediately instead of waiting. Read its output with bash_output and
            stop it with bash_kill. Use this for long-running processes such as
            dev servers and watchers.
    """
    if not command or not command.strip():
        return "Error: empty command"
    if not explanation or not explanation.strip():
        return "Error: explanation is required and must be non-empty"

    state = _state_var.get()
    try:
        _check_blocked(command)
        _check_rm_targets(command, None if state.mode == "sandbox" else state.workspace)
    except ValueError as e:
        return f"Error: {e}"

    sandbox = state.mode == "sandbox"
    wrapped = _wrap_command(command, sandbox)

    if run_in_background:
        return _run_background(command, wrapped, state, sandbox)

    max_timeout = _MAX_TIMEOUT_SANDBOX if sandbox else _MAX_TIMEOUT_HOST
    timeout = min(timeout, max_timeout)
    command = wrapped

    if sandbox:
        cwd = tempfile.mkdtemp(prefix="austere_bash_")
        runtime_dir = cwd
        should_cleanup = True
    else:
        cwd = state.workspace[0]
        runtime_dir = tempfile.mkdtemp(prefix="austere_bash_host_")
        should_cleanup = True

    try:
        env = _build_env(cwd, sandbox=sandbox, runtime_dir=runtime_dir)
        stdout_path = os.path.join(runtime_dir, "stdout.txt")
        stderr_path = os.path.join(runtime_dir, "stderr.txt")
        with (
            open(stdout_path, "w+", encoding="utf-8", errors="replace") as stdout_file,
            open(stderr_path, "w+", encoding="utf-8", errors="replace") as stderr_file,
        ):
            proc = subprocess.Popen(
                command,
                shell=True,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                text=True,
                cwd=cwd,
                env=env,
                preexec_fn=lambda: (os.setpgrp(), _set_limits(sandbox)),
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
                    _terminate_process_group(proc)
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
                _terminate_process_group(proc)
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
    except FileNotFoundError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error: {e}"
    finally:
        if should_cleanup:
            shutil.rmtree(runtime_dir, ignore_errors=True)
