from __future__ import annotations

import atexit
import shutil
import tempfile
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field

from austere.core.resources import AustereResourceResolver
from austere.core.tools.implementations.filesystem.common import _normalize_workspace_paths


@dataclass
class _FilesystemState:
    mode: str = "sandbox"
    workspace: list[str] = field(default_factory=list)
    readonly_roots: list[str] = field(default_factory=list)
    readonly_roots_provider: Callable[[], list[str]] | None = None
    resource_resolver: AustereResourceResolver | None = None
    sandbox_root: str | None = None


_default_state = _FilesystemState()
_state_var: ContextVar[_FilesystemState] = ContextVar("austere_filesystem_state", default=_default_state)


def _apply_config(
    state: _FilesystemState,
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    readonly_roots: list[str] | None = None,
    readonly_roots_provider: Callable[[], list[str]] | None = None,
    resource_resolver: AustereResourceResolver | None = None,
) -> None:
    _cleanup_state(state)
    state.mode = mode
    state.readonly_roots = _normalize_workspace_paths(readonly_roots or [])
    state.readonly_roots_provider = readonly_roots_provider
    state.resource_resolver = resource_resolver
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for filesystem host mode")
        state.workspace = _normalize_workspace_paths(workspace)
    else:
        state.workspace = []


def configure(
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    readonly_roots: list[str] | None = None,
    readonly_roots_provider: Callable[[], list[str]] | None = None,
    resource_resolver: AustereResourceResolver | None = None,
) -> None:
    _apply_config(
        _default_state,
        mode=mode,
        workspace=workspace,
        readonly_roots=readonly_roots,
        readonly_roots_provider=readonly_roots_provider,
        resource_resolver=resource_resolver,
    )


def _cleanup_state(state: _FilesystemState) -> None:
    if state.sandbox_root is not None:
        shutil.rmtree(state.sandbox_root, ignore_errors=True)
        state.sandbox_root = None


def cleanup() -> None:
    _cleanup_state(_state_var.get())


def _get_sandbox_root() -> str:
    state = _state_var.get()
    if state.sandbox_root is None:
        state.sandbox_root = tempfile.mkdtemp(prefix="austere_fs_")
        atexit.register(lambda root=state.sandbox_root: shutil.rmtree(root, ignore_errors=True))
    return state.sandbox_root
