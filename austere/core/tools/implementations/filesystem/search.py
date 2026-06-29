from __future__ import annotations

import os
import re
from collections import deque

from austere.core.resources import ResourceCapability
from austere.core.tools.implementations.filesystem.common import (
    _json_result,
    _matches_any_glob,
    _matches_exclude_glob,
    _relative_posix,
    _should_skip_dir,
    _split_globs,
)
from austere.core.tools.implementations.filesystem.paths import (
    _display_path_for_resource,
    _is_memory_resource_uri,
    _resolve,
)

_FIND_FILES_MAX_RESULTS = 500
_FIND_FILES_MAX_DEPTH = 10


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
