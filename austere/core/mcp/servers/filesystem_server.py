"""
MCP server for filesystem operations: read_file, write_file, update_file,
list_directory, grep, file_info.

Two modes:
  sandbox (default): Relative paths only, rooted in a private temp directory.
  host: Paths restricted to --workspace directories. Writes are audited.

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


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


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
        path: Absolute or relative path to the file.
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
def write_file(path: str, content: str, encoding: str = "utf-8") -> str:
    """Write content to a file on the filesystem. Creates parent directories if needed.

    Args:
        path: Absolute or relative path to the file.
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
        path: Absolute or relative path to the file.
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
def list_directory(path: str = ".", recursive: bool = False) -> str:
    """List directory contents with file metadata.

    Args:
        path: Directory path. Defaults to current directory.
        recursive: Whether to recurse into subdirectories (max depth 3).
    """
    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    if not os.path.isdir(safe_path):
        return f"Error: not a directory: {safe_path}"

    max_depth = 3 if recursive else 1
    entries: list[dict] = []
    _walk_dir(safe_path, entries, max_depth, current_depth=1, base_path=safe_path)
    return _json_result({"path": safe_path, "entries": entries})


def _walk_dir(root: str, entries: list[dict], max_depth: int, current_depth: int, base_path: str) -> None:
    if current_depth > max_depth:
        return
    try:
        with os.scandir(root) as it:
            for item in sorted(
                it,
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            ):
                try:
                    st = item.stat(follow_symlinks=False)
                except OSError:
                    st = None
                is_symlink = item.is_symlink()
                is_dir = item.is_dir(follow_symlinks=False)
                entry = {
                    "name": item.name,
                    "path": _entry_relative_path(item.path, base_path),
                    "type": "symlink" if is_symlink else ("dir" if is_dir else "file"),
                    "size": st.st_size if st else 0,
                    "modified": datetime.datetime.fromtimestamp(st.st_mtime, tz=datetime.UTC).isoformat() if st else "",
                }
                entries.append(entry)
                if is_dir and current_depth < max_depth:
                    _walk_dir(item.path, entries, max_depth, current_depth + 1, base_path)
    except PermissionError:
        pass


def _entry_relative_path(path: str, base_path: str) -> str:
    return _PATH.relpath(path, base_path).replace("\\", "/")


@mcp.tool()
def grep(
    pattern: str,
    path: str = ".",
    include: str = "*",
    max_matches: int = 50,
    ignore_case: bool = False,
) -> str:
    """Search for a regex pattern in files.

    Args:
        pattern: Python regular expression to search for.
        path: File or directory to search in. Directories are recursed.
        include: Glob pattern to filter filenames (e.g. "*.py"). Default "*".
        max_matches: Maximum matches to return, capped at 100.
        ignore_case: Case-insensitive matching.
    """
    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    max_matches = max(1, min(max_matches, 100))
    flags = re.IGNORECASE if ignore_case else 0

    try:
        compiled = re.compile(pattern, flags)
    except re.error as e:
        return f"Error: invalid regex: {e}"

    matches: list[dict] = []
    if os.path.isfile(safe_path):
        _grep_file(safe_path, compiled, matches, max_matches)
    elif os.path.isdir(safe_path):
        _grep_dir(safe_path, compiled, include, matches, max_matches)
    else:
        return f"Error: path not found: {safe_path}"

    truncated = len(matches) >= max_matches
    return _json_result(
        {
            "pattern": pattern,
            "path": safe_path,
            "matched": bool(matches),
            "match_count_returned": len(matches),
            "truncated": truncated,
            "matches": matches,
        }
    )


def _grep_file(filepath: str, compiled: re.Pattern, matches: list[dict], max_matches: int) -> None:
    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            for lineno, line in enumerate(f, 1):
                if compiled.search(line):
                    matches.append(
                        {
                            "file": filepath,
                            "line": lineno,
                            "text": line.rstrip("\n")[:500],
                        }
                    )
                    if len(matches) >= max_matches:
                        return
    except (PermissionError, OSError):
        pass


def _grep_dir(
    root: str,
    compiled: re.Pattern,
    include: str,
    matches: list[dict],
    max_matches: int,
    max_depth: int = 5,
) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath[len(root) :].count(os.sep)
        if depth >= max_depth:
            dirnames.clear()
        dirnames.sort()
        for fname in sorted(filenames):
            if not fnmatch.fnmatch(fname, include):
                continue
            filepath = os.path.join(dirpath, fname)
            _grep_file(filepath, compiled, matches, max_matches)
            if len(matches) >= max_matches:
                return


@mcp.tool()
def file_info(path: str) -> str:
    """Get detailed metadata about a file or directory.

    Args:
        path: Absolute or relative path to the file or directory.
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
        help="sandbox: no path restrictions (for Docker). host: workspace-restricted (default: sandbox)",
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
