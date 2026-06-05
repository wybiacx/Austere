"""
MCP server for filesystem operations: read_file, write_file, update_file,
find_files, read_many_files, list_directory, grep, file_info.

Two modes:
  sandbox (default): Relative paths only, rooted in a private temp directory.
  host: Paths restricted to --workspace directories.

Usage:
  python -m austere.core.mcp.servers.filesystem_server --mode sandbox
  python -m austere.core.mcp.servers.filesystem_server --mode host --workspace /home/user/projects,/tmp/sandbox
"""

import argparse
import atexit
import datetime
import difflib
import fnmatch
import json
import os
import re
import shutil
import stat as stat_module
import sys
import tempfile
from collections import deque

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("filesystem", log_level="WARNING")

# Globals set by main() before mcp.run()
_mode: str = "sandbox"
_workspace: list[str] = []
_sandbox_root: str | None = None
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


def _get_sandbox_root() -> str:
    global _sandbox_root
    if _sandbox_root is None:
        _sandbox_root = tempfile.mkdtemp(prefix="austere_fs_")
        atexit.register(lambda: shutil.rmtree(_sandbox_root or "", ignore_errors=True))
    return _sandbox_root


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

    if _mode == "sandbox":
        if _PATH.isabs(expanded):
            raise PermissionError("absolute paths are not allowed in filesystem sandbox mode")
        root = _get_sandbox_root()
        real = _PATH.realpath(_PATH.join(root, expanded))
        if _is_inside(real, root):
            return real
        raise PermissionError(f"Path '{path}' escapes filesystem sandbox")

    # host mode: resolve relative paths against workspace root
    if not _PATH.isabs(expanded):
        expanded = _PATH.join(_workspace[0], expanded)

    real = _PATH.realpath(expanded)

    for ws in _workspace:
        if _is_inside(real, ws):
            return real

    raise PermissionError(f"Path '{path}' is outside allowed workspace")


_DEFAULT_MAX_CHARS = 50_000
_FIND_FILES_MAX_RESULTS = 500
_FIND_FILES_MAX_DEPTH = 10
_READ_MANY_MAX_FILES = 50
_READ_MANY_MAX_CHARS_PER_FILE = 100_000
_READ_MANY_MAX_TOTAL_CHARS = 250_000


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


@mcp.tool()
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


@mcp.tool()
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


@mcp.tool()
def read_many_files(
    paths: list[str],
    max_files: int = 20,
    max_chars_per_file: int = 20_000,
    max_total_chars: int = 100_000,
    encoding: str = "utf-8",
) -> str:
    """Read multiple files with bounded per-file and total output limits.

    Args:
        paths: File paths to read. Directories are rejected. Sandbox mode accepts relative paths only.
        max_files: Maximum number of input paths to process, capped at 50.
        max_chars_per_file: Maximum characters per file, capped at 100000.
        max_total_chars: Maximum total returned content characters, capped at 250000.
        encoding: File encoding, defaults to 'utf-8'.
    """
    if not isinstance(paths, list) or not paths:
        return "Error: paths must be a non-empty list"
    if max_files < 1:
        return "Error: max_files must be >= 1"
    if max_chars_per_file < 0:
        return "Error: max_chars_per_file must be >= 0"
    if max_total_chars < 0:
        return "Error: max_total_chars must be >= 0"

    max_files = min(max_files, _READ_MANY_MAX_FILES)
    max_chars_per_file = min(max_chars_per_file, _READ_MANY_MAX_CHARS_PER_FILE)
    max_total_chars = min(max_total_chars, _READ_MANY_MAX_TOTAL_CHARS)
    selected_paths = paths[:max_files]
    remaining_total = max_total_chars
    results: list[dict] = []
    truncated_input = len(paths) > len(selected_paths)

    for raw_path in selected_paths:
        if not isinstance(raw_path, str) or not raw_path:
            results.append({"path": raw_path, "status": "error", "error": "path must be a non-empty string"})
            continue
        try:
            safe_path = _resolve(raw_path)
        except PermissionError as e:
            results.append({"path": raw_path, "status": "error", "error": str(e)})
            continue
        if os.path.isdir(safe_path):
            results.append({"path": safe_path, "status": "error", "error": "path is a directory"})
            continue
        limit = max(0, min(max_chars_per_file, remaining_total))
        try:
            size_bytes = os.path.getsize(safe_path)
            with open(safe_path, encoding=encoding) as f:
                content = f.read(limit + 1)
        except FileNotFoundError:
            results.append({"path": safe_path, "status": "error", "error": "file not found"})
            continue
        except Exception as e:
            results.append({"path": safe_path, "status": "error", "error": f"Error reading file: {e}"})
            continue

        returned = content[:limit]
        truncated = len(content) > len(returned)
        remaining_total -= len(returned)
        results.append(
            {
                "path": safe_path,
                "status": "ok",
                "size_bytes": size_bytes,
                "returned_line_count": returned.count("\n") + (1 if returned and not returned.endswith("\n") else 0),
                "returned_chars": len(returned),
                "truncated": truncated,
                "content": returned,
            }
        )

    return _json_result(
        {
            "count_requested": len(paths),
            "count_processed": len(selected_paths),
            "truncated_input": truncated_input,
            "max_chars_per_file": max_chars_per_file,
            "max_total_chars": max_total_chars,
            "results": results,
        }
    )


@mcp.tool()
def write_file(path: str, content: str, encoding: str = "utf-8") -> str:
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
        return f"Error: {e}"

    try:
        os.makedirs(os.path.dirname(safe_path) or ".", exist_ok=True)
        with open(safe_path, "w", encoding=encoding) as f:
            f.write(content)
        return f"Successfully wrote {len(content)} bytes to {safe_path}"
    except Exception as e:
        return f"Error writing file: {e}"


@mcp.tool()
def update_file(
    path: str,
    old_text: str,
    new_text: str,
    expected_replacements: int = 1,
    max_diff_chars: int = 20_000,
    encoding: str = "utf-8",
) -> str:
    """Update an existing file by replacing exact text and return a unified diff.

    Required arguments are path, old_text, and new_text. Use this for edits to
    existing files; use write_file for creating or replacing whole files.

    Args:
        path: File path to update. Host mode accepts absolute or relative paths; sandbox mode accepts relative paths
            only.
        old_text: Exact text to replace. Must be non-empty.
        new_text: Replacement text.
        expected_replacements: Required number of non-overlapping matches. Defaults to 1.
        max_diff_chars: Maximum diff characters to return. Defaults to 20000.
        encoding: File encoding, defaults to 'utf-8'.
    """
    if not old_text:
        return "Error: old_text must be non-empty"
    if old_text == new_text:
        return "Error: old_text and new_text are identical"
    if expected_replacements < 1:
        return "Error: expected_replacements must be >= 1"
    if max_diff_chars < 0:
        return "Error: max_diff_chars must be >= 0"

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

    match_count = content.count(old_text)
    if match_count != expected_replacements:
        return (
            "Error: expected "
            f"{expected_replacements} replacement(s) for old_text, found {match_count}. "
            "File was not changed."
        )

    updated = content.replace(old_text, new_text, expected_replacements)
    diff = "\n".join(
        difflib.unified_diff(
            content.splitlines(),
            updated.splitlines(),
            fromfile=f"{safe_path} (before)",
            tofile=f"{safe_path} (after)",
            lineterm="",
        )
    )
    truncated = len(diff) > max_diff_chars
    if truncated:
        diff = diff[:max_diff_chars] + f"\n... [diff truncated to {max_diff_chars} chars]"

    try:
        with open(safe_path, "w", encoding=encoding) as f:
            f.write(updated)
    except Exception as e:
        return f"Error writing file: {e}"

    return f"Successfully updated {safe_path}: {match_count} replacement(s), {len(content)} -> {len(updated)} chars" + (
        f"\n{diff}" if diff else "\n(no textual diff)"
    )


@mcp.tool()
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


@mcp.tool()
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


@mcp.tool()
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


def main():
    parser = argparse.ArgumentParser(description="MCP filesystem server")
    parser.add_argument(
        "--mode",
        choices=["sandbox", "host"],
        default="sandbox",
        help="sandbox: private temp root with relative paths only. host: workspace-restricted (default: sandbox)",
    )
    parser.add_argument("--workspace", default="", help="Comma-separated list of allowed paths (host mode only)")
    args, _ = parser.parse_known_args()

    global _mode, _workspace
    _mode = args.mode

    if _mode == "host":
        _workspace = [p.strip() for p in args.workspace.split(",") if p.strip()]
        if not _workspace:
            print("Error: --mode host requires --workspace (comma-separated paths)", file=sys.stderr)
            sys.exit(1)
        _workspace = _normalize_workspace_paths(_workspace)

    mcp.run()


if __name__ == "__main__":
    main()
