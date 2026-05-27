"""
MCP server for shell command execution: run_bash.

Two modes:
  sandbox (default): Resource limits, isolated temp directory, restricted env,
        and path guardrails.
  host: Works in --workspace directory, with resource limits, restricted env,
        command blocklist, and workspace path guardrails.

Usage:
  python -m core.mcp.servers.bash_server --mode sandbox
  python -m core.mcp.servers.bash_server --mode host --workspace /home/user/projects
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

_MAX_OUTPUT_CHARS = 10_000
_MAX_TIMEOUT = 120

_RLIMITS = {
    resource.RLIMIT_CPU: (60, 60),
    resource.RLIMIT_AS: (536870912, 536870912),
    resource.RLIMIT_NOFILE: (256, 256),
}

_UNSHARE_AVAILABLE = shutil.which("unshare") is not None

_BLOCKED = [
    # Destructive filesystem outside normal workspace cleanup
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
    "chmod ",
    "chown ",
    "chgrp ",
    "chattr ",
    "fdisk ",
    "parted ",
    "sfdisk ",
    # Privilege
    "sudo ",
    "su ",
    "pkexec ",
    "doas ",
    # System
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
    # Fork bomb
    ":(){",
    "forkbomb",
    # Mount
    "mount ",
    "umount ",
    # Device mem
    "/dev/mem",
    "/dev/kmem",
    # Overwrite system / user config
    "> /etc/",
    "> ~/",
    ">> /etc/",
    # Misc
    "chroot ",
    "pivot_root",
    "setfacl ",
    "setfattr ",
    "write /dev",
    "cat /dev/sd",
]


_BLOCKED_RE = re.compile("|".join(re.escape(p) for p in _BLOCKED), re.IGNORECASE)
_ABS_PATH_RE = re.compile(r"(?<![\w:.-])/(?:[^\s'\"`;|&<>()]+)")
_SHELL_SEPARATORS = {";", "&&", "||", "|"}


def _check_blocked(command: str) -> None:
    m = _BLOCKED_RE.search(command)
    if m:
        raise ValueError(f"command blocked for safety: '{m.group()}' matched in '{command[:120]}'")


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


def _set_limits() -> None:
    os.umask(0o077)
    for rlimit, soft_hard in _RLIMITS.items():
        try:
            resource.setrlimit(rlimit, soft_hard)
        except (ValueError, OSError):
            pass


@mcp.tool()
def run_bash(command: str, timeout: int = 30) -> str:
    """Execute a shell command and capture stdout, stderr, and exit code.

    Sandbox mode: runs in an isolated temp directory with resource limits.
    Host mode: runs in the workspace directory with resource limits and a
    safety blocklist.

    Args:
        command: Shell command to execute.
        timeout: Maximum execution time in seconds (default 30, max 120).
    """
    if not command or not command.strip():
        return "Error: empty command"

    try:
        _check_blocked(command)
        _check_paths(command, None if _mode == "sandbox" else _workspace)
        _check_rm_targets(command, None if _mode == "sandbox" else _workspace)
    except ValueError as e:
        return f"Error: {e}"

    timeout = min(timeout, _MAX_TIMEOUT)

    if _mode == "sandbox":
        # Private working dir plus path guardrails. OS-level filesystem
        # isolation still requires running the server inside a container.
        cwd = tempfile.mkdtemp(prefix="agentic_learn_bash_")
        env = {"PATH": "/usr/bin:/bin", "HOME": cwd, "TMPDIR": cwd}
        should_cleanup = True
    else:
        # Host mode — work in the real workspace with a restricted environment.
        cwd = _workspace[0]
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": cwd,
            "TMPDIR": cwd,
            "PWD": cwd,
        }
        should_cleanup = False

    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
            preexec_fn=_set_limits,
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
        "--mode",
        choices=["sandbox", "host"],
        default="sandbox",
        help="sandbox: isolated temp dir. host: workspace directory with blocklist.",
    )
    parser.add_argument("--workspace", default="", help="Workspace directory for host mode (first entry used as CWD)")
    args, _ = parser.parse_known_args()

    global _mode, _workspace
    _mode = args.mode

    if _mode == "host":
        _workspace = [p.strip() for p in args.workspace.split(",") if p.strip()]
        if not _workspace:
            print("Error: --mode host requires --workspace", file=sys.stderr)
            sys.exit(1)

    mcp.run()


if __name__ == "__main__":
    main()
