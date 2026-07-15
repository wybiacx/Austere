"""
First-party POSIX shell command execution implementation.

Two modes:
  host: Works in --workspace directory, with resource limits, the full user
        environment (opt into restriction with minimal_env), command
        blocklist, and process group containment. No OS-level isolation; the
        real control is per-command human approval.
  sandbox: Same workspace working directory, wrapped in an OS sandbox
        (Seatbelt on macOS, bubblewrap on Linux): the whole filesystem stays
        readable, writes are confined to the workspace roots plus the per-call
        runtime dir and /tmp. Discovered git metadata inside the workspace is
        read-only (see the sandbox module docstring): git reads work, git
        state changes need the per-call sandbox=false escape or host mode. HOME stays at the real home (read-real,
        write-sandbox): tools read the user's real config/identity while the
        sandbox still denies writes under it; only the write-hot cache
        (XDG_CACHE_HOME) and TMPDIR are redirected into the writable runtime dir.
        Network is NOT isolated (the sandbox shares the host network stack so a
        coding agent can reach host 127.0.0.1 services); controlled network is a
        separate, later piece. Fail-closed — without an available backend,
        configure() refuses sandbox mode instead of degrading to weaker
        isolation.

The command blocklist is a hard red line for irreversible disk/boot damage,
privilege escalation, fork bombs, mount/chroot, and system-config overwrite.
It is NOT a security boundary: host mode has no OS-level isolation, so the only
real control is per-command human approval — keep approval manual. For
untrusted automation use sandbox mode, where the OS sandbox bounds the blast
radius.

"""

import os
import re
import shutil
import signal
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from typing import TypeVar

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.implementations.git.metadata import discover_git_metadata_paths, symlinked_git_paths
from austere.core.tools.implementations.shell.background import (
    BackgroundRegistry,
    _BackgroundTask,
    kill_task,
    read_task_output,
)
from austere.core.tools.implementations.shell.guard_posix import (
    _check_blocked as _check_blocked,
)
from austere.core.tools.implementations.shell.guard_posix import (
    _check_paths as _check_paths,
)
from austere.core.tools.implementations.shell.guard_posix import (
    _check_rm_targets as _check_rm_targets,
)
from austere.core.tools.implementations.shell.runner import (
    _MAX_OUTPUT_CHARS as _MAX_OUTPUT_CHARS,
)
from austere.core.tools.implementations.shell.runner import (
    _format_output as _format_output,
)
from austere.core.tools.implementations.shell.runner import (
    _wait_after_terminate,
    run_foreground,
)
from austere.core.tools.implementations.shell.sandbox import (
    SandboxSpec,
    _darwin_user_scratch_dirs,
    select_backend,
)
from austere.core.tools.implementations.shell.state import (
    _ExecutionState,
)
from austere.core.tools.implementations.shell.state import (
    _posix_default_state as _default_state,
)
from austere.core.tools.implementations.shell.state import (
    _posix_state_var as _state_var,
)
from austere.core.tools.implementations.shell.writable_paths import normalize_extra_writable_roots

try:
    import resource
except ModuleNotFoundError:  # pragma: no cover - Windows import compatibility
    resource = None

T = TypeVar("T")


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
        sandbox_writable: list[str] | None = None,
    ) -> None:
        self._state = _ExecutionState()
        _apply_config(
            self._state,
            mode=mode,
            workspace=workspace,
            minimal_env=minimal_env,
            env_allow=env_allow,
            preserve_full_output=preserve_full_output,
            sandbox_writable=sandbox_writable,
        )

    def _call(self, func: Callable[..., T], *args, **kwargs) -> T:
        token = _state_var.set(self._state)
        try:
            return func(*args, **kwargs)
        finally:
            _state_var.reset(token)

    def bash(
        self,
        command: str,
        explanation: str,
        timeout: int = 30,
        run_in_background: bool = False,
        sandbox: bool = True,
    ) -> str | ToolResult:
        return self._call(
            bash,
            command=command,
            explanation=explanation,
            timeout=timeout,
            run_in_background=run_in_background,
            sandbox=sandbox,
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
    sandbox_writable: list[str] | None = None,
) -> None:
    # Validate before mutating state: a failed configure must not leave a
    # half-applied sandbox mode behind (fail-closed — see the bash() guard).
    if not workspace:
        raise ValueError(f"workspace is required for bash {mode} mode")
    if mode == "sandbox" and _SANDBOX_BACKEND is None:
        raise RuntimeError(
            "--tool-mode sandbox requires an OS sandbox backend (sandbox-exec on macOS, bwrap on Linux), "
            "but none is available on this host. Re-run with --tool-mode host to use host mode "
            "(no OS isolation; per-command approval is the control). This also applies when resuming a "
            "sandbox run on a host without a backend."
        )
    # Extra writable roots only exist in sandbox mode (host mode is writable
    # everywhere already); validation is fail-closed and runs before any state
    # mutation so a rejected root aborts startup instead of half-applying. The
    # scratch areas feed the parent-writability (TOCTOU) check.
    if mode == "sandbox":
        extra_writable = list(
            normalize_extra_writable_roots(
                sandbox_writable or [],
                workspace=workspace,
                writable_areas=_sandbox_scratch_areas(),
            )
        )
    else:
        extra_writable = []
    state.mode = mode
    state.minimal_env = minimal_env
    state.env_allow = list(env_allow or [])
    state.preserve_full_output = bool(preserve_full_output)
    state.workspace = list(workspace)
    state.sandbox_writable = extra_writable


def configure(
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    preserve_full_output: bool = False,
    sandbox_writable: list[str] | None = None,
) -> None:
    _apply_config(
        _default_state,
        mode=mode,
        workspace=workspace,
        minimal_env=minimal_env,
        env_allow=env_allow,
        preserve_full_output=preserve_full_output,
        sandbox_writable=sandbox_writable,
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
        # Read-real, write-sandbox HOME policy. HOME (and thus ~/.gitconfig,
        # ~/.config, ~/.cargo, ~/.rustup, ~/.npmrc) stays at the REAL home so
        # tools read the user's real configuration and identity — the sandbox
        # already allows reads everywhere, it just was pointing HOME at an empty
        # throwaway dir. The OS sandbox still DENIES writes under the real home,
        # so a tool that must write there (cargo fetching crates, rustup
        # installing a toolchain, a first-run tool writing ~/.config) fails and
        # needs `sandbox=false` or --tool-mode host — a deliberate trade-off (see
        # doc/sandbox_default_mode_plan.md). Only the write-hot cache is
        # redirected into the writable runtime dir so honoring tools do not fail
        # on cache writes; XDG_CONFIG_HOME / XDG_DATA_HOME keep their real-home
        # values (config reads must hit the real files). This opens no new read
        # exposure: `cat ~/.ssh/id_rsa` was already readable (reads are not
        # isolated); it changes no write boundary.
        if not env.get("HOME"):
            env["HOME"] = os.path.expanduser("~")
        env["XDG_CACHE_HOME"] = tool_cache_dir
        # npm/yarn ignore XDG and hardcode their cache under HOME (~/.npm),
        # which the sandbox denies. Their caches are pure regenerable data
        # (config stays in ~/.npmrc, unaffected), so redirecting is safe and
        # lets npm install / npx run in-sandbox instead of failing with
        # misleading permission errors.
        env["npm_config_cache"] = os.path.join(tool_cache_dir, "npm")
        env["YARN_CACHE_FOLDER"] = os.path.join(tool_cache_dir, "yarn")
        # Git metadata is read-only in-sandbox; without this, read commands
        # (status/diff) attempt an opportunistic `.git/index.lock` refresh on
        # every call and emit lock warnings. Precedent: the first-party git
        # read tools set the same in _safe_git_env().
        env["GIT_OPTIONAL_LOCKS"] = "0"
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


_MAX_TIMEOUT_SANDBOX = 600
_MAX_TIMEOUT_HOST = 600

if resource is None:
    _SANDBOX_RLIMITS = {}
    _HOST_RLIMITS = {}
else:
    _HOST_RLIMITS = {
        resource.RLIMIT_CPU: (300, 300),
        resource.RLIMIT_AS: (4294967296, 4294967296),  # 4 GB
        resource.RLIMIT_NOFILE: (1024, 1024),
    }

    # Isolation now comes from the OS sandbox; starvation caps sized for the
    # old throwaway-dir mode would fail real builds/tests for no gain.
    _SANDBOX_RLIMITS = _HOST_RLIMITS

_SANDBOX_BACKEND = select_backend()


def sandbox_backend_available() -> bool:
    """Whether an OS sandbox backend is available in this process.

    Reads the same module global the toolset uses to wrap commands, so callers
    (e.g. the runtime computing `execution_sandboxed`) never diverge from what
    actually confines the command. None on Windows / hosts without a backend.
    """
    return _SANDBOX_BACKEND is not None


def _sandbox_scratch_areas() -> tuple[str, ...]:
    """Always-writable scratch dirs the sandbox opens besides the roots.

    Must mirror what the backends actually make writable (`/tmp`, `/var/tmp`,
    the Darwin per-user temp/cache dirs; see SeatbeltBackend.wrap_command). Used
    only to reject an extra writable root whose parent is itself writable — a
    root there could be unlinked and replaced with a symlink at runtime (TOCTOU).
    """
    areas = [os.path.realpath("/tmp")]
    if os.path.isdir("/var/tmp"):
        areas.append(os.path.realpath("/var/tmp"))
    areas.extend(_darwin_user_scratch_dirs())
    return tuple(dict.fromkeys(areas))


def _sandbox_spec(
    sandbox: bool,
    writable_roots: tuple[str, ...],
    git_protected_roots: tuple[str, ...] = (),
) -> SandboxSpec | None:
    # None when not sandboxed or no backend — gating stays on the facade global
    # so tests can monkeypatch _SANDBOX_BACKEND with effect. Built once per
    # command and shared by wrap_command and preexec so they never diverge.
    # Git-metadata discovery happens here (not in the backends) for the same
    # reason: one spec, and a future preexec backend gets the paths for free.
    # git_protected_roots is the workspace roots only — never the per-call
    # runtime dir, whose redirected cache legitimately holds git clones.
    if sandbox and _SANDBOX_BACKEND is not None:
        protected = tuple(dict.fromkeys(os.path.realpath(root) for root in git_protected_roots))
        return SandboxSpec(
            writable_roots=tuple(os.path.realpath(root) for root in writable_roots),
            readonly_subpaths=discover_git_metadata_paths(protected),
            git_protected_roots=protected,
        )
    return None


def _wrap_command(command: str, spec: SandboxSpec | None) -> str:
    if spec is not None and _SANDBOX_BACKEND is not None:
        return _SANDBOX_BACKEND.wrap_command(command, spec)
    return command


def _sandbox_preexec(spec: SandboxSpec | None) -> None:
    # In-process isolation for preexec-type backends (e.g. a future Landlock
    # backend); a no-op for wrapper backends (sandbox-exec, bwrap). Runs
    # post-fork / pre-exec, so it must stay limited to direct syscalls, and it
    # goes last (after setpgrp/rlimits) so a self-restrict does not block them.
    if spec is not None and _SANDBOX_BACKEND is not None:
        _SANDBOX_BACKEND.preexec(spec)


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


# Termination goes through a lambda so the facade global stays the source of
# truth (monkeypatchable) even for the atexit shutdown path.
_background_registry = BackgroundRegistry(terminate=lambda proc: _terminate_process_group(proc))
_background_tasks = _background_registry.tasks


def _run_background(command: str, state: _ExecutionState, sandbox: bool) -> str:
    task_id = uuid.uuid4().hex[:12]
    task_dir = os.path.join(_background_registry.root(), task_id)
    os.makedirs(task_dir, exist_ok=True)
    cwd = state.workspace[0]
    # Build the spec only after task_dir exists: writable roots must be real
    # paths at wrap/preexec time.
    spec = _sandbox_spec(
        sandbox,
        (*state.workspace, *state.sandbox_writable, task_dir),
        (*state.workspace, *state.sandbox_writable),
    )
    wrapped = _wrap_command(command, spec)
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
                preexec_fn=lambda: (os.setpgrp(), _set_limits(sandbox, background=True), _sandbox_preexec(spec)),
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


def bash_output(task_id: str) -> str | ToolResult:
    """Return output produced since the last read for a background task."""
    state = _state_var.get()
    return read_task_output(
        _background_registry,
        task_id,
        preserve_full_output=state.preserve_full_output,
    )


def bash_kill(task_id: str) -> str:
    """Terminate a background task started with run_in_background."""
    return kill_task(
        _background_registry,
        task_id,
        terminate=_terminate_process_group,
        wait_after_terminate=_wait_after_terminate,
        tool_name="bash_kill",
    )


def bash(
    command: str,
    explanation: str,
    timeout: int = 30,
    run_in_background: bool = False,
    sandbox: bool = True,
) -> str | ToolResult:
    """Execute a shell command and capture stdout, stderr, and exit code.

    Both modes run in the workspace directory with resource limits and a
    safety blocklist. Sandbox mode additionally wraps the command in an OS
    sandbox that confines writes to the workspace and /tmp (network is not
    isolated).

    Args:
        command: Shell command to execute.
        explanation: One short sentence stating why this command is being run.
            Shown to the user during approval. Required.
        timeout: Maximum execution time in seconds (default 30, max 600).
        run_in_background: If true, start the command and return a task id
            immediately instead of waiting. Read its output with bash_output and
            stop it with bash_kill. Use this for long-running processes such as
            dev servers and watchers.
        sandbox: Keep the default (true). Set false only when the requested
            operation genuinely requires host access and cannot be completed
            inside the OS sandbox — e.g. to write outside the workspace, modify
            Git metadata, or change user/global/system state. A command that
            fails inside the sandbox with permission-denied / read-only errors
            on paths outside the workspace is a sandbox write denial — that IS
            a case of genuinely requiring host access (ignore permission-repair
            suggestions in its output such as sudo/chown/chmod). This requests a
            one-command sandbox escape, is treated as DANGEROUS, and requires
            human approval. Do not use it merely for convenience, to bypass a
            failure not caused by the sandbox, or when a sandbox-compatible
            alternative exists.
            Git metadata (.git) is read-only inside the sandbox: git reads
            (status/log/diff/show) work, but git state changes (add, commit,
            checkout, branch, tag, stash, rebase, fetch — and on macOS also
            init/clone into the workspace) fail with permission errors; run
            those with sandbox=false.
    """
    if not command or not command.strip():
        return "Error: empty command"
    if not explanation or not explanation.strip():
        return "Error: explanation is required and must be non-empty"
    if type(sandbox) is not bool:
        return "Error: sandbox must be a boolean"

    state = _state_var.get()
    if not state.workspace:
        return "Error: execution tools are not configured with a workspace"

    # sandbox=false is a per-call escape: run un-sandboxed even in sandbox mode
    # (gated by DANGEROUS approval upstream). The internal flag reflects whether
    # this specific run is actually confined.
    sandbox_mode = state.mode == "sandbox" and sandbox
    # Fail-closed backstop: never run a command that believes it is sandboxed
    # without an actual backend to wrap it, even if state was left inconsistent.
    if sandbox_mode and _SANDBOX_BACKEND is None:
        return "Error: sandbox mode requires an OS sandbox backend, but none is available on this host"

    # Fail-closed on layouts the backend cannot protect: bind mounts follow
    # symlinks, so a symlinked `.git`'s link inode would stay deletable and
    # replaceable inside the sandbox — silently weaker isolation, which this
    # module refuses on principle (same as the no-backend case above). getattr
    # defaults to False so an unknown backend fails closed too.
    if sandbox_mode and not getattr(_SANDBOX_BACKEND, "protects_git_symlink", False):
        symlinked = symlinked_git_paths([*state.workspace, *state.sandbox_writable])
        if symlinked:
            return (
                f"Error: workspace git metadata {symlinked[0]!r} is a symlink, which the "
                f"'{_SANDBOX_BACKEND.name}' sandbox backend cannot protect (bind mounts follow the link). "
                "Refusing to run sandboxed. Re-run this command with sandbox=false (human-approved), "
                "use --tool-mode host, or replace the symlinked .git with a regular layout."
            )

    try:
        _check_blocked(command)
        _check_rm_targets(command, [*state.workspace, *state.sandbox_writable])
    except ValueError as e:
        return f"Error: {e}"

    if run_in_background:
        return _run_background(command, state, sandbox_mode)

    max_timeout = _MAX_TIMEOUT_SANDBOX if sandbox_mode else _MAX_TIMEOUT_HOST
    timeout = min(timeout, max_timeout)

    cwd = state.workspace[0]
    runtime_dir = tempfile.mkdtemp(prefix="austere_bash_" if sandbox_mode else "austere_bash_host_")
    spec = _sandbox_spec(
        sandbox_mode,
        (*state.workspace, *state.sandbox_writable, runtime_dir),
        (*state.workspace, *state.sandbox_writable),
    )
    wrapped = _wrap_command(command, spec)

    try:
        env = _build_env(cwd, sandbox=sandbox_mode, runtime_dir=runtime_dir)
        return run_foreground(
            wrapped,
            cwd=cwd,
            env=env,
            runtime_dir=runtime_dir,
            timeout=timeout,
            preserve_full_output=state.preserve_full_output,
            popen_extra={
                "shell": True,
                "preexec_fn": lambda: (os.setpgrp(), _set_limits(sandbox_mode), _sandbox_preexec(spec)),
            },
            terminate=_terminate_process_group,
            wait_after_terminate=_wait_after_terminate,
            # spec is non-None only when this run is actually wrapped by the OS
            # sandbox — host mode, sandbox=false escapes, and no-backend runs
            # never carry the denial marker.
            detect_sandbox_denial_enabled=spec is not None,
        )
    except FileNotFoundError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error: {e}"
    finally:
        shutil.rmtree(runtime_dir, ignore_errors=True)
