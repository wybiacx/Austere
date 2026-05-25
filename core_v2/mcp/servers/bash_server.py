"""
MCP server for shell command execution: bash.

Two modes:
  sandbox (default): Resource limits, isolated temp directory, restricted env,
        and path guardrails.
  host: Works in --workspace directory, with resource limits, restricted env,
        command blocklist, and workspace path guardrails.

Usage:
  python -m core_v2.mcp.servers.bash_server --mode sandbox
  python -m core_v2.mcp.servers.bash_server --mode host --workspace /home/user/projects
"""

import argparse
import os
import re
import resource
import shlex
import shutil
import subprocess
import sys
import tempfile

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("bash", log_level="WARNING")

_mode: str = "sandbox"
_workspace: list[str] = []
_minimal_env: bool = False
_env_allow: list[str] = []

_DEFAULT_WHITELIST = frozenset({
    "PATH", "HOME", "SHELL", "USER", "LOGNAME", "PWD",
    "LANG", "LC_ALL", "TERM",
    "VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV",
    "PYTHONPATH", "PYTHONUNBUFFERED",
    "NODE_PATH", "NVM_DIR",
    "CARGO_HOME", "RUSTUP_HOME", "GOPATH", "JAVA_HOME",
    "LD_LIBRARY_PATH",
    "SSH_AUTH_SOCK", "GPG_TTY",
    "DISPLAY", "WAYLAND_DISPLAY",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "COLORTERM", "NO_COLOR",
    "EDITOR", "VISUAL", "PAGER",
    "MAKEFLAGS",
})

_SENSITIVE_PATTERNS = re.compile(
    r".*(?:_API_KEY|_API_SECRET|_TOKEN|_SECRET|_PASSWORD|_CREDENTIAL|_SECRET_KEY)$",
    re.IGNORECASE,
)

_SENSITIVE_EXACT = frozenset({
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
})


def _is_sensitive(name: str) -> bool:
    if name in _SENSITIVE_EXACT:
        return True
    return bool(_SENSITIVE_PATTERNS.match(name))


def _build_env(cwd: str, *, sandbox: bool) -> dict[str, str]:
    if _minimal_env:
        env = {
            k: v for k, v in os.environ.items()
            if k in _DEFAULT_WHITELIST or k in _env_allow
        }
    else:
        env = {k: v for k, v in os.environ.items() if not _is_sensitive(k)}

    env["PWD"] = cwd
    if sandbox:
        env["HOME"] = cwd
        env["TMPDIR"] = cwd
    else:
        env.setdefault("HOME", cwd)
        env.setdefault("TMPDIR", cwd)
    if "PATH" not in env:
        env["PATH"] = "/usr/bin:/bin"
    return env


_MAX_OUTPUT_CHARS = 50_000
_MAX_TIMEOUT_SANDBOX = 120
_MAX_TIMEOUT_HOST = 600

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

_BLOCKED = [
    # Destructive filesystem outside normal workspace cleanup
    "mkfs", "mkswap", "swapon", "losetup",
    "dd if=", "of=/dev/sd", "of=/dev/hd", "of=/dev/xvd", "of=/dev/nvme",
    "> /dev/sd", "> /dev/hd", "> /dev/xvd", "> /dev/nvme",
    "chmod ", "chown ", "chgrp ", "chattr ",
    "fdisk ", "parted ", "sfdisk ",
    # Privilege
    "sudo ", "su ", "pkexec ", "doas ",
    # System
    "shutdown", "reboot", "halt", "poweroff",
    "systemctl ", "service ",
    "init 0", "init 6", "telinit ",
    "modprobe ", "insmod ", "rmmod ",
    # Signal-based killing
    "kill ", "killall ", "pkill ", "xkill ",
    # Firewall
    "iptables", "nft ", "ufw ",
    # Network backdoor / exfil
    "nc ", "ncat ", "netcat", "socat ",
    "telnet ", "ssh ", "scp ", "rsync ",
    "/dev/tcp", "/dev/udp",
    # Downloaders
    "wget ", "curl ", "fetch ", "axel ",
    "git clone", "git pull",
    # Fork bomb
    ":(){", "forkbomb",
    # Mount
    "mount ", "umount ",
    # Device mem
    "/dev/mem", "/dev/kmem",
    # Overwrite system / user config
    "> /etc/", "> ~/", ">> /etc/",
    # Misc
    "chroot ", "pivot_root",
    "setfacl ", "setfattr ",
    "write /dev", "cat /dev/sd",
]


_BLOCKED_RE = re.compile("|".join(re.escape(p) for p in _BLOCKED), re.IGNORECASE)
_ABS_PATH_RE = re.compile(r"(?<![\w:.-])/(?:[^\s'\"`;|&<>()]+)")
_SHELL_SEPARATORS = {";", "&&", "||", "|"}


def _check_blocked(command: str) -> None:
    m = _BLOCKED_RE.search(command)
    if m:
        raise ValueError(
            f"command blocked for safety: '{m.group()}' matched in '{command[:120]}'"
        )


def _is_inside(path: str, root: str) -> bool:
    path_real = os.path.realpath(os.path.expanduser(path))
    root_real = os.path.realpath(os.path.expanduser(root))
    return path_real == root_real or path_real.startswith(root_real + os.sep)


def _check_path_token(token: str, roots: list[str] | None) -> None:
    if token.startswith("~"):
        raise ValueError(f"home-directory paths are not allowed: {token}")

    path_parts = [part for part in token.split("/") if part]
    if ".." in path_parts:
        raise ValueError(f"parent-directory traversal is not allowed: {token}")

    if not os.path.isabs(token):
        return

    if roots is None:
        raise ValueError(f"absolute paths are not allowed in bash sandbox mode: {token}")

    if not any(_is_inside(token, root) for root in roots):
        raise ValueError(f"path is outside allowed workspace: {token}")


def _check_paths(command: str, roots: list[str] | None) -> None:
    try:
        tokens = shlex.split(command)
    except ValueError as e:
        raise ValueError(f"invalid shell syntax: {e}") from e

    for token in tokens:
        _check_path_token(token, roots)
    for match in _ABS_PATH_RE.finditer(command):
        _check_path_token(match.group(0), roots)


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
    os.umask(0o077)
    limits = _SANDBOX_RLIMITS if sandbox else _HOST_RLIMITS
    for rlimit, soft_hard in limits.items():
        try:
            resource.setrlimit(rlimit, soft_hard)
        except (ValueError, OSError):
            pass


@mcp.tool()
def bash(command: str, timeout: int = 30) -> str:
    """Execute a shell command and capture stdout, stderr, and exit code.

    Sandbox mode: runs in an isolated temp directory with tight resource limits.
    Host mode: runs in the workspace directory with generous limits and a
    safety blocklist.

    Args:
        command: Shell command to execute.
        timeout: Maximum execution time in seconds (default 30, max 120 sandbox / 600 host).
    """
    if not command or not command.strip():
        return "Error: empty command"

    try:
        _check_blocked(command)
        _check_paths(command, None if _mode == "sandbox" else _workspace)
        _check_rm_targets(command, None if _mode == "sandbox" else _workspace)
    except ValueError as e:
        return f"Error: {e}"

    sandbox = _mode == "sandbox"
    max_timeout = _MAX_TIMEOUT_SANDBOX if sandbox else _MAX_TIMEOUT_HOST
    timeout = min(timeout, max_timeout)

    if sandbox:
        cwd = tempfile.mkdtemp(prefix="agentic_learn_bash_")
        should_cleanup = True
    else:
        cwd = _workspace[0]
        should_cleanup = False

    env = _build_env(cwd, sandbox=sandbox)

    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
            preexec_fn=lambda: _set_limits(sandbox),
        )
        parts: list[str] = []
        if result.stdout:
            parts.append(result.stdout.rstrip())
        if result.stderr:
            parts.append(f"[stderr]\n{result.stderr.rstrip()}")
        parts.append(f"[exit code: {result.returncode}]")
        output = "\n".join(parts)
        if len(output) > _MAX_OUTPUT_CHARS:
            output = output[:_MAX_OUTPUT_CHARS] + f"\n[truncated to {_MAX_OUTPUT_CHARS} chars]"
        return output
    except subprocess.TimeoutExpired:
        return f"Error: command timed out after {timeout}s"
    except FileNotFoundError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error: {e}"
    finally:
        if should_cleanup:
            shutil.rmtree(cwd, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="MCP bash server")
    parser.add_argument(
        "--mode", choices=["sandbox", "host"], default="sandbox",
        help="sandbox: isolated temp dir. host: workspace directory with blocklist."
    )
    parser.add_argument(
        "--workspace", default="",
        help="Workspace directory for host mode (first entry used as CWD)"
    )
    parser.add_argument("--minimal-env", action="store_true", help="Only inherit whitelisted env vars")
    parser.add_argument("--env-allow", action="append", default=[], help="Extra env vars to inherit (repeatable)")
    args, _ = parser.parse_known_args()

    global _mode, _workspace, _minimal_env, _env_allow
    _mode = args.mode
    _minimal_env = args.minimal_env
    _env_allow = args.env_allow

    if _mode == "host":
        _workspace = [p.strip() for p in args.workspace.split(",") if p.strip()]
        if not _workspace:
            print("Error: --mode host requires --workspace", file=sys.stderr)
            sys.exit(1)

    mcp.run()


if __name__ == "__main__":
    main()
