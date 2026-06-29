from __future__ import annotations

import os

from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.result import FilesystemEffect, FilesystemEffectKind, ToolResult
from austere.core.tools.implementations.filesystem.mutations import (
    _atomic_write,
    _created_parent_dirs,
    _record_file_mutation,
    _rollback_no_change_result,
    _rollback_tracking_failed_result,
    _snapshot_file,
    _tracked_tool_result,
)
from austere.core.tools.implementations.filesystem.paths import (
    _display_path_for_resource,
    _ensure_project_memory_index,
    _is_memory_resource_uri,
    _resolve,
)
from austere.core.tools.implementations.filesystem.replace import (
    _format_replace_result,
    _prepare_replace,
    _unified_file_diff,
)


def write_file(file_path: str, content: str, encoding: str = "utf-8") -> str | ToolResult:
    """Write content to a file on the filesystem. Creates parent directories if needed.

    Args:
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
        content: Content to write.
        encoding: File encoding, defaults to 'utf-8'.
    """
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
        text = f"Successfully wrote {len(content)} chars to {display_path}"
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

    text = f"Successfully wrote {len(content)} chars to {display_path}"
    return _tracked_tool_result(text) if tracked else text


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
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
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
