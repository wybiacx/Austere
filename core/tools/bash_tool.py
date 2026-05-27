import os
import re
import resource
import shlex
import shutil
import subprocess
import tempfile

_MAX_OUTPUT_CHARS = 10_000
_MAX_TIMEOUT = 120

# Resource limits applied in the child process before exec.
_RLIMITS = {
    resource.RLIMIT_CPU: (60, 60),
    resource.RLIMIT_AS: (536870912, 536870912),
    resource.RLIMIT_NOFILE: (256, 256),
}

# Whether `unshare -r -n` is available for network + user namespace isolation.
_UNSHARE_AVAILABLE = shutil.which("unshare") is not None

# Substring blocklist — defence-in-depth, not a security boundary.
# LLM-generated commands are matched case-insensitively.
_BLOCKED = [
    # Destructive filesystem outside normal tempdir cleanup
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
    # Device mem (direct kernel mem access)
    "/dev/mem",
    "/dev/kmem",
    # Overwrite system / user config
    "> /etc/",
    "> ~/",
    ">> /etc/",
    # Misc dangerous
    "chroot ",
    "pivot_root",
    "setfacl ",
    "setfattr ",
    "write /dev",
    "cat /dev/sd",
]


_BLOCKED_RE = re.compile("|".join(re.escape(p) for p in _BLOCKED), re.IGNORECASE)
_SHELL_SEPARATORS = {";", "&&", "||", "|"}


def _check_blocked(command: str) -> None:
    m = _BLOCKED_RE.search(command)
    if m:
        raise ValueError(f"command blocked for safety: '{m.group()}' matched in '{command[:120]}'")


def _is_rm_command(token: str) -> bool:
    return token in {"rm", "rmdir"} or token.endswith("/rm") or token.endswith("/rmdir")


def _has_glob(token: str) -> bool:
    return any(char in token for char in "*?[")


def _check_rm_targets(command: str) -> None:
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
            if os.path.isabs(normalized):
                raise ValueError(f"absolute deletion targets are not allowed: {target}")

        if i < len(tokens) and tokens[i] in _SHELL_SEPARATORS:
            i += 1


def _set_limits() -> None:
    os.umask(0o077)
    for rlimit, soft_hard in _RLIMITS.items():
        try:
            resource.setrlimit(rlimit, soft_hard)
        except (ValueError, OSError):
            pass


def run_bash(command: str, timeout: int = 30) -> str:
    if not command or not command.strip():
        return "Error: empty command"

    try:
        _check_blocked(command)
        _check_rm_targets(command)
    except ValueError as e:
        return f"Error: {e}"

    timeout = min(timeout, _MAX_TIMEOUT)
    tmpdir = tempfile.mkdtemp(prefix="agentic_learn_bash_")

    # Wrap with unshare for network + user namespace isolation when available.
    if _UNSHARE_AVAILABLE:
        command = f"unshare -r -n -- sh -c {shlex.quote(command)}"

    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=tmpdir,
            env={"PATH": "/usr/bin:/bin", "HOME": tmpdir, "TMPDIR": tmpdir},
            preexec_fn=_set_limits,
        )
        parts = []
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
        shutil.rmtree(tmpdir, ignore_errors=True)


RUN_BASH_SCHEMA = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": "Shell command to execute. Runs in an isolated temporary directory with resource limits and network isolation.",
        },
        "timeout": {
            "type": "integer",
            "description": "Maximum execution time in seconds (default 30, max 120).",
        },
    },
    "required": ["command"],
}
