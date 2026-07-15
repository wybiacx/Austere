"""Shared execution-tool configuration state for the shell servers.

One `_ExecutionState` dataclass serves both platforms (union of fields; the
Windows-only `backend` field is ignored on POSIX). Each platform keeps its own
ContextVar and default state so posix/windows configuration stays fully
isolated — the Windows guard tests run on POSIX hosts and must never clobber
the POSIX defaults mid-suite. Platform validation (`configure`/`_apply_config`)
stays in the facades because the rules genuinely differ.
"""

from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class _ExecutionState:
    mode: str = "sandbox"
    workspace: list[str] = field(default_factory=list)
    # User-configured extra sandbox-writable roots, realpath-normalized at
    # configure time and treated like workspace roots by the sandbox spec
    # (git-metadata protection, symlink guard, rm-target guard). Always empty
    # in host mode; ignored on Windows (no sandbox mode).
    sandbox_writable: list[str] = field(default_factory=list)
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    # Windows shell backend selection (auto/powershell/cmd); ignored on POSIX.
    backend: str = "auto"
    preserve_full_output: bool = False


_posix_default_state = _ExecutionState()
_posix_state_var: ContextVar[_ExecutionState] = ContextVar(
    "austere_posix_execution_state", default=_posix_default_state
)

_windows_default_state = _ExecutionState()
_windows_state_var: ContextVar[_ExecutionState] = ContextVar(
    "austere_windows_execution_state", default=_windows_default_state
)
