from __future__ import annotations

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
    # None = read_file never attaches image content (fail-closed): the gate
    # is only open when the app layer injects a closure that reports the
    # resolved model capability vision=True at call time.
    vision_capability: Callable[[], bool] | None = None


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
    vision_capability: Callable[[], bool] | None = None,
) -> None:
    state.mode = mode
    state.readonly_roots = _normalize_workspace_paths(readonly_roots or [])
    state.readonly_roots_provider = readonly_roots_provider
    state.resource_resolver = resource_resolver
    state.vision_capability = vision_capability
    # Both modes scope to the workspace; the OS-level sandbox for shell
    # commands lives in the shell toolset, not here.
    if not workspace:
        raise ValueError(f"workspace is required for filesystem {mode} mode")
    state.workspace = _normalize_workspace_paths(workspace)


def configure(
    *,
    mode: str = "sandbox",
    workspace: list[str] | None = None,
    readonly_roots: list[str] | None = None,
    readonly_roots_provider: Callable[[], list[str]] | None = None,
    resource_resolver: AustereResourceResolver | None = None,
    vision_capability: Callable[[], bool] | None = None,
) -> None:
    _apply_config(
        _default_state,
        mode=mode,
        workspace=workspace,
        readonly_roots=readonly_roots,
        readonly_roots_provider=readonly_roots_provider,
        resource_resolver=resource_resolver,
        vision_capability=vision_capability,
    )
