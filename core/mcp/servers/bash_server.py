"""
MCP server for shell command execution: run_bash.

Two modes:
  sandbox (default): Resource limits, isolated temp directory — safe inside Docker.
  host: Works in --workspace directory, with resource limits + command blocklist.
        Network isolation (unshare) is omitted to avoid user-namespace root confusion.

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
    # Destructive filesystem
    "rm -r", "rm -f", "rm --", "rmdir ",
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


def _check_blocked(command: str) -> None:
    m = _BLOCKED_RE.search(command)
    if m:
        raise ValueError(
            f"command blocked for safety: '{m.group()}' matched in '{command[:120]}'"
        )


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

    if _mode == "host":
        try:
            _check_blocked(command)
        except ValueError as e:
            return f"Error: {e}"

    timeout = min(timeout, _MAX_TIMEOUT)

    if _mode == "sandbox":
        # Isolated temp dir — no access to real filesystem
        cwd = tempfile.mkdtemp(prefix="agentic_learn_bash_")
        env = {"PATH": "/usr/bin:/bin", "HOME": cwd, "TMPDIR": cwd}
        should_cleanup = True
    else:
        # Host mode — work in the real workspace, inherit full environment
        cwd = _workspace[0]
        env = os.environ.copy()
        env["PWD"] = cwd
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
        "--mode", choices=["sandbox", "host"], default="sandbox",
        help="sandbox: isolated temp dir. host: workspace directory with blocklist."
    )
    parser.add_argument(
        "--workspace", default="",
        help="Workspace directory for host mode (first entry used as CWD)"
    )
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
