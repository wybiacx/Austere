from __future__ import annotations

import os
import re

from austere.core.resources import ResourceCapability, ResourceError
from austere.core.resources.memory import DEFAULT_PROJECT_MEMORY_INDEX, project_index_path_for_memory_uri_path
from austere.core.tools.implementations.filesystem.common import _normalize_workspace_paths
from austere.core.tools.implementations.filesystem.state import _FilesystemState, _state_var

_PATH = os.path
_IS_WINDOWS = os.name == "nt"

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _is_drive_relative(path: str) -> bool:
    drive, tail = _PATH.splitdrive(path)
    return bool(drive and tail and not _PATH.isabs(path))


def _is_windows_root_relative(path: str) -> bool:
    drive, _ = _PATH.splitdrive(path)
    return _IS_WINDOWS and not drive and _PATH.isabs(path)


def _has_windows_reserved_name(path: str) -> bool:
    if not _IS_WINDOWS:
        return False
    for component in re.split(r"[\\/]+", path):
        if not component or re.fullmatch(r"[A-Za-z]:", component):
            continue
        name = component.rstrip(" .").rstrip(":").split(".", 1)[0].upper()
        if name in _WINDOWS_RESERVED_NAMES:
            return True
    return False


def _validate_user_path(path: str) -> None:
    if "\x00" in path:
        raise PermissionError("null bytes are not allowed in paths")
    if _is_drive_relative(path):
        raise PermissionError("drive-relative paths are not allowed")
    if _is_windows_root_relative(path):
        raise PermissionError("root-relative paths without a drive are not allowed")
    if _has_windows_reserved_name(path):
        raise PermissionError("Windows reserved device names are not allowed in paths")


def _canonical(path: str) -> str:
    return _PATH.normcase(_PATH.realpath(_PATH.expanduser(path)))


def _readonly_roots(state: _FilesystemState) -> list[str]:
    roots = list(state.readonly_roots)
    if state.readonly_roots_provider is not None:
        try:
            roots.extend(state.readonly_roots_provider())
        except Exception as exc:
            raise PermissionError("could not resolve read-only filesystem roots") from exc
    return _normalize_workspace_paths(roots, path_module=_PATH)


def _is_inside(path: str, root: str) -> bool:
    path_real = _canonical(path)
    root_real = _canonical(root)
    try:
        return _PATH.commonpath([path_real, root_real]) == root_real
    except ValueError:
        return False


def _is_resource_uri(path: str) -> bool:
    return path.startswith("austere://")


def _is_memory_resource_uri(path: str) -> bool:
    return path == "austere://memory" or path.startswith("austere://memory/")


def _display_path_for_resource(safe_path: str, original_path: str) -> str:
    if not _is_memory_resource_uri(original_path):
        return safe_path
    resolver = _state_var.get().resource_resolver
    if resolver is None:
        return original_path
    return resolver.display_uri_for_path(safe_path) or original_path


def _ensure_project_memory_index(safe_path: str, original_path: str) -> None:
    if not _is_memory_resource_uri(original_path):
        return
    display_path = _display_path_for_resource(safe_path, original_path)
    index_file = project_index_path_for_memory_uri_path(safe_path, display_path)
    if index_file is None:
        return
    if not index_file.exists():
        index_file.write_text(DEFAULT_PROJECT_MEMORY_INDEX, encoding="utf-8")


def _resolve_resource_uri(path: str, capability: ResourceCapability) -> str:
    state = _state_var.get()
    resolver = state.resource_resolver
    if resolver is None:
        raise PermissionError("Austere resource URIs are not supported by this filesystem tool")
    try:
        resolved = resolver.resolve(path, capability)
    except ResourceError as exc:
        raise PermissionError(str(exc)) from exc
    if resolved.path is None:
        raise PermissionError(f"resource {path!r} is not backed by a filesystem path")
    return str(resolved.path)


def _resolve(
    path: str,
    *,
    allow_readonly: bool = False,
    require_in_scope: bool = True,
    resource_capability: ResourceCapability | None = None,
) -> str:
    """Resolve path with full symlink resolution, checking workspace bounds.

    Relative paths are resolved against the first workspace directory (not
    the process CWD), so the workspace behaves as the agent's effective
    working directory for file operations. Both tool modes scope to the
    workspace; the OS-level sandbox applies to shell commands only.

    `require_in_scope=False` lets a path outside every workspace root resolve
    instead of raising, so out-of-scope access can be gated by tool approval
    (out-of-scope writes escalate to a manual-approval risk; reads are allowed).
    It does NOT relax the read-only tool-output-store guard — that store is
    never writable regardless of scope.
    """
    if _is_resource_uri(path):
        capability = resource_capability or (
            ResourceCapability.READ_TEXT if allow_readonly else ResourceCapability.WRITE_TEXT
        )
        return _resolve_resource_uri(path, capability)

    _validate_user_path(path)
    expanded = _PATH.expanduser(path)
    state = _state_var.get()
    readonly_roots = _readonly_roots(state)
    if not state.workspace:
        raise PermissionError("filesystem tools are not configured with a workspace")

    # resolve relative paths against workspace root
    if not _PATH.isabs(expanded):
        expanded = _PATH.join(state.workspace[0], expanded)

    real = _PATH.realpath(expanded)

    for readonly_root in readonly_roots:
        if _is_inside(real, readonly_root):
            if allow_readonly:
                return real
            raise PermissionError(f"Path '{path}' is inside a read-only tool output store")

    for ws in state.workspace:
        if _is_inside(real, ws):
            return real

    if not require_in_scope:
        return real

    raise PermissionError(f"Path '{path}' is outside allowed workspace")


def is_path_in_scope(path: str, state: _FilesystemState) -> bool:
    """Pure scope check for tool risk resolution — never raises.

    Runs in `ToolExecutor._enrich_invocation` (outside the toolset's contextvar
    binding), so it takes the toolset state explicitly instead of reading
    `_state_var`. It MUST mirror `_resolve`'s resolution: relative paths are
    joined to the first workspace root and fully realpath-resolved BEFORE the
    inside check, so `../outside.txt` and out-of-tree symlinks are correctly
    classified out-of-scope (otherwise an escaping write would be auto-approved).
    Managed resource URIs (e.g. austere://memory) are in-scope. Any unexpected
    error degrades to out-of-scope so the caller escalates to approval rather
    than silently auto-approving something it could not classify.
    """
    try:
        if _is_resource_uri(path):
            return True
        _validate_user_path(path)
        if not state.workspace:
            return True
        expanded = _PATH.expanduser(path)
        if not _PATH.isabs(expanded):
            expanded = _PATH.join(state.workspace[0], expanded)
        real = _PATH.realpath(expanded)
        return any(_is_inside(real, ws) for ws in state.workspace)
    except Exception:
        return False
