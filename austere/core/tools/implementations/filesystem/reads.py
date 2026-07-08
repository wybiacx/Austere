from __future__ import annotations

import datetime
import os
import stat as stat_module

from austere.core.resources import ResourceCapability
from austere.core.tools.implementations.filesystem.common import _json_result
from austere.core.tools.implementations.filesystem.paths import _display_path_for_resource, _resolve


def read_file(file_path: str, offset: int = 0, limit: int = -1) -> str:
    """Read a text file with optional line-range pagination, returning cat -n style output.

    Args:
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
        offset: 1-based line number to start from. 0 means from the beginning.
        limit: Max lines to return. -1 means all lines.
    """
    if offset < 0:
        return "Error: offset must be >= 0"
    if offset == 0:
        offset = 1

    try:
        safe_path = _resolve(
            file_path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.READ_TEXT
        )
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


def list_directory(path: str = ".", depth: int = 1) -> str:
    """List directory contents in a compact tree format.

    Args:
        path: Directory path. Defaults to current directory.
        depth: Directory tree depth to include. Defaults to 1, max 3.
    """
    if depth < 1 or depth > 3:
        return "Error: depth must be between 1 and 3"

    try:
        safe_path = _resolve(
            path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.LIST
        )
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


def file_info(file_path: str) -> str:
    """Get detailed metadata about a file or directory.

    Args:
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
    """
    try:
        safe_path = _resolve(
            file_path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.METADATA
        )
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
