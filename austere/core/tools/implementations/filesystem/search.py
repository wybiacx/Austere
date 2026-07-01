from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
from collections import deque

from austere.core.resources import ResourceCapability
from austere.core.tools.implementations.filesystem import common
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


_RIPGREP_MAX_MATCHES = 100


def ripgrep(
    pattern: str,
    path: str = ".",
    glob: str = "",
    file_type: str = "",
    max_matches: int = 50,
    max_depth: int = 5,
    ignore_case: bool = False,
    fixed_strings: bool = False,
    context_lines: int = 0,
    no_ignore: bool = False,
    hidden: bool = True,
) -> str:
    """Search workspace files with ripgrep, returning bounded, structured results.

    Args:
        pattern: Regular expression to search for (Rust regex; PCRE2 via --engine auto).
        path: File or directory to search in. Directories are recursed. Sandbox mode accepts relative paths only.
        glob: Comma-separated ripgrep globs to include; prefix a glob with "!" to exclude it. Default searches all.
        file_type: Comma-separated ripgrep type names to restrict to, e.g. "py,rust". Must be ripgrep type
            names (see `rg --type-list`), not bare extensions; an unknown type is an error. Use glob for extensions.
        max_matches: Maximum matches to return, capped at 100.
        max_depth: Directory traversal depth from the root, capped at 10. 1 searches only the root directory.
        ignore_case: Case-insensitive matching.
        fixed_strings: Treat the pattern as a literal string instead of a regex.
        context_lines: Number of surrounding lines to return before and after each match, capped at 3.
        no_ignore: Search files ignored by .gitignore and friends (respected by default).
        hidden: Search hidden files and directories such as .github or .env.example (the .git directory is always
            skipped). Enabled by default; set false to skip all dotfiles.
    """
    if max_depth < 1:
        return "Error: max_depth must be >= 1"
    if context_lines < 0:
        return "Error: context_lines must be >= 0"
    if not pattern:
        return "Error: pattern must not be empty"

    rg_path = common._RG_PATH
    if rg_path is None:
        return "Error: ripgrep (rg) is not available"

    try:
        safe_path = _resolve(path, allow_readonly=True, resource_capability=ResourceCapability.SEARCH_TEXT)
    except PermissionError as e:
        return f"Error: {e}"
    display_resource_paths = _is_memory_resource_uri(path)

    max_matches = max(1, min(max_matches, _RIPGREP_MAX_MATCHES))
    max_depth = min(max_depth, _FIND_FILES_MAX_DEPTH)
    context_lines = min(context_lines, 3)
    glob_patterns = _split_globs(glob)
    type_patterns = _split_globs(file_type)

    if not os.path.exists(safe_path):
        display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
        return f"Error: path not found: {display_path}"

    root = safe_path if os.path.isdir(safe_path) else os.path.dirname(safe_path) or safe_path

    # --no-config: ignore the user's ripgrep config (RIPGREP_CONFIG_PATH). Otherwise an ambient config
    # could inject flags like --pre, turning this READS_FS tool into arbitrary command execution.
    cmd = [rg_path, "--json", "--no-config", "-m", str(max_matches), "--max-depth", str(max_depth)]
    if not fixed_strings:
        cmd += ["--engine", "auto"]
    if ignore_case:
        cmd.append("-i")
    if fixed_strings:
        cmd.append("-F")
    if no_ignore:
        cmd.append("--no-ignore")
    if context_lines > 0:
        cmd += ["-C", str(context_lines)]
    for pat in glob_patterns:
        cmd += ["-g", pat]
    for kind in type_patterns:
        cmd += ["--type", kind]
    if hidden:
        # Restore the useful hidden-file coverage the pure-Python grep had (.github, .env.example, dotfiles)
        # while always excluding the noisy .git directory. The exclusion is last so it wins over user globs.
        cmd += ["--hidden", "-g", "!.git"]
    cmd += ["-e", pattern, "--", safe_path]

    try:
        matches, error = _run_ripgrep(cmd, root, max_matches, context_lines)
    except FileNotFoundError:
        return "Error: ripgrep (rg) is not available"
    if error is not None:
        return error

    truncated = len(matches) >= max_matches
    display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
    if display_resource_paths:
        for match in matches:
            if isinstance(match.get("file"), str):
                match["file"] = _display_path_for_resource(match["file"], path)
    return _json_result(
        {
            "pattern": pattern,
            "path": display_path,
            "glob": glob_patterns,
            "file_type": type_patterns,
            "no_ignore": no_ignore,
            "hidden": hidden,
            "max_depth": max_depth,
            "context_lines": context_lines,
            "matched": bool(matches),
            "match_count_returned": len(matches),
            "truncated": truncated,
            "matches": matches,
        }
    )


def _rg_line_text(lines: dict) -> str:
    text = lines.get("text")
    if text is None:
        encoded = lines.get("bytes")
        if not isinstance(encoded, str):
            return ""
        try:
            text = base64.b64decode(encoded).decode("utf-8", errors="replace")
        except (ValueError, TypeError):
            return ""
    return text.rstrip("\n")


def _flush_ripgrep_file(
    filepath: str,
    lines: dict[int, str],
    match_lines: list[int],
    root: str,
    matches: list[dict],
    max_matches: int,
    context_lines: int,
) -> bool:
    """Append matches for one file; return True once the global cap is reached."""
    for lineno in match_lines:
        if len(matches) >= max_matches:
            return True
        item = {
            "file": filepath,
            "relative_path": _relative_posix(filepath, root),
            "line": lineno,
            "text": lines.get(lineno, "")[:500],
        }
        if context_lines > 0:
            item["context"] = [
                {"line": n, "text": lines[n][:500]}
                for n in sorted(lines)
                if lineno - context_lines <= n <= lineno + context_lines
            ]
        matches.append(item)
    return len(matches) >= max_matches


def _run_ripgrep(
    cmd: list[str],
    root: str,
    max_matches: int,
    context_lines: int,
) -> tuple[list[dict], str | None]:
    # stderr goes to a file, not a pipe: streaming stdout while stderr fills an unread pipe deadlocks rg
    # (it blocks writing stderr, stops producing stdout, and our read loop waits forever). A file never blocks.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as stderr_file:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        matches: list[dict] = []
        cur_path: str | None = None
        cur_lines: dict[int, str] = {}
        cur_match_lines: list[int] = []
        capped = False
        saw_summary = False
        try:
            for raw in proc.stdout:  # type: ignore[union-attr]
                line = raw.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                etype = event.get("type")
                data = event.get("data", {})
                if etype == "begin":
                    cur_path = data.get("path", {}).get("text")
                    cur_lines = {}
                    cur_match_lines = []
                elif etype in ("match", "context"):
                    lineno = data.get("line_number")
                    if lineno is None:
                        continue
                    cur_lines[lineno] = _rg_line_text(data.get("lines", {}))
                    if etype == "match":
                        cur_match_lines.append(lineno)
                elif etype == "end":
                    if cur_path is not None:
                        capped = _flush_ripgrep_file(
                            cur_path, cur_lines, cur_match_lines, root, matches, max_matches, context_lines
                        )
                    if capped:
                        break
                elif etype == "summary":
                    saw_summary = True
        finally:
            returncode = _finish_ripgrep(proc)

        # exit 2 is fatal (bad regex/type/glob) only when rg never completed a search pass. A summary means the
        # pass ran, so an exit 2 alongside it is just per-file I/O warnings (e.g. permission denied) that rg
        # already skipped -- keep the matches it did find instead of discarding them.
        if not capped and returncode == 2 and not saw_summary:
            stderr = _read_ripgrep_stderr(stderr_file)
            if "regex parse error" in stderr.lower() or "error parsing" in stderr.lower():
                return matches, f"Error: invalid regex: {stderr}"
            return matches, f"Error: {stderr or 'ripgrep failed'}"
    return matches, None


def _finish_ripgrep(proc: subprocess.Popen) -> int:
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
    return proc.returncode


def _read_ripgrep_stderr(stderr_file) -> str:
    try:
        stderr_file.seek(0)
        return stderr_file.read().strip()
    except OSError:
        return ""
