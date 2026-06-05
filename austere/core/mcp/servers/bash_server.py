"""
MCP server for shell command execution: bash.

Two modes:
  sandbox (default): Isolated temp directory, network namespace isolation
        (unshare --net), process group containment, resource limits,
        restricted env, and path guardrails.
  host: Works in --workspace directory, with resource limits, restricted env,
        command blocklist, process group containment, and workspace path
        guardrails.

The command blocklist is tiered: a hard red line (irreversible disk/boot damage,
privilege escalation, fork bombs, mount/chroot, system-config overwrite) is
always refused; a guarded tier (networking, downloads, permission tweaks,
indirect-execution channels) is refused unless --trust is passed.

--trust is NOT a security boundary. Once it allows inline interpreters (python
-c, bash -c, …) the workspace path guardrail becomes best-effort: under --trust
it also stops rejecting shell expansion ($(...), $VAR) so ordinary shell usage
works, and it still rejects literal ($-free) out-of-workspace paths but a
runtime-constructed path slips through. In host mode there is no OS-level
isolation, so under --trust the
only real control is per-command human approval — keep approval manual. For
untrusted automation use sandbox mode, which retains `unshare --net` and an
isolated temp dir even under --trust, bounding the blast radius.

Usage:
  python -m austere.core.mcp.servers.bash_server --mode sandbox
  python -m austere.core.mcp.servers.bash_server --mode host --workspace /home/user/projects
  python -m austere.core.mcp.servers.bash_server --mode host --workspace /proj --trust
"""

import argparse
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlparse

from mcp.server.fastmcp import FastMCP

try:
    import resource
except ModuleNotFoundError:  # pragma: no cover - Windows import compatibility
    resource = None

mcp = FastMCP("bash", log_level="WARNING")

_mode: str = "sandbox"
_workspace: list[str] = []
_minimal_env: bool = False
_env_allow: list[str] = []
_trust: bool = False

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
    if _minimal_env:
        env = {k: v for k, v in os.environ.items() if k in _DEFAULT_WHITELIST or k in _env_allow}
    else:
        env = {k: v for k, v in os.environ.items() if not _is_sensitive(k)}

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


# Hard red line: patterns refused even with --trust. These cause host-level
# irreversible damage or escape the sandbox/path guardrails entirely, so no
# trust level should let them through.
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
    # Privilege escalation (defeats isolation / path guardrails once it succeeds)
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

# Guarded: blocked by default, allowed under --trust. These are risky but a
# legitimate need exists in a trusted workspace (networking, package installs,
# inline scripts). Under --trust the real safety boundary is per-command
# approval plus sandbox/host isolation — NOT this list.
_GUARDED = [
    # File permission / attribute changes
    "chmod ",
    "chown ",
    "chgrp ",
    "chattr ",
    "setfacl ",
    "setfattr ",
    # System control
    "shutdown",
    "reboot",
    "halt",
    "poweroff",
    "systemctl ",
    "service ",
    "init 0",
    "init 6",
    "telinit ",
    "modprobe ",
    "insmod ",
    "rmmod ",
    # Signal-based killing
    "kill ",
    "killall ",
    "pkill ",
    "xkill ",
    # Firewall
    "iptables",
    "nft ",
    "ufw ",
    # Network backdoor / exfil
    "nc ",
    "ncat ",
    "netcat",
    "socat ",
    "telnet ",
    "ssh ",
    "scp ",
    "rsync ",
    "/dev/tcp",
    "/dev/udp",
    # Downloaders
    "wget ",
    "curl ",
    "fetch ",
    "axel ",
    "git clone",
    "git pull",
    # Indirect execution / string-to-command channels. Static path / blocklist
    # analysis cannot see through these — a path like /etc/passwd can be
    # synthesized at runtime via printf "\x2f..." | xargs cat, or commands
    # can arrive base64-encoded and be piped to `sh`. Block the common
    # "decode-or-construct then execute" tools instead of trying to outsmart
    # them statically. This does NOT close the class — see
    # doc/v2_architecture.md §7 "Sandbox 威胁模型与硬化路线". Once --trust lifts
    # this group the rest of the guarded list is bypassable too, by design.
    "xargs ",
    "base64 -d",
    "base64 --decode",
    "xxd -r",
    "xxd --revert",
    "bash -c",
    "sh -c",
    "zsh -c",
    "python -c",
    "python3 -c",
    "perl -e",
    "perl -E",
    "ruby -e",
    "node -e",
    "node -p",
    "node --eval",
    "eval ",
]


def _blocked_pattern(pattern: str) -> str:
    return r"\s+".join(re.escape(part) for part in pattern.split(" "))


_HARD_RED_LINE_RE = re.compile("|".join(_blocked_pattern(p) for p in _HARD_RED_LINE), re.IGNORECASE)
_GUARDED_RE = re.compile("|".join(_blocked_pattern(p) for p in _GUARDED), re.IGNORECASE)
_ABS_PATH_RE = re.compile(r"(?<![\w:.-])/(?:[^\s'\"`;|&<>()]+)")
_HTTP_URL_RE = re.compile(r"https?://[^\s'\"`;|&<>()]+", re.IGNORECASE)
_SHELL_PATH_EXPANSION_RE = re.compile(r"\$\(|\$\{|\$[A-Za-z_]")
_SHELL_SEPARATORS = {";", "&&", "||", "|", "&"}
_COMMAND_WRAPPERS = {"command", "exec", "nohup"}
_ENV_COMMANDS = {"env"}
_REDIRECT_OPERATORS = {"<", ">", ">>", ">|", "<>", "&>", "&>>"}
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
    if _trust:
        return
    m = _GUARDED_RE.search(command)
    if m:
        raise ValueError(f"command blocked for safety: '{m.group()}' matched in '{command[:120]}'")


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


def _check_shell_expansion(token: str, roots: list[str] | None) -> None:
    if _SHELL_PATH_EXPANSION_RE.search(token):
        # Under host --trust, allow shell expansion / command substitution.
        # Trust already concedes the path guardrail is best-effort (it cannot
        # resolve runtime expansion) and permits inline interpreters, so
        # rejecting benign $(...) / $VAR while allowing python -c is
        # inconsistent. Literal ($-free) out-of-workspace paths are still
        # rejected below. Sandbox mode (roots is None) stays strict.
        if _trust and roots is not None:
            return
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

    _check_shell_expansion(token, roots)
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

    _check_shell_expansion(token, roots)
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

    for role, token in _iter_token_roles(tokens):
        if role in {"non_path", "fd_redirect"}:
            continue
        if role == "command":
            _check_command_token(token, roots)
            continue
        _check_strict_path_token(token, roots)


def _is_rm_command(token: str) -> bool:
    return token in {"rm", "rmdir"} or token.endswith("/rm") or token.endswith("/rmdir")


def _has_glob(token: str) -> bool:
    return any(char in token for char in "*?[")


def _is_workspace_root(path: str, roots: list[str] | None) -> bool:
    if roots is None:
        return False
    real = os.path.realpath(os.path.expanduser(path))
    return any(real == os.path.realpath(os.path.expanduser(root)) for root in roots)


def _check_rm_targets(command: str, roots: list[str] | None) -> None:
    try:
        tokens = shlex.split(command)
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


def _set_limits(sandbox: bool) -> None:
    if resource is None:
        return
    os.umask(0o077)
    limits = _SANDBOX_RLIMITS if sandbox else _HOST_RLIMITS
    for rlimit, soft_hard in limits.items():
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


@mcp.tool()
def bash(command: str, explanation: str, timeout: int = 30) -> str:
    """Execute a shell command and capture stdout, stderr, and exit code.

    Sandbox mode: runs in an isolated temp directory with tight resource limits.
    Host mode: runs in the workspace directory with generous limits and a
    safety blocklist.

    Args:
        command: Shell command to execute.
        explanation: One short sentence stating why this command is being run.
            Shown to the user during approval. Required.
        timeout: Maximum execution time in seconds (default 30, max 120 sandbox / 600 host).
    """
    if not command or not command.strip():
        return "Error: empty command"
    if not explanation or not explanation.strip():
        return "Error: explanation is required and must be non-empty"

    try:
        _check_blocked(command)
        _check_paths(command, None if _mode == "sandbox" else _workspace)
        _check_rm_targets(command, None if _mode == "sandbox" else _workspace)
    except ValueError as e:
        return f"Error: {e}"

    sandbox = _mode == "sandbox"
    max_timeout = _MAX_TIMEOUT_SANDBOX if sandbox else _MAX_TIMEOUT_HOST
    timeout = min(timeout, max_timeout)
    command = _wrap_command(command, sandbox)

    if sandbox:
        cwd = tempfile.mkdtemp(prefix="austere_bash_")
        runtime_dir = cwd
        should_cleanup = True
    else:
        cwd = _workspace[0]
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
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _terminate_process_group(proc)
                if not _wait_after_terminate(proc):
                    return f"Error: command timed out after {timeout}s and could not be terminated"
                return f"Error: command timed out after {timeout}s"

            stdout_file.flush()
            stderr_file.flush()
            stdout_file.seek(0)
            stderr_file.seek(0)
            stdout = stdout_file.read()
            stderr = stderr_file.read()
        parts: list[str] = []
        if stdout:
            parts.append(stdout.rstrip())
        if stderr:
            parts.append(f"[stderr]\n{stderr.rstrip()}")
        parts.append(f"[exit code: {proc.returncode}]")
        output = "\n".join(parts)
        if len(output) > _MAX_OUTPUT_CHARS:
            output = output[:_MAX_OUTPUT_CHARS] + f"\n[truncated to {_MAX_OUTPUT_CHARS} chars]"
        return output
    except FileNotFoundError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error: {e}"
    finally:
        if should_cleanup:
            shutil.rmtree(runtime_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="MCP bash server")
    parser.add_argument(
        "--mode",
        choices=["sandbox", "host"],
        default="sandbox",
        help="sandbox: isolated temp dir. host: workspace directory with blocklist.",
    )
    parser.add_argument("--workspace", default="", help="Workspace directory for host mode (first entry used as CWD)")
    parser.add_argument("--minimal-env", action="store_true", help="Only inherit whitelisted env vars")
    parser.add_argument("--env-allow", action="append", default=[], help="Extra env vars to inherit (repeatable)")
    parser.add_argument(
        "--trust",
        action="store_true",
        help=(
            "Relax the blocklist to the hard red line only (irreversible disk damage, "
            "privilege escalation, fork bombs, system-config overwrite). Allows networking, "
            "downloads, and inline scripts. NOT a security boundary: inline interpreters make "
            "the path guardrail best-effort; in host mode (no OS isolation) safety then relies "
            "on per-command approval. Sandbox mode still bounds the blast radius under --trust."
        ),
    )
    args, _ = parser.parse_known_args()

    global _mode, _workspace, _minimal_env, _env_allow, _trust
    _mode = args.mode
    _minimal_env = args.minimal_env
    _env_allow = args.env_allow
    _trust = args.trust

    if _mode == "host":
        _workspace = [p.strip() for p in args.workspace.split(",") if p.strip()]
        if not _workspace:
            print("Error: --mode host requires --workspace", file=sys.stderr)
            sys.exit(1)
    elif _mode == "sandbox" and not _UNSHARE_AVAILABLE:
        # sandbox mode promises network namespace isolation via `unshare --net`.
        # If unshare is missing (e.g. macOS, minimal container images), we
        # cannot deliver that promise — fail loudly instead of silently
        # downgrading to a plain shell.
        print(
            "Error: --mode sandbox requires the `unshare` binary for network "
            "isolation, but it was not found on PATH. Install util-linux "
            "(Linux) or run with --mode host instead.",
            file=sys.stderr,
        )
        sys.exit(1)

    mcp.run()


if __name__ == "__main__":
    main()
