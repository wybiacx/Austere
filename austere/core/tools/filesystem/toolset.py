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
from typing import Any, TypeVar

from austere.core.persistence.checkpoint import FileMutationOperation, WorkspaceMutation
from austere.core.tools.execution_context import get_tool_execution_context
from austere.core.tools.preview import ToolPreflight, ToolPreview
from austere.core.tools.result import ToolResult

T = TypeVar("T")


@dataclass
class _FilesystemState:
    mode: str = "sandbox"
    workspace: list[str] = field(default_factory=list)
    sandbox_root: str | None = None


@dataclass(frozen=True)
class _UpdateEdit:
    old_text: str
    new_text: str
    expected_replacements: int


@dataclass(frozen=True)
class _UpdateMatch:
    edit_index: int
    start: int
    end: int
    new_text: str


@dataclass(frozen=True)
class _PreparedUpdate:
    preview: ToolPreview
    message: str = ""
    safe_path: str = ""
    content: str = ""
    updated: str = ""
    edit_count: int = 0
    match_count: int = 0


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

    def __init__(self, *, mode: str = "sandbox", workspace: list[str] | None = None) -> None:
        self._state = _FilesystemState()
        _apply_config(self._state, mode=mode, workspace=workspace)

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

    def read_file(
        self,
        path: str,
        offset: int = 0,
        limit: int = -1,
        max_chars: int = 50_000,
        encoding: str = "utf-8",
    ) -> str:
        return self._call(read_file, path=path, offset=offset, limit=limit, max_chars=max_chars, encoding=encoding)

    def write_file(self, path: str, content: str, encoding: str = "utf-8") -> str | ToolResult:
        return self._call(write_file, path=path, content=content, encoding=encoding)

    def update_file(
        self,
        path: str,
        edits: list[dict[str, Any]],
        max_diff_chars: int = 20_000,
        encoding: str = "utf-8",
    ) -> str | ToolResult:
        return self._call(
            update_file,
            path=path,
            edits=edits,
            max_diff_chars=max_diff_chars,
            encoding=encoding,
        )

    def preview_update_file(
        self,
        path: str,
        edits: list[dict[str, Any]],
        max_diff_chars: int = 20_000,
        encoding: str = "utf-8",
    ) -> str:
        return self._call(
            preview_update_file,
            path=path,
            edits=edits,
            max_diff_chars=max_diff_chars,
            encoding=encoding,
        )

    def preview_update(
        self,
        path: str,
        edits: list[dict[str, Any]],
        max_diff_chars: int = 20_000,
        encoding: str = "utf-8",
    ) -> ToolPreview:
        return self._call(
            preview_update,
            path=path,
            edits=edits,
            max_diff_chars=max_diff_chars,
            encoding=encoding,
        )

    def preflight_update(
        self,
        path: str,
        edits: list[dict[str, Any]],
        max_diff_chars: int = 20_000,
        encoding: str = "utf-8",
    ) -> ToolPreflight:
        return self._call(
            preflight_update,
            path=path,
            edits=edits,
            max_diff_chars=max_diff_chars,
            encoding=encoding,
        )

    def preview_write(
        self, path: str, content: str, max_diff_chars: int = 20_000, encoding: str = "utf-8"
    ) -> ToolPreview:
        return self._call(preview_write, path=path, content=content, max_diff_chars=max_diff_chars, encoding=encoding)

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

    def file_info(self, path: str) -> str:
        return self._call(file_info, path=path)


def _apply_config(state: _FilesystemState, *, mode: str = "sandbox", workspace: list[str] | None = None) -> None:
    _cleanup_state(state)
    state.mode = mode
    if mode == "host":
        if not workspace:
            raise ValueError("workspace is required for filesystem host mode")
        state.workspace = _normalize_workspace_paths(workspace)
    else:
        state.workspace = []


def configure(*, mode: str = "sandbox", workspace: list[str] | None = None) -> None:
    _apply_config(_default_state, mode=mode, workspace=workspace)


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


def _is_inside(path: str, root: str) -> bool:
    path_real = _canonical(path)
    root_real = _canonical(root)
    try:
        return _PATH.commonpath([path_real, root_real]) == root_real
    except ValueError:
        return False


def _resolve(path: str) -> str:
    """Resolve path with full symlink resolution, checking workspace bounds.

    In host mode, relative paths are resolved against the first workspace
    directory (not the process CWD), so the workspace behaves as the agent's
    effective working directory for file operations.
    """
    _validate_user_path(path)
    expanded = _PATH.expanduser(path)

    state = _state_var.get()
    if state.mode == "sandbox":
        if _PATH.isabs(expanded):
            raise PermissionError("absolute paths are not allowed in filesystem sandbox mode")
        root = _get_sandbox_root()
        real = _PATH.realpath(_PATH.join(root, expanded))
        if _is_inside(real, root):
            return real
        raise PermissionError(f"Path '{path}' escapes filesystem sandbox")

    # host mode: resolve relative paths against workspace root
    if not _PATH.isabs(expanded):
        expanded = _PATH.join(state.workspace[0], expanded)

    real = _PATH.realpath(expanded)

    for ws in state.workspace:
        if _is_inside(real, ws):
            return real

    raise PermissionError(f"Path '{path}' is outside allowed workspace")


_DEFAULT_MAX_CHARS = 50_000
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
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    max_results = max(1, min(max_results, _FIND_FILES_MAX_RESULTS))
    max_depth = min(max_depth, _FIND_FILES_MAX_DEPTH)
    include_patterns = _split_globs(include) or ["*"]
    exclude_patterns = _split_globs(exclude)

    root = safe_path if os.path.isdir(safe_path) else os.path.dirname(safe_path) or safe_path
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
        results.append({"path": full_path, "relative_path": rel_path, "type": entry_type})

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
        return f"Error: path not found: {safe_path}"

    return _json_result(
        {
            "root": root,
            "include": include_patterns,
            "exclude": exclude_patterns,
            "max_depth": max_depth,
            "count_returned": len(results),
            "truncated": truncated,
            "results": results,
        }
    )


def read_file(
    path: str,
    offset: int = 0,
    limit: int = -1,
    max_chars: int = _DEFAULT_MAX_CHARS,
    encoding: str = "utf-8",
) -> str:
    """Read the contents of a file, with optional line-range pagination.

    Args:
        path: File path to read. Host mode accepts absolute or relative paths; sandbox mode accepts relative paths only.
        offset: 1-based line number to start from. 0 means from the beginning.
        limit: Max lines to return. -1 means all lines.
        max_chars: Maximum characters to return (soft cap, truncated with notice).
        encoding: File encoding, defaults to 'utf-8'.
    """
    if offset < 0:
        return "Error: offset must be >= 0"
    if offset == 0:
        offset = 1

    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    try:
        with open(safe_path, encoding=encoding) as f:
            content = f.read()
    except FileNotFoundError:
        return f"Error: file not found: {safe_path}"
    except Exception as e:
        return f"Error reading file: {e}"

    lines = content.splitlines(keepends=True)
    total_lines = len(lines)

    start = offset - 1
    if start >= total_lines:
        return f"Error: offset {offset} exceeds file length ({total_lines} lines)"

    end = total_lines if limit < 0 else min(start + limit, total_lines)
    selected = lines[start:end]

    result = "".join(selected)
    truncated = len(result) > max_chars
    if truncated:
        result = result[:max_chars]

    header = f"[{start + 1}:{end} of {total_lines} lines]"
    if truncated:
        header += f" [truncated to {max_chars} chars]"
    return f"{header}\n{result}"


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
    return ToolResult(status="ok", text=text, data=text, metadata={"rollback_tracked": True})


def _rollback_tracking_failed_result(tool_name: str, safe_path: str, exc: Exception) -> ToolResult:
    text = (
        f"Error: {tool_name} changed {safe_path}, but rollback tracking failed. "
        f"The file change may need manual rollback. Cause: {exc}"
    )
    return ToolResult(
        status="error",
        text=text,
        error=text,
        metadata={
            "rollback_tracking_failed": True,
            "path": safe_path,
        },
    )


def _rollback_no_change_result(text: str) -> str | ToolResult:
    if get_tool_execution_context() is None:
        return text
    return ToolResult(
        status="error",
        text=text,
        error=text,
        metadata={"rollback_no_change": True},
    )


def write_file(path: str, content: str, encoding: str = "utf-8") -> str | ToolResult:
    """Write content to a file on the filesystem. Creates parent directories if needed.

    Args:
        path: File path to write. Host mode accepts absolute or relative paths; sandbox mode accepts relative paths
            only.
        content: Content to write.
        encoding: File encoding, defaults to 'utf-8'.
    """
    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return _rollback_no_change_result(f"Error: {e}")

    try:
        before = _snapshot_file(safe_path)
        created_dirs = _created_parent_dirs(safe_path) if not before.exists else ()
        os.makedirs(os.path.dirname(safe_path) or ".", exist_ok=True)
        with open(safe_path, "w", encoding=encoding) as f:
            f.write(content)
        after = _snapshot_file(safe_path)
        operation_type = "overwrite" if before.exists else "create"
    except Exception as e:
        return f"Error writing file: {e}"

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

    text = f"Successfully wrote {len(content)} bytes to {safe_path}"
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


def _describe_mismatch(content: str, old_text: str) -> str:
    """Best-effort hint to help recover from a 0-match update_file call."""
    hints: list[str] = []
    if "\r\n" in content and "\r\n" not in old_text and "\n" in old_text:
        hints.append("file uses CRLF (\\r\\n) line endings but old_text uses LF (\\n)")
    first = next((line for line in old_text.splitlines() if line.strip()), "")
    if first:
        file_lines = content.splitlines()
        close = difflib.get_close_matches(first, file_lines, n=1, cutoff=0.6)
        if close:
            lineno = file_lines.index(close[0]) + 1
            snippet = close[0].strip()[:80]
            hints.append(f"closest existing text is line {lineno}: {snippet!r} (check whitespace/indentation)")
    return "; ".join(hints)


def _validate_update_edits(edits: list[dict[str, Any]], max_diff_chars: int) -> tuple[list[_UpdateEdit], str | None]:
    """Shared argument validation so preview and execution agree exactly."""
    if not isinstance(edits, list) or not edits:
        return [], "edits must be a non-empty list"
    if max_diff_chars < 0:
        return [], "max_diff_chars must be >= 0"

    normalized: list[_UpdateEdit] = []
    for index, edit in enumerate(edits, start=1):
        if not isinstance(edit, dict):
            return [], f"edit {index}: must be an object"

        old_text = edit.get("old_text")
        new_text = edit.get("new_text")
        expected_replacements = edit.get("expected_replacements", 1)

        if not isinstance(old_text, str):
            return [], f"edit {index}: old_text must be a string"
        if not old_text:
            return [], f"edit {index}: old_text must be non-empty"
        if not isinstance(new_text, str):
            return [], f"edit {index}: new_text must be a string"
        if old_text == new_text:
            return [], f"edit {index}: old_text and new_text are identical"
        if not isinstance(expected_replacements, int) or isinstance(expected_replacements, bool):
            return [], f"edit {index}: expected_replacements must be an integer"
        if expected_replacements < 1:
            return [], f"edit {index}: expected_replacements must be >= 1"

        normalized.append(
            _UpdateEdit(
                old_text=old_text,
                new_text=new_text,
                expected_replacements=expected_replacements,
            )
        )

    return normalized, None


def _update_mismatch_message(
    expected_replacements: int,
    match_count: int,
    content: str,
    old_text: str,
    *,
    edit_index: int,
) -> str:
    msg = (
        f"Error: update_file could not apply because edit {edit_index} old_text matched {match_count} time(s); "
        f"expected {expected_replacements}. File was not changed. "
    )
    if match_count == 0:
        msg += "Use read_file on this path to inspect the current content, then retry with exact old_text."
        hint = _describe_mismatch(content, old_text)
        if hint:
            msg += f" Hint: {hint}."
    else:
        msg += (
            "Use read_file on this path to inspect the current content, then retry with a more specific old_text "
            "that uniquely identifies the intended replacement or set expected_replacements to the intended count."
        )
    return msg


def _find_update_spans(content: str, needle: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    idx = content.find(needle)
    while idx != -1:
        spans.append((idx, idx + len(needle)))
        idx = content.find(needle, idx + len(needle))
    return spans


def _apply_update_matches(content: str, matches: list[_UpdateMatch]) -> str:
    parts: list[str] = []
    cursor = 0
    for match in sorted(matches, key=lambda item: item.start):
        parts.append(content[cursor : match.start])
        parts.append(match.new_text)
        cursor = match.end
    parts.append(content[cursor:])
    return "".join(parts)


def _prepare_update(
    path: str,
    edits: list[dict[str, Any]],
    max_diff_chars: int,
    encoding: str,
) -> _PreparedUpdate:
    normalized_edits, error = _validate_update_edits(edits, max_diff_chars)
    if error:
        preview = ToolPreview(tool="update_file", path=path, kind="error", error=error)
        return _PreparedUpdate(preview=preview, message=f"Error: {error}")

    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        preview = ToolPreview(tool="update_file", path=path, kind="error", error=str(e))
        return _PreparedUpdate(preview=preview, message=f"Error: {e}")

    try:
        with open(safe_path, encoding=encoding) as f:
            content = f.read()
    except FileNotFoundError:
        preview = ToolPreview(tool="update_file", path=safe_path, kind="error", error="file not found")
        return _PreparedUpdate(preview=preview, message=f"Error: file not found: {safe_path}")
    except Exception as e:
        preview = ToolPreview(tool="update_file", path=safe_path, kind="error", error=str(e))
        return _PreparedUpdate(preview=preview, message=f"Error reading file: {e}")

    matches: list[_UpdateMatch] = []
    match_lines: list[int] = []
    for index, edit in enumerate(normalized_edits, start=1):
        spans = _find_update_spans(content, edit.old_text)
        match_count = len(spans)
        if match_count != edit.expected_replacements:
            error = f"edit {index}: expected {edit.expected_replacements} replacement(s), found {match_count}"
            if match_count == 0:
                hint = _describe_mismatch(content, edit.old_text)
                if hint:
                    error += f"; {hint}"
            preview = ToolPreview(
                tool="update_file",
                path=safe_path,
                kind="error",
                match_count=match_count,
                expected=edit.expected_replacements,
                error=error,
                edit_count=len(normalized_edits),
            )
            return _PreparedUpdate(
                preview=preview,
                message=_update_mismatch_message(
                    edit.expected_replacements,
                    match_count,
                    content,
                    edit.old_text,
                    edit_index=index,
                ),
            )

        matches.extend(
            _UpdateMatch(edit_index=index, start=start, end=end, new_text=edit.new_text) for start, end in spans
        )
        match_lines.extend(content.count("\n", 0, start) + 1 for start, _ in spans)

    sorted_matches = sorted(matches, key=lambda item: (item.start, item.end))
    for previous, current in zip(sorted_matches, sorted_matches[1:], strict=False):
        if previous.end > current.start:
            error = f"edit {previous.edit_index} overlaps edit {current.edit_index}"
            preview = ToolPreview(
                tool="update_file",
                path=safe_path,
                kind="error",
                match_count=len(matches),
                expected=sum(edit.expected_replacements for edit in normalized_edits),
                error=error,
                edit_count=len(normalized_edits),
            )
            return _PreparedUpdate(
                preview=preview,
                message=f"Error: update_file could not apply because {error}. File was not changed.",
            )

    updated = _apply_update_matches(content, sorted_matches)
    diff, truncated = _unified_file_diff(content, updated, safe_path, max_diff_chars)
    preview = ToolPreview(
        tool="update_file",
        path=safe_path,
        kind="diff",
        diff=diff,
        edit_count=len(normalized_edits),
        match_count=len(sorted_matches),
        expected=sum(edit.expected_replacements for edit in normalized_edits),
        match_lines=tuple(sorted(match_lines)),
        truncated=truncated,
    )
    return _PreparedUpdate(
        preview=preview,
        safe_path=safe_path,
        content=content,
        updated=updated,
        edit_count=len(normalized_edits),
        match_count=len(sorted_matches),
    )


def _atomic_write(safe_path: str, data: str, encoding: str) -> None:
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


def _format_update_result(prefix: str, prepared: _PreparedUpdate) -> str:
    summary = (
        f"{prefix} {prepared.safe_path}: {prepared.edit_count} edit(s), "
        f"{prepared.match_count} replacement(s), {len(prepared.content)} -> {len(prepared.updated)} chars"
    )
    return summary + (f"\n{prepared.preview.diff}" if prepared.preview.diff else "\n(no textual diff)")


def preview_update_file(
    path: str,
    edits: list[dict[str, Any]],
    max_diff_chars: int = 20_000,
    encoding: str = "utf-8",
) -> str:
    """Preview exact text replacements for an existing file without writing."""
    prepared = _prepare_update(path, edits, max_diff_chars, encoding)
    if prepared.message:
        return prepared.message
    return _format_update_result("Preview update", prepared)


def update_file(
    path: str,
    edits: list[dict[str, Any]],
    max_diff_chars: int = 20_000,
    encoding: str = "utf-8",
) -> str | ToolResult:
    """Update an existing file by applying exact text replacements and return a unified diff.

    Required arguments are path and edits. Use this for edits to
    existing files; use write_file for creating or replacing whole files.

    Args:
        path: File path to update. Host mode accepts absolute or relative paths; sandbox mode accepts relative paths
            only.
        edits: Non-empty list of replacement objects with old_text, new_text, and optional expected_replacements.
        max_diff_chars: Maximum diff characters to return. Defaults to 20000.
        encoding: File encoding, defaults to 'utf-8'.
    """
    prepared = _prepare_update(path, edits, max_diff_chars, encoding)
    if prepared.message:
        return _rollback_no_change_result(prepared.message)

    try:
        before = _snapshot_file(prepared.safe_path)
        _atomic_write(prepared.safe_path, prepared.updated, encoding)
        after = _snapshot_file(prepared.safe_path)
    except Exception as e:
        return f"Error writing file: {e}"

    try:
        tracked = _record_file_mutation(
            tool_name="update_file",
            safe_path=prepared.safe_path,
            before=before,
            after=after,
            operation_type="update",
            encoding=encoding,
        )
    except Exception as e:
        return _rollback_tracking_failed_result("update_file", prepared.safe_path, e)

    text = _format_update_result("Successfully updated", prepared)
    return _tracked_tool_result(text) if tracked else text


def preview_update(
    path: str,
    edits: list[dict[str, Any]],
    max_diff_chars: int = 20_000,
    encoding: str = "utf-8",
) -> ToolPreview:
    """Read-only preview of update_file: real match count, line numbers, diff."""
    return _prepare_update(path, edits, max_diff_chars, encoding).preview


def preflight_update(
    path: str,
    edits: list[dict[str, Any]],
    max_diff_chars: int = 20_000,
    encoding: str = "utf-8",
) -> ToolPreflight:
    """Read-only gate for update_file before approval or execution."""
    prepared = _prepare_update(path, edits, max_diff_chars, encoding)
    if prepared.message:
        return ToolPreflight(tool="update_file", status="invalid", preview=prepared.preview, message=prepared.message)
    return ToolPreflight(tool="update_file", status="ok", preview=prepared.preview)


def preview_write(path: str, content: str, max_diff_chars: int = 20_000, encoding: str = "utf-8") -> ToolPreview:
    """Read-only preview of write_file: new file body, or diff against existing."""
    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return ToolPreview(tool="write_file", path=path, kind="error", error=str(e))

    try:
        with open(safe_path, encoding=encoding) as f:
            existing = f.read()
    except FileNotFoundError:
        return ToolPreview(tool="write_file", path=safe_path, kind="create", content=content)
    except Exception:
        # Unreadable existing file (binary / wrong encoding): treat as overwrite, no diff.
        return ToolPreview(tool="write_file", path=safe_path, kind="overwrite")

    if existing == content:
        return ToolPreview(
            tool="write_file",
            path=safe_path,
            kind="overwrite",
            error="new content is identical to the existing file",
        )
    diff, truncated = _unified_file_diff(existing, content, safe_path, max_diff_chars)
    return ToolPreview(tool="write_file", path=safe_path, kind="overwrite", diff=diff, truncated=truncated)


def list_directory(path: str = ".", depth: int = 1) -> str:
    """List directory contents in a compact tree format.

    Args:
        path: Directory path. Defaults to current directory.
        depth: Directory tree depth to include. Defaults to 1, max 3.
    """
    if depth < 1 or depth > 3:
        return "Error: depth must be between 1 and 3"

    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    if not os.path.isdir(safe_path):
        return f"Error: not a directory: {safe_path}"

    return _format_directory_tree(safe_path, max_depth=depth)


def _format_directory_tree(path: str, max_depth: int) -> str:
    lines = [path]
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
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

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
        return f"Error: path not found: {safe_path}"

    truncated = len(matches) >= max_matches
    return _json_result(
        {
            "pattern": pattern,
            "literal": literal,
            "path": safe_path,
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


def file_info(path: str) -> str:
    """Get detailed metadata about a file or directory.

    Args:
        path: File or directory path. Host mode accepts absolute or relative paths; sandbox mode accepts relative paths
            only.
    """
    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    try:
        st = os.stat(safe_path)
    except FileNotFoundError:
        return f"Error: not found: {safe_path}"
    except Exception as e:
        return f"Error: {e}"

    mode = st.st_mode
    perms = stat_module.filemode(mode)[1:] if hasattr(stat_module, "filemode") else oct(mode)[-3:]
    return _json_result(
        {
            "path": safe_path,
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
