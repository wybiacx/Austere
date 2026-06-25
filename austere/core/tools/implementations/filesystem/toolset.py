"""
First-party filesystem tool implementation.

Two modes:
  sandbox (default): Relative paths only, rooted in a private temp directory.
  host: Paths restricted to --workspace directories.
"""

import atexit
import datetime
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat as stat_module
import tempfile
import uuid
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from austere.core.persistence.checkpoint import FileMutationOperation, WorkspaceMutation
from austere.core.resources import AustereResourceResolver, ResourceCapability, ResourceError
from austere.core.resources.memory import DEFAULT_PROJECT_MEMORY_INDEX, project_index_path_for_memory_uri_path
from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.result import FilesystemEffect, FilesystemEffectKind, ToolResult
from austere.core.tools.flow.execution_context import get_tool_execution_context

T = TypeVar("T")


@dataclass
class _FilesystemState:
    mode: str = "sandbox"
    workspace: list[str] = field(default_factory=list)
    readonly_roots: list[str] = field(default_factory=list)
    readonly_roots_provider: Callable[[], list[str]] | None = None
    resource_resolver: AustereResourceResolver | None = None
    sandbox_root: str | None = None


@dataclass(frozen=True)
class _PreparedReplace:
    preview: ToolPreview
    message: str = ""
    safe_path: str = ""
    display_path: str = ""
    content: str = ""
    updated: str = ""
    replaced_count: int = 0


_default_state = _FilesystemState()
_state_var: ContextVar[_FilesystemState] = ContextVar("austere_filesystem_state", default=_default_state)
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


class FilesystemToolset:
    """Bound first-party filesystem tools with per-provider state."""

    def __init__(
        self,
        *,
        mode: str = "sandbox",
        workspace: list[str] | None = None,
        readonly_roots: list[str] | None = None,
        readonly_roots_provider: Callable[[], list[str]] | None = None,
        resource_resolver: AustereResourceResolver | None = None,
    ) -> None:
        self._state = _FilesystemState()
        _apply_config(
            self._state,
            mode=mode,
            workspace=workspace,
            readonly_roots=readonly_roots,
            readonly_roots_provider=readonly_roots_provider,
            resource_resolver=resource_resolver,
        )

    def _call(self, func: Callable[..., T], *args, **kwargs) -> T:
        token = _state_var.set(self._state)
        try:
            return func(*args, **kwargs)
        finally:
            _state_var.reset(token)

    def find_files(
        self,
        path: str = ".",
        include: str = "*",
        exclude: str = "",
        max_results: int = 100,
        max_depth: int = 5,
        include_dirs: bool = False,
    ) -> str:
        return self._call(
            find_files,
            path=path,
            include=include,
            exclude=exclude,
            max_results=max_results,
            max_depth=max_depth,
            include_dirs=include_dirs,
        )

    def read_file(self, file_path: str, offset: int = 0, limit: int = -1) -> str:
        return self._call(read_file, file_path=file_path, offset=offset, limit=limit)

    def write_file(self, file_path: str, content: str, encoding: str = "utf-8") -> str | ToolResult:
        return self._call(write_file, file_path=file_path, content=content, encoding=encoding)

    def update_file(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> str | ToolResult:
        return self._call(
            update_file,
            file_path=file_path,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
        )

    def preview_update_file(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> str:
        return self._call(
            preview_update_file,
            file_path=file_path,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
        )

    def preview_update(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> ToolPreview:
        return self._call(
            preview_update,
            file_path=file_path,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
        )

    def preflight_update(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> ToolPreflight:
        return self._call(
            preflight_update,
            file_path=file_path,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
        )

    def preview_write(
        self,
        file_path: str,
        content: str,
        max_diff_chars: int = 20_000,
        encoding: str = "utf-8",
    ) -> ToolPreview:
        return self._call(
            preview_write,
            file_path=file_path,
            content=content,
            max_diff_chars=max_diff_chars,
            encoding=encoding,
        )

    def preflight_write(
        self,
        file_path: str,
        content: str,
        encoding: str = "utf-8",
    ) -> ToolPreflight:
        return self._call(preflight_write, file_path=file_path, content=content, encoding=encoding)

    def list_directory(self, path: str = ".", depth: int = 1) -> str:
        return self._call(list_directory, path=path, depth=depth)

    def grep(
        self,
        pattern: str,
        path: str = ".",
        include: str = "*",
        exclude: str = "",
        max_matches: int = 50,
        max_depth: int = 5,
        ignore_case: bool = False,
        literal: bool = False,
        context_lines: int = 0,
    ) -> str:
        return self._call(
            grep,
            pattern=pattern,
            path=path,
            include=include,
            exclude=exclude,
            max_matches=max_matches,
            max_depth=max_depth,
            ignore_case=ignore_case,
            literal=literal,
            context_lines=context_lines,
        )

    def file_info(self, file_path: str) -> str:
        return self._call(file_info, file_path=file_path)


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


def _normalize_workspace_paths(paths: list[str]) -> list[str]:
    return [_PATH.realpath(_PATH.abspath(_PATH.expanduser(p))) for p in paths]


def _readonly_roots(state: _FilesystemState) -> list[str]:
    roots = list(state.readonly_roots)
    if state.readonly_roots_provider is not None:
        try:
            roots.extend(state.readonly_roots_provider())
        except Exception:
            pass
    return _normalize_workspace_paths(roots)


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
    resource_capability: ResourceCapability | None = None,
) -> str:
    """Resolve path with full symlink resolution, checking workspace bounds.

    In host mode, relative paths are resolved against the first workspace
    directory (not the process CWD), so the workspace behaves as the agent's
    effective working directory for file operations.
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
    if state.mode == "sandbox":
        root = _get_sandbox_root()
        if _PATH.isabs(expanded):
            real = _PATH.realpath(expanded)
            if _is_inside(real, root):
                return real
            if allow_readonly:
                for readonly_root in readonly_roots:
                    if _is_inside(real, readonly_root):
                        return real
            raise PermissionError(f"Path '{path}' escapes filesystem sandbox")
        # relative path: resolve against sandbox root
        real = _PATH.realpath(_PATH.join(root, expanded))
        if _is_inside(real, root):
            return real
        raise PermissionError(f"Path '{path}' escapes filesystem sandbox")

    # host mode: resolve relative paths against workspace root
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

    raise PermissionError(f"Path '{path}' is outside allowed workspace")


_FIND_FILES_MAX_RESULTS = 500
_FIND_FILES_MAX_DEPTH = 10


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def _relative_posix(path: str, root: str) -> str:
    rel = os.path.relpath(path, root)
    if rel == ".":
        return "."
    return rel.replace(os.sep, "/")


def _split_globs(patterns: str) -> list[str]:
    return [pattern.strip() for pattern in patterns.split(",") if pattern.strip()]


def _matches_any_glob(rel_path: str, basename: str, patterns: list[str]) -> bool:
    if not patterns:
        return False
    return any(fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(basename, pattern) for pattern in patterns)


def _matches_exclude_glob(rel_path: str, basename: str, patterns: list[str]) -> bool:
    if _matches_any_glob(rel_path, basename, patterns):
        return True
    for pattern in patterns:
        if not pattern.endswith("/**"):
            continue
        prefix = pattern[:-3].rstrip("/")
        if rel_path == prefix or rel_path.startswith(f"{prefix}/"):
            return True
    return False


def _should_skip_dir(dirname: str, rel_path: str, exclude_patterns: list[str]) -> bool:
    return _matches_exclude_glob(rel_path, dirname, exclude_patterns)


def find_files(
    path: str = ".",
    include: str = "*",
    exclude: str = "",
    max_results: int = 100,
    max_depth: int = 5,
    include_dirs: bool = False,
) -> str:
    """Find files under a path using bounded glob matching.

    Args:
        path: File or directory path to search. Sandbox mode accepts relative paths only.
        include: Comma-separated glob patterns for returned entries. Matches basename or relative path.
        exclude: Comma-separated glob patterns to skip. Nothing is excluded by default; pass patterns like
            ".git/**,node_modules/**,.venv/**" to skip noisy paths.
        max_results: Maximum results to return, capped at 500.
        max_depth: Directory traversal depth from the root, clamped to 1..10. 1 searches only the root directory.
        include_dirs: Whether matching directories should be returned in addition to files.
    """
    if max_depth < 1:
        return "Error: max_depth must be >= 1"

    try:
        safe_path = _resolve(path, allow_readonly=True, resource_capability=ResourceCapability.LIST)
    except PermissionError as e:
        return f"Error: {e}"
    display_resource_paths = _is_memory_resource_uri(path)

    max_results = max(1, min(max_results, _FIND_FILES_MAX_RESULTS))
    max_depth = min(max_depth, _FIND_FILES_MAX_DEPTH)
    include_patterns = _split_globs(include) or ["*"]
    exclude_patterns = _split_globs(exclude)

    root = safe_path if os.path.isdir(safe_path) else os.path.dirname(safe_path) or safe_path
    display_root = _display_path_for_resource(root, path) if display_resource_paths else root
    results: list[dict] = []
    truncated = False

    def add_match(full_path: str, *, entry_type: str) -> None:
        nonlocal truncated
        if len(results) >= max_results:
            truncated = True
            return
        rel_path = _relative_posix(full_path, root)
        basename = os.path.basename(full_path)
        if _matches_exclude_glob(rel_path, basename, exclude_patterns):
            return
        if not _matches_any_glob(rel_path, basename, include_patterns):
            return
        display_path = _display_path_for_resource(full_path, path) if display_resource_paths else full_path
        results.append({"path": display_path, "relative_path": rel_path, "type": entry_type})

    if os.path.isfile(safe_path):
        add_match(safe_path, entry_type="file")
    elif os.path.isdir(safe_path):
        for dirpath, dirnames, filenames in os.walk(safe_path):
            rel_dir = _relative_posix(dirpath, safe_path)
            depth = 0 if rel_dir == "." else rel_dir.count("/") + 1
            if depth >= max_depth - 1:
                dirnames.clear()
            original_dirnames = sorted(dirnames)
            dirnames[:] = []
            for dirname in original_dirnames:
                rel_child = _relative_posix(os.path.join(dirpath, dirname), safe_path)
                if not _should_skip_dir(dirname, rel_child, exclude_patterns):
                    dirnames.append(dirname)
            if include_dirs and rel_dir != ".":
                add_match(dirpath, entry_type="dir")
                if truncated:
                    break
            for filename in sorted(filenames):
                add_match(os.path.join(dirpath, filename), entry_type="file")
                if truncated:
                    break
            if truncated:
                break
    else:
        display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
        return f"Error: path not found: {display_path}"

    return _json_result(
        {
            "root": display_root,
            "include": include_patterns,
            "exclude": exclude_patterns,
            "max_depth": max_depth,
            "count_returned": len(results),
            "truncated": truncated,
            "results": results,
        }
    )


def read_file(file_path: str, offset: int = 0, limit: int = -1) -> str:
    """Read a text file with optional line-range pagination, returning cat -n style output.

    Args:
        file_path: Absolute path to the file.
        offset: 1-based line number to start from. 0 means from the beginning.
        limit: Max lines to return. -1 means all lines.
    """
    if offset < 0:
        return "Error: offset must be >= 0"
    if offset == 0:
        offset = 1

    expanded = os.path.expanduser(file_path)
    if not _is_resource_uri(file_path) and not os.path.isabs(expanded):
        return f"Error: absolute path required. Received: {file_path!r}"

    try:
        safe_path = _resolve(file_path, allow_readonly=True, resource_capability=ResourceCapability.READ_TEXT)
    except PermissionError as e:
        return f"Error: {e}"
    display_path = _display_path_for_resource(safe_path, file_path)

    try:
        with open(safe_path, encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        return f"Error: file not found: {display_path}"
    except UnicodeDecodeError:
        return f"Error: cannot decode {display_path} as UTF-8; it may be a binary file"
    except Exception as e:
        return f"Error reading file: {e}"

    lines = content.splitlines()
    total_lines = len(lines)

    start = offset - 1
    if start >= total_lines:
        return f"Error: offset {offset} exceeds file length ({total_lines} lines)"

    end = total_lines if limit < 0 else min(start + limit, total_lines)
    selected = lines[start:end]
    width = len(str(end))

    formatted = []
    for i, line in enumerate(selected, start=start + 1):
        formatted.append(f"{i:>{width}}\t{line}")
    return "\n".join(formatted)


@dataclass(frozen=True)
class _FileSnapshot:
    exists: bool
    content: bytes | None = None
    digest: str = ""
    mode: int | None = None


def _file_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot_file(path: str) -> _FileSnapshot:
    try:
        with open(path, "rb") as handle:
            content = handle.read()
        return _FileSnapshot(
            exists=True,
            content=content,
            digest=_file_digest(content),
            mode=stat_module.S_IMODE(os.stat(path).st_mode),
        )
    except FileNotFoundError:
        return _FileSnapshot(exists=False)


def _record_file_mutation(
    *,
    tool_name: str,
    safe_path: str,
    before: _FileSnapshot,
    after: _FileSnapshot,
    operation_type: str,
    encoding: str,
    created_dirs: tuple[str, ...] = (),
) -> bool:
    context = get_tool_execution_context()
    if context is None or context.mutation_recorder is None or not context.checkpoint_id:
        return False
    operation = FileMutationOperation(
        path=safe_path,
        operation_type=operation_type,
        existed_before=before.exists,
        before_hash=before.digest,
        after_hash=after.digest,
        before_content=before.content,
        before_mode=before.mode,
        after_mode=after.mode,
        encoding=encoding,
        created_dirs=created_dirs,
    )
    mutation = WorkspaceMutation(
        mutation_id=str(uuid.uuid4()),
        run_id=context.run_id,
        checkpoint_id=context.checkpoint_id,
        step_id=context.step_id,
        invocation_id=context.invocation_id,
        tool_name=tool_name,
        operations=(operation,),
    )
    context.mutation_recorder.record_workspace_mutation(mutation)
    return True


def _created_parent_dirs(safe_path: str) -> tuple[str, ...]:
    created: list[str] = []
    current = Path(safe_path).parent
    while current != current.parent and not current.exists():
        created.append(str(current))
        current = current.parent
    return tuple(created)


def _tracked_tool_result(text: str) -> ToolResult:
    return ToolResult(
        status="ok",
        text=text,
        data=text,
        filesystem_effect=FilesystemEffect(FilesystemEffectKind.TRACKED),
    )


def _rollback_tracking_failed_result(tool_name: str, safe_path: str, exc: Exception) -> ToolResult:
    text = (
        f"Error: {tool_name} changed {safe_path}, but rollback tracking failed. "
        f"The file change may need manual rollback. Cause: {exc}"
    )
    return ToolResult(
        status="error",
        text=text,
        error=text,
        filesystem_effect=FilesystemEffect(
            FilesystemEffectKind.TRACKING_FAILED,
            path=safe_path,
            reason=str(exc),
        ),
    )


def _rollback_no_change_result(text: str) -> str | ToolResult:
    if get_tool_execution_context() is None:
        return text
    return ToolResult(
        status="error",
        text=text,
        error=text,
        filesystem_effect=FilesystemEffect(FilesystemEffectKind.NO_CHANGE),
    )


def write_file(file_path: str, content: str, encoding: str = "utf-8") -> str | ToolResult:
    """Write content to a file on the filesystem. Creates parent directories if needed.

    Args:
        file_path: Absolute path to the file.
        content: Content to write.
        encoding: File encoding, defaults to 'utf-8'.
    """
    expanded = os.path.expanduser(file_path)
    if not _is_resource_uri(file_path) and not os.path.isabs(expanded):
        error = f"Error: absolute path required. Received: {file_path!r}"
        return _rollback_no_change_result(error)

    try:
        safe_path = _resolve(file_path)
    except PermissionError as e:
        return _rollback_no_change_result(f"Error: {e}")
    display_path = _display_path_for_resource(safe_path, file_path)

    try:
        before = _snapshot_file(safe_path)
        is_memory_resource = _is_memory_resource_uri(file_path)
        created_dirs = () if is_memory_resource or before.exists else _created_parent_dirs(safe_path)
        os.makedirs(os.path.dirname(safe_path) or ".", exist_ok=True)
        with open(safe_path, "w", encoding=encoding) as f:
            f.write(content)
        after = _snapshot_file(safe_path)
        operation_type = "overwrite" if before.exists else "create"
    except Exception as e:
        return f"Error writing file: {e}"

    if is_memory_resource:
        _ensure_project_memory_index(safe_path, file_path)
        text = f"Successfully wrote {len(content)} bytes to {display_path}"
        return ToolResult(
            status="ok",
            text=text,
            data=text,
            filesystem_effect=FilesystemEffect(FilesystemEffectKind.MEMORY_MUTATION, path=display_path),
        )

    try:
        tracked = _record_file_mutation(
            tool_name="write_file",
            safe_path=safe_path,
            before=before,
            after=after,
            operation_type=operation_type,
            encoding=encoding,
            created_dirs=created_dirs,
        )
    except Exception as e:
        return _rollback_tracking_failed_result("write_file", safe_path, e)

    text = f"Successfully wrote {len(content)} bytes to {display_path}"
    return _tracked_tool_result(text) if tracked else text


_DIFF_CONTEXT_LINES = 3


def _match_start_lines(content: str, needle: str) -> list[int]:
    """1-based start line numbers of each non-overlapping occurrence of needle."""
    starts: list[int] = []
    idx = content.find(needle)
    while idx != -1:
        starts.append(content.count("\n", 0, idx) + 1)
        idx = content.find(needle, idx + len(needle))
    return starts


def _unified_file_diff(before: str, after: str, path: str, max_diff_chars: int) -> tuple[str, bool]:
    """Whole-file unified diff so hunk headers carry real (1-based) line numbers."""
    diff = "\n".join(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=f"{path} (before)",
            tofile=f"{path} (after)",
            lineterm="",
            n=_DIFF_CONTEXT_LINES,
        )
    )
    truncated = max_diff_chars >= 0 and len(diff) > max_diff_chars
    if truncated:
        diff = diff[:max_diff_chars] + f"\n... [diff truncated to {max_diff_chars} chars]"
    return diff, truncated


def _describe_mismatch(content: str, old_string: str) -> str:
    """Best-effort hint to help recover from a 0-match update_file call."""
    hints: list[str] = []
    if "\r\n" in content and "\r\n" not in old_string and "\n" in old_string:
        hints.append("file uses CRLF (\\r\\n) line endings but old_string uses LF (\\n)")
    first = next((line for line in old_string.splitlines() if line.strip()), "")
    if first:
        file_lines = content.splitlines()
        close = difflib.get_close_matches(first, file_lines, n=1, cutoff=0.6)
        if close:
            lineno = file_lines.index(close[0]) + 1
            snippet = close[0].strip()[:80]
            hints.append(f"closest existing text is line {lineno}: {snippet!r} (check whitespace/indentation)")
    return "; ".join(hints)


def _prepare_replace(
    file_path: str,
    old_string: str,
    new_string: str,
    replace_all: bool,
) -> _PreparedReplace:
    if not old_string:
        preview = ToolPreview(tool="update_file", path=file_path, kind="error", error="old_string must be non-empty")
        return _PreparedReplace(preview=preview, message="Error: old_string must be non-empty")
    if old_string == new_string:
        preview = ToolPreview(
            tool="update_file",
            path=file_path,
            kind="error",
            error="old_string and new_string are identical",
        )
        return _PreparedReplace(
            preview=preview,
            message="Error: old_string and new_string are identical",
        )

    expanded = os.path.expanduser(file_path)
    if not _is_resource_uri(file_path) and not os.path.isabs(expanded):
        preview = ToolPreview(
            tool="update_file",
            path=file_path,
            kind="error",
            error=f"absolute path required. Received: {file_path!r}",
        )
        return _PreparedReplace(
            preview=preview,
            message=f"Error: absolute path required. Received: {file_path!r}",
        )

    try:
        safe_path = _resolve(file_path)
    except PermissionError as e:
        preview = ToolPreview(tool="update_file", path=file_path, kind="error", error=str(e))
        return _PreparedReplace(preview=preview, message=f"Error: {e}")
    display_path = _display_path_for_resource(safe_path, file_path)

    try:
        with open(safe_path, encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        preview = ToolPreview(tool="update_file", path=display_path, kind="error", error="file not found")
        return _PreparedReplace(preview=preview, message=f"Error: file not found: {display_path}")
    except UnicodeDecodeError:
        preview = ToolPreview(
            tool="update_file",
            path=display_path,
            kind="error",
            error="cannot decode as UTF-8",
        )
        return _PreparedReplace(
            preview=preview,
            message=f"Error: cannot decode {display_path} as UTF-8; it may be a binary file",
        )
    except Exception as e:
        preview = ToolPreview(tool="update_file", path=display_path, kind="error", error=str(e))
        return _PreparedReplace(preview=preview, message=f"Error reading file: {e}")

    count = content.count(old_string)
    if count == 0:
        hint = _describe_mismatch(content, old_string)
        error = "old_string not found in file (0 matches)"
        if hint:
            error += f". Hint: {hint}"
        else:
            error += ". Use read_file on the file to inspect current content, then retry with exact old_string."
        preview = ToolPreview(
            tool="update_file",
            path=display_path,
            kind="error",
            match_count=0,
            expected=1,
            error=error,
        )
        return _PreparedReplace(
            preview=preview,
            message=f"Error: update_file could not apply because {error} File was not changed.",
        )

    if count > 1 and not replace_all:
        error = (
            f"old_string matches {count} occurrences. "
            f"Set replace_all=true to replace all, or use a more specific old_string that matches exactly once."
        )
        preview = ToolPreview(
            tool="update_file",
            path=display_path,
            kind="error",
            match_count=count,
            expected=1,
            error=error,
        )
        return _PreparedReplace(
            preview=preview,
            message=f"Error: update_file could not apply because {error} File was not changed.",
        )

    updated = content.replace(old_string, new_string)
    diff, _ = _unified_file_diff(content, updated, display_path, -1)
    preview = ToolPreview(
        tool="update_file",
        path=display_path,
        kind="diff",
        diff=diff,
        match_count=count,
        expected=count,
    )
    return _PreparedReplace(
        preview=preview,
        safe_path=safe_path,
        display_path=display_path,
        content=content,
        updated=updated,
        replaced_count=count,
    )


def _atomic_write(safe_path: str, data: str, encoding: str = "utf-8") -> None:
    """Write via a same-directory temp file + atomic rename, preserving mode."""
    directory = _PATH.dirname(safe_path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".austere_tmp_")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(data)
        with suppress(OSError):
            os.chmod(tmp, stat_module.S_IMODE(os.stat(safe_path).st_mode))
        os.replace(tmp, safe_path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise


def _format_replace_result(prefix: str, prepared: _PreparedReplace) -> str:
    count_note = f" (replaced {prepared.replaced_count} occurrence(s))" if prepared.replaced_count > 1 else ""
    path = prepared.display_path or prepared.safe_path
    summary = f"{prefix} {path}: {len(prepared.content)} -> {len(prepared.updated)} chars{count_note}"
    return summary + (f"\n{prepared.preview.diff}" if prepared.preview.diff else "\n(no textual diff)")


def preview_update_file(
    file_path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> str:
    """Preview an exact string replacement in an existing file without writing."""
    prepared = _prepare_replace(file_path, old_string, new_string, replace_all)
    if prepared.message:
        return prepared.message
    return _format_replace_result("Preview update", prepared)


def update_file(
    file_path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> str | ToolResult:
    """Replace an exact string in an existing file and return a unified diff.

    Args:
        file_path: Absolute path to the file.
        old_string: Exact substring to replace. Must match at least once.
        new_string: Replacement text.
        replace_all: If true, replace all occurrences; if false (default), multiple matches are an error.
    """
    prepared = _prepare_replace(file_path, old_string, new_string, replace_all)
    if prepared.message:
        return _rollback_no_change_result(prepared.message)

    try:
        before = _snapshot_file(prepared.safe_path)
        _atomic_write(prepared.safe_path, prepared.updated)
        after = _snapshot_file(prepared.safe_path)
    except Exception as e:
        return f"Error writing file: {e}"

    if _is_memory_resource_uri(file_path):
        _ensure_project_memory_index(prepared.safe_path, file_path)
        text = _format_replace_result("Successfully updated", prepared)
        return ToolResult(
            status="ok",
            text=text,
            data=text,
            filesystem_effect=FilesystemEffect(
                FilesystemEffectKind.MEMORY_MUTATION,
                path=prepared.display_path or file_path,
            ),
        )

    try:
        tracked = _record_file_mutation(
            tool_name="update_file",
            safe_path=prepared.safe_path,
            before=before,
            after=after,
            operation_type="update",
            encoding="utf-8",
        )
    except Exception as e:
        return _rollback_tracking_failed_result("update_file", prepared.safe_path, e)

    text = _format_replace_result("Successfully updated", prepared)
    return _tracked_tool_result(text) if tracked else text


def preview_update(
    file_path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> ToolPreview:
    """Read-only preview of update_file: match count and unified diff."""
    return _prepare_replace(file_path, old_string, new_string, replace_all).preview


def preflight_update(
    file_path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> ToolPreflight:
    """Read-only gate for update_file before approval or execution."""
    prepared = _prepare_replace(file_path, old_string, new_string, replace_all)
    if prepared.message:
        return ToolPreflight(tool="update_file", status="invalid", preview=prepared.preview, message=prepared.message)
    return ToolPreflight(tool="update_file", status="ok", preview=prepared.preview)


def preview_write(file_path: str, content: str, max_diff_chars: int = 20_000, encoding: str = "utf-8") -> ToolPreview:
    """Read-only preview of write_file: new file body, or diff against existing."""
    try:
        safe_path = _resolve(file_path)
    except PermissionError as e:
        return ToolPreview(tool="write_file", path=file_path, kind="error", error=str(e))
    display_path = _display_path_for_resource(safe_path, file_path)

    try:
        with open(safe_path, encoding=encoding) as f:
            existing = f.read()
    except FileNotFoundError:
        return ToolPreview(tool="write_file", path=display_path, kind="create", content=content)
    except Exception:
        # Unreadable existing file (binary / wrong encoding): treat as overwrite, no diff.
        return ToolPreview(tool="write_file", path=display_path, kind="overwrite")

    if existing == content:
        return ToolPreview(
            tool="write_file",
            path=display_path,
            kind="overwrite",
            error="new content is identical to the existing file",
        )
    diff, truncated = _unified_file_diff(existing, content, display_path, max_diff_chars)
    return ToolPreview(tool="write_file", path=display_path, kind="overwrite", diff=diff, truncated=truncated)


def preflight_write(file_path: str, content: str, encoding: str = "utf-8") -> ToolPreflight:
    """Read-only gate for write_file before approval or execution."""
    preview = preview_write(file_path, content, encoding=encoding)
    if preview.kind == "error":
        message = preview.error or f"Error: write_file could not write {preview.path}"
        return ToolPreflight(tool="write_file", status="invalid", preview=preview, message=message)
    return ToolPreflight(tool="write_file", status="ok", preview=preview)


def list_directory(path: str = ".", depth: int = 1) -> str:
    """List directory contents in a compact tree format.

    Args:
        path: Directory path. Defaults to current directory.
        depth: Directory tree depth to include. Defaults to 1, max 3.
    """
    if depth < 1 or depth > 3:
        return "Error: depth must be between 1 and 3"

    try:
        safe_path = _resolve(path, allow_readonly=True, resource_capability=ResourceCapability.LIST)
    except PermissionError as e:
        return f"Error: {e}"
    display_path = _display_path_for_resource(safe_path, path)

    if not os.path.isdir(safe_path):
        return f"Error: not a directory: {display_path}"

    return _format_directory_tree(safe_path, max_depth=depth, display_root=display_path)


def _format_directory_tree(path: str, max_depth: int, *, display_root: str | None = None) -> str:
    lines = [display_root or path]
    _append_tree_entries(path, lines, prefix="", max_depth=max_depth, current_depth=1)
    return "\n".join(lines)


def _append_tree_entries(root: str, lines: list[str], prefix: str, max_depth: int, current_depth: int) -> None:
    if current_depth > max_depth:
        return
    try:
        with os.scandir(root) as it:
            entries = sorted(
                it,
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
    except PermissionError:
        return

    for index, item in enumerate(entries):
        is_last = index == len(entries) - 1
        connector = "`-- " if is_last else "|-- "
        lines.append(f"{prefix}{connector}{_tree_name(item)}")
        if item.is_dir(follow_symlinks=False) and current_depth < max_depth:
            child_prefix = f"{prefix}{'    ' if is_last else '|   '}"
            _append_tree_entries(item.path, lines, child_prefix, max_depth, current_depth + 1)


def _tree_name(item) -> str:
    name = item.name
    if item.is_dir(follow_symlinks=False):
        return f"{name}/"
    if item.is_symlink():
        return f"{name}@"
    return name


def grep(
    pattern: str,
    path: str = ".",
    include: str = "*",
    exclude: str = "",
    max_matches: int = 50,
    max_depth: int = 5,
    ignore_case: bool = False,
    literal: bool = False,
    context_lines: int = 0,
) -> str:
    """Search workspace files with bounded, structured results.

    Args:
        pattern: Python regular expression to search for, or literal text when literal=true.
        path: File or directory to search in. Directories are recursed. Sandbox mode accepts relative paths only.
        include: Comma-separated glob patterns for filenames or relative paths. Default "*".
        exclude: Comma-separated glob patterns to skip.
        max_matches: Maximum matches to return, capped at 100.
        max_depth: Directory traversal depth from the root, capped at 10. 1 searches only the root directory.
        ignore_case: Case-insensitive matching.
        literal: Escape pattern and search as literal text instead of regex.
        context_lines: Number of surrounding lines to return before and after each match, capped at 3.
    """
    if max_depth < 1:
        return "Error: max_depth must be >= 1"
    if context_lines < 0:
        return "Error: context_lines must be >= 0"

    try:
        safe_path = _resolve(path, allow_readonly=True, resource_capability=ResourceCapability.SEARCH_TEXT)
    except PermissionError as e:
        return f"Error: {e}"
    display_resource_paths = _is_memory_resource_uri(path)

    max_matches = max(1, min(max_matches, 100))
    max_depth = min(max_depth, _FIND_FILES_MAX_DEPTH)
    context_lines = min(context_lines, 3)
    flags = re.IGNORECASE if ignore_case else 0
    compiled_pattern = re.escape(pattern) if literal else pattern
    include_patterns = _split_globs(include) or ["*"]
    exclude_patterns = _split_globs(exclude)

    try:
        compiled = re.compile(compiled_pattern, flags)
    except re.error as e:
        return f"Error: invalid regex: {e}"

    matches: list[dict] = []
    if os.path.isfile(safe_path):
        root = os.path.dirname(safe_path) or safe_path
        rel_path = _relative_posix(safe_path, root)
        basename = os.path.basename(safe_path)
        if not _matches_exclude_glob(rel_path, basename, exclude_patterns) and _matches_any_glob(
            rel_path,
            basename,
            include_patterns,
        ):
            _grep_file(safe_path, compiled, matches, max_matches, root=root, context_lines=context_lines)
    elif os.path.isdir(safe_path):
        root = safe_path
        _grep_dir(
            safe_path,
            compiled,
            include_patterns,
            exclude_patterns,
            matches,
            max_matches,
            max_depth=max_depth,
            context_lines=context_lines,
        )
    else:
        display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
        return f"Error: path not found: {display_path}"

    truncated = len(matches) >= max_matches
    display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
    if display_resource_paths:
        for match in matches:
            if isinstance(match.get("file"), str):
                match["file"] = _display_path_for_resource(match["file"], path)
    return _json_result(
        {
            "pattern": pattern,
            "literal": literal,
            "path": display_path,
            "include": include_patterns,
            "exclude": exclude_patterns,
            "max_depth": max_depth,
            "context_lines": context_lines,
            "matched": bool(matches),
            "match_count_returned": len(matches),
            "truncated": truncated,
            "matches": matches,
        }
    )


def _grep_file(
    filepath: str,
    compiled: re.Pattern,
    matches: list[dict],
    max_matches: int,
    *,
    root: str,
    context_lines: int = 0,
) -> None:
    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            if context_lines == 0:
                _grep_file_streaming(filepath, root, f, compiled, matches, max_matches)
            else:
                _grep_file_streaming_with_context(filepath, root, f, compiled, matches, max_matches, context_lines)
    except (PermissionError, OSError):
        pass


def _line_item(lineno: int, line: str) -> dict:
    return {"line": lineno, "text": line.rstrip("\n")[:500]}


def _match_item(filepath: str, root: str, lineno: int, line: str) -> dict:
    return {
        "file": filepath,
        "relative_path": _relative_posix(filepath, root),
        "line": lineno,
        "text": line.rstrip("\n")[:500],
    }


def _grep_file_streaming(
    filepath: str,
    root: str,
    file_obj,
    compiled: re.Pattern,
    matches: list[dict],
    max_matches: int,
) -> None:
    for lineno, line in enumerate(file_obj, 1):
        if compiled.search(line):
            matches.append(_match_item(filepath, root, lineno, line))
            if len(matches) >= max_matches:
                return


def _grep_file_streaming_with_context(
    filepath: str,
    root: str,
    file_obj,
    compiled: re.Pattern,
    matches: list[dict],
    max_matches: int,
    context_lines: int,
) -> None:
    before = deque(maxlen=context_lines)
    pending: list[dict] = []
    accepting_matches = True
    for lineno, line in enumerate(file_obj, 1):
        current = _line_item(lineno, line)
        for item in list(pending):
            if lineno - item["line"] <= context_lines:
                item["context"].append(current)
            else:
                pending.remove(item)

        if not accepting_matches and not pending:
            return

        if accepting_matches and compiled.search(line):
            item = _match_item(filepath, root, lineno, line)
            item["context"] = [*before, current]
            matches.append(item)
            pending.append(item)
            if len(matches) >= max_matches:
                accepting_matches = False
        before.append(current)


def _grep_dir(
    root: str,
    compiled: re.Pattern,
    include_patterns: list[str],
    exclude_patterns: list[str],
    matches: list[dict],
    max_matches: int,
    max_depth: int = 5,
    context_lines: int = 0,
) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = _relative_posix(dirpath, root)
        depth = 0 if rel_dir == "." else rel_dir.count("/") + 1
        if depth >= max_depth - 1:
            dirnames.clear()
        original_dirnames = sorted(dirnames)
        dirnames[:] = []
        for dirname in original_dirnames:
            rel_child = _relative_posix(os.path.join(dirpath, dirname), root)
            if not _should_skip_dir(dirname, rel_child, exclude_patterns):
                dirnames.append(dirname)
        for fname in sorted(filenames):
            filepath = os.path.join(dirpath, fname)
            rel_path = _relative_posix(filepath, root)
            if _matches_exclude_glob(rel_path, fname, exclude_patterns):
                continue
            if not _matches_any_glob(rel_path, fname, include_patterns):
                continue
            _grep_file(filepath, compiled, matches, max_matches, root=root, context_lines=context_lines)
            if len(matches) >= max_matches:
                return


def file_info(file_path: str) -> str:
    """Get detailed metadata about a file or directory.

    Args:
        file_path: Absolute path to the file or directory.
    """
    try:
        safe_path = _resolve(file_path, allow_readonly=True, resource_capability=ResourceCapability.METADATA)
    except PermissionError as e:
        return f"Error: {e}"
    display_path = _display_path_for_resource(safe_path, file_path)

    try:
        st = os.stat(safe_path)
    except FileNotFoundError:
        return f"Error: not found: {display_path}"
    except Exception as e:
        return f"Error: {e}"

    mode = st.st_mode
    perms = stat_module.filemode(mode)[1:] if hasattr(stat_module, "filemode") else oct(mode)[-3:]
    return _json_result(
        {
            "path": display_path,
            "exists": True,
            "type": "dir" if stat_module.S_ISDIR(mode) else "file",
            "size": st.st_size,
            "permissions": perms,
            "modified": datetime.datetime.fromtimestamp(st.st_mtime, tz=datetime.UTC).isoformat(),
            "accessed": datetime.datetime.fromtimestamp(st.st_atime, tz=datetime.UTC).isoformat(),
            "inode": st.st_ino,
            "nlink": st.st_nlink,
        }
    )
