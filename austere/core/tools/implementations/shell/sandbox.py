"""OS sandbox backends for POSIX shell execution.

A backend either wraps the command string (unshare, bwrap, sandbox-exec) or
applies restrictions in the forked child via preexec (Landlock). Both hooks
always exist; wrapper backends leave `preexec` a no-op and vice versa.

Adding a backend: implement the `SandboxBackend` protocol and insert it into
`_BACKEND_ORDER` (platform-conditional when needed) — the facades stay
untouched. `SandboxSpec` carries what the sandboxed process may reach; the
unshare backend only honors `allow_network`, while future bwrap/Landlock/
Seatbelt backends bind or allow exactly `writable_roots`.

Only the POSIX facade imports this module; Windows has no sandbox mode.
"""

from __future__ import annotations

import shlex
import shutil
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class SandboxSpec:
    """Declarative description of what the sandboxed process may touch."""

    allow_network: bool = False
    # Roots the sandboxed process may write to (e.g. cwd + runtime dir).
    writable_roots: tuple[str, ...] = ()


@runtime_checkable
class SandboxBackend(Protocol):
    name: str

    def available(self) -> bool:
        """Probe whether this backend can run on this host."""
        ...

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        """Return the (possibly wrapped) shell command string."""
        ...

    def preexec(self, spec: SandboxSpec) -> None:
        """Apply in-process restrictions in the forked child."""
        ...


class UnshareNetBackend:
    """Network-namespace isolation only (`unshare --net`); Linux-only in practice."""

    name = "unshare-net"

    def available(self) -> bool:
        return shutil.which("unshare") is not None

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        if spec.allow_network:
            return command
        return f"unshare --net bash -c {shlex.quote(command)}"

    def preexec(self, spec: SandboxSpec) -> None:
        return None


UNSHARE_NET = UnshareNetBackend()

# Probe order for backend selection, strongest first. Future backends (bwrap,
# Landlock, Seatbelt) slot in here without touching the facades.
_BACKEND_ORDER: tuple[SandboxBackend, ...] = (UNSHARE_NET,)


def select_backend() -> SandboxBackend | None:
    """Return the first available backend, or None when the host has none."""
    for backend in _BACKEND_ORDER:
        if backend.available():
            return backend
    return None
