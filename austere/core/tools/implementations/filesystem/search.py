from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile

from austere.core.resources import ResourceCapability
from austere.core.tools.contracts.result import ToolResult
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
from austere.core.tools.implementations.filesystem.search_result import search_error, search_result

_FIND_FILES_MAX_RESULTS = 500
_FIND_FILES_MAX_DEPTH = 10

# Directory names pruned from traversal unless no_default_exclude is set. Name-based
# pruning applies only to child directories discovered during the walk; an explicitly
# given path (e.g. grep(path=".venv")) is still searched — explicit intent wins.
_DEFAULT_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)


def _filtered_dirnames(
    dirpath: str,
    root: str,
    dirnames: list[str],
    exclude_patterns: list[str],
    *,
    no_default_exclude: bool,
) -> list[str]:
    kept: list[str] = []
    for dirname in sorted(dirnames):
        if not no_default_exclude and dirname in _DEFAULT_EXCLUDED_DIRS:
            continue
        rel_child = _relative_posix(os.path.join(dirpath, dirname), root)
        if not _should_skip_dir(dirname, rel_child, exclude_patterns):
            kept.append(dirname)
    return kept


def find_files(
    path: str = ".",
    include: str = "*",
    exclude: str = "",
    max_results: int = 100,
    max_depth: int = 5,
    include_dirs: bool = False,
    no_default_exclude: bool = False,
) -> str:
    """Find files under a path using bounded glob matching.

    Args:
        path: File or directory path to search. Sandbox mode accepts relative paths only.
        include: Comma-separated glob patterns for returned entries. Matches basename or relative path.
        exclude: Comma-separated glob patterns to skip, in addition to the default-excluded directories.
        max_results: Maximum results to return, capped at 500.
        max_depth: Directory traversal depth from the root, clamped to 1..10. 1 searches only the root directory.
        include_dirs: Whether matching directories should be returned in addition to files.
        no_default_exclude: Also traverse noisy directories skipped by default (.git, node_modules, .venv,
            __pycache__, and similar VCS/dependency/cache directories).
    """
    if max_depth < 1:
        return "Error: max_depth must be >= 1"

    try:
        safe_path = _resolve(
            path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.LIST
        )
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
            dirnames[:] = _filtered_dirnames(
                dirpath,
                safe_path,
                dirnames,
                exclude_patterns,
                no_default_exclude=no_default_exclude,
            )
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
            "no_default_exclude": no_default_exclude,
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
    no_default_exclude: bool = False,
) -> ToolResult:
    """Search workspace files with bounded, structured results.

    Binary files (NUL byte in the first 8KB) and files over 10MB are skipped and counted in the
    skipped_binary / skipped_too_large result fields; oversized paths are also listed in
    skipped_too_large_files (capped at 10 entries).

    Args:
        pattern: Python regular expression to search for, or literal text when literal=true. Matches never span
            lines; ^ and $ anchor at line boundaries while \\A and \\Z refer to the whole file.
        path: File or directory to search in. Directories are recursed. Sandbox mode accepts relative paths only.
        include: Comma-separated glob patterns for filenames or relative paths. Default "*".
        exclude: Comma-separated glob patterns to skip, in addition to the default-excluded directories.
        max_matches: Maximum matches to return, capped at 100.
        max_depth: Directory traversal depth from the root, capped at 10. 1 searches only the root directory.
        ignore_case: Case-insensitive matching with full Unicode case folding.
        literal: Escape pattern and search as literal text instead of regex.
        context_lines: Number of surrounding lines to return before and after each match, capped at 3.
        no_default_exclude: Also search noisy directories skipped by default (.git, node_modules, .venv,
            __pycache__, and similar VCS/dependency/cache directories).
    """
    if max_depth < 1:
        return search_error("Error: max_depth must be >= 1")
    if context_lines < 0:
        return search_error("Error: context_lines must be >= 0")

    try:
        safe_path = _resolve(
            path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.SEARCH_TEXT
        )
    except PermissionError as e:
        return search_error(f"Error: {e}")
    display_resource_paths = _is_memory_resource_uri(path)

    max_matches = max(1, min(max_matches, 100))
    max_depth = min(max_depth, _FIND_FILES_MAX_DEPTH)
    context_lines = min(context_lines, 3)
    flags = re.IGNORECASE if ignore_case else 0
    include_patterns = _split_globs(include) or ["*"]
    exclude_patterns = _split_globs(exclude)

    compiled = _compile_patterns(pattern, literal, flags)
    if isinstance(compiled, str):
        return search_error(compiled)
    text_pattern, bytes_pattern, per_line = compiled

    matches: list[dict] = []
    skip_counts: dict = {"binary": 0, "too_large": 0, "too_large_files": []}
    if os.path.isfile(safe_path):
        root = os.path.dirname(safe_path) or safe_path
        rel_path = _relative_posix(safe_path, root)
        basename = os.path.basename(safe_path)
        if not _matches_exclude_glob(rel_path, basename, exclude_patterns) and _matches_any_glob(
            rel_path,
            basename,
            include_patterns,
        ):
            _grep_file(
                safe_path,
                text_pattern,
                bytes_pattern,
                matches,
                max_matches,
                root=root,
                context_lines=context_lines,
                per_line=per_line,
                skip_counts=skip_counts,
            )
    elif os.path.isdir(safe_path):
        root = safe_path
        _grep_dir(
            safe_path,
            text_pattern,
            bytes_pattern,
            include_patterns,
            exclude_patterns,
            matches,
            max_matches,
            max_depth=max_depth,
            context_lines=context_lines,
            per_line=per_line,
            no_default_exclude=no_default_exclude,
            skip_counts=skip_counts,
        )
    else:
        display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
        return search_error(f"Error: path not found: {display_path}")

    truncated = len(matches) >= max_matches
    display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
    if display_resource_paths:
        for match in matches:
            if isinstance(match.get("file"), str):
                match["file"] = _display_path_for_resource(match["file"], path)
    payload = {
        "pattern": pattern,
        "literal": literal,
        "path": display_path,
        "include": include_patterns,
        "exclude": exclude_patterns,
        "no_default_exclude": no_default_exclude,
        "max_depth": max_depth,
        "context_lines": context_lines,
        "matched": bool(matches),
        "match_count_returned": len(matches),
        "truncated": truncated,
        "skipped_binary": skip_counts["binary"],
        "skipped_too_large": skip_counts["too_large"],
        "skipped_too_large_files": skip_counts["too_large_files"],
    }
    if skip_counts["too_large"]:
        # Capability-neutral on purpose: the tool layer cannot see the
        # surface's tool list, so the notice states the coverage gap without
        # naming a shell or another tool — the gated instruction bullet owns
        # the fallback options. When the bounded listing dropped paths, the
        # notice must say so: "inspect each one" over a silently partial list
        # would recreate the exact misread it exists to prevent.
        noun = "file" if skip_counts["too_large"] == 1 else "files"
        listed = skip_counts["too_large_files"]
        if len(listed) < skip_counts["too_large"]:
            listing = f"skipped_too_large_files lists only the first {len(listed)}"
            remedy = (
                "inspect or search each one individually, re-querying narrower subtrees to locate the unlisted rest"
            )
        else:
            listing = "see skipped_too_large_files"
            remedy = "inspect or search each one individually"
        payload["notice"] = (
            f"Skipped {skip_counts['too_large']} {noun} exceeding the search size cap "
            f"({listing}): not searched, so absence from matches is "
            f"not evidence of no match — {remedy}."
        )
    payload["matches"] = matches
    return search_result(payload)


_GREP_MAX_FILE_SIZE = 10 * 1024 * 1024
_BINARY_SNIFF_BYTES = 8192
# Oversized skips are listed by path and flagged by an in-result notice so the
# agent never misreads matched=false as "no match"; the fallback options live in
# the execution-gated instruction bullet, not here. The listing is bounded so a
# pathological directory cannot bloat the result; the counts stay authoritative,
# and the notice names the truncation whenever the listing dropped paths.
# Binary skips stay count-only: they are pervasive in ordinary repos and listing
# them would add noise to nearly every call.
_GREP_MAX_SKIPPED_FILES = 10
# \w-class escapes fold to ASCII-only on bytes; \xHH, \N{...}, and octal/backreference
# digit escapes name code points in str patterns but raw byte values in bytes patterns
# (\xa9 is the char © in str but the second UTF-8 byte of é on bytes), so any of them
# forces the decoded-text path.
_BYTES_UNSAFE_ESCAPES = frozenset("wWsSdDbBxN0123456789")
# Inline flag groups enabling IGNORECASE — (?i), (?si), (?i:...), (?x-i:...) — bypass the
# flags-argument gate in _compile_patterns, and the scoped forms never surface in the
# compiled pattern's .flags, so they must be detected lexically. Other inline flags are
# harmless on bytes: (?m) is always added, (?s) only affects the already-rejected ".",
# (?x) is parse-level, and (?u)/(?L) fail compilation on the wrong pattern type.
_INLINE_IGNORECASE = re.compile(r"\(\?[aiLmsux-]*i")
_LOOKAROUND_TOKENS = ("(?=", "(?!", "(?<")


def _needs_per_line(pattern: str, literal: bool) -> bool:
    """Whether the pattern must be searched line by line to keep per-line semantics.

    Lookarounds peek beyond the match span, so neither the whole-buffer search nor its
    cross-line span guard can reproduce per-line behavior: positive lookarounds match
    across lines, and negative ones fail on neighboring-line content the old line
    iterator never showed them. Substring detection over-triggers on escaped parens or
    character classes, which only costs the slower path, never correctness.
    """
    return not literal and any(token in pattern for token in _LOOKAROUND_TOKENS)


def _bytes_eligible(pattern: str, literal: bool) -> bool:
    """Whether the pattern can search raw bytes without changing match semantics.

    On bytes, ``.`` matches single bytes (missing matches that span a multibyte character)
    and the escapes in ``_BYTES_UNSAFE_ESCAPES`` change meaning, so both force the
    decoded-text path. Negated character classes match the complement of their ASCII
    members — which includes non-ASCII characters, split per byte exactly like ``.`` —
    and inline flag groups can enable ASCII-only IGNORECASE, so both are rejected as
    well. All checks are lexical and conservative (a ``.`` or ``[^`` inside a character
    class also rejects): taking the text path is always correct, just slower.
    """
    if not pattern.isascii():
        return False
    if literal:
        return True
    if "[^" in pattern or _INLINE_IGNORECASE.search(pattern):
        return False
    escaped = False
    for ch in pattern:
        if escaped:
            if ch in _BYTES_UNSAFE_ESCAPES:
                return False
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ".":
            return False
    return True


def _compile_patterns(
    pattern: str,
    literal: bool,
    flags: int,
) -> tuple[re.Pattern[str], re.Pattern[bytes] | None, bool] | str:
    """Compile the text pattern plus an optional bytes fast-path pattern, or an error string.

    Returns ``(text_pattern, bytes_pattern, per_line)``. Whole-buffer patterns get
    MULTILINE so ^/$ stay anchored at line boundaries; the per-line path searches each
    line as its own string (like the old line iterator), so it must not get MULTILINE
    or ^/$ would also match around a line's trailing newline.
    """
    per_line = _needs_per_line(pattern, literal)
    source = re.escape(pattern) if literal else pattern
    try:
        text_pattern = re.compile(source, flags if per_line else flags | re.MULTILINE)
    except re.error as e:
        return f"Error: invalid regex: {e}"
    bytes_pattern: re.Pattern[bytes] | None = None
    # IGNORECASE on bytes folds ASCII only, missing the Unicode folds text regexes apply
    # (k matches KELVIN SIGN, s matches LONG S) — and it disables the engine's literal
    # prescan either way, so the bytes path has no speed edge left to justify diverging.
    if not per_line and not flags & re.IGNORECASE and _bytes_eligible(pattern, literal):
        # ASCII-source patterns can still fail bytes compilation (\uXXXX escapes, inline (?u)).
        try:
            bytes_pattern = re.compile(source.encode("ascii"), flags | re.MULTILINE)
        except re.error:
            bytes_pattern = None
    return text_pattern, bytes_pattern, per_line


def _decode_replace(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _grep_file(
    filepath: str,
    text_pattern: re.Pattern[str],
    bytes_pattern: re.Pattern[bytes] | None,
    matches: list[dict],
    max_matches: int,
    *,
    root: str,
    context_lines: int,
    per_line: bool,
    skip_counts: dict[str, int],
) -> None:
    try:
        if os.path.getsize(filepath) > _GREP_MAX_FILE_SIZE:
            skip_counts["too_large"] += 1
            listed = skip_counts["too_large_files"]
            if len(listed) < _GREP_MAX_SKIPPED_FILES:
                listed.append(_relative_posix(filepath, root))
            return
        with open(filepath, "rb") as f:
            buf = f.read()
    except (PermissionError, OSError):
        return
    if b"\0" in buf[:_BINARY_SNIFF_BYTES]:
        skip_counts["binary"] += 1
        return
    # Normalize newlines the way the old universal-newlines text mode did; without this,
    # $-anchored patterns silently stop matching CRLF files.
    if b"\r" in buf:
        buf = buf.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    if per_line:
        _search_lines(
            _decode_replace(buf),
            text_pattern,
            filepath=filepath,
            root=root,
            matches=matches,
            max_matches=max_matches,
            context_lines=context_lines,
        )
    elif bytes_pattern is not None:
        _search_buffer(
            buf,
            bytes_pattern,
            nl=b"\n",
            to_text=_decode_replace,
            filepath=filepath,
            root=root,
            matches=matches,
            max_matches=max_matches,
            context_lines=context_lines,
        )
    else:
        _search_buffer(
            _decode_replace(buf),
            text_pattern,
            nl="\n",
            to_text=str,
            filepath=filepath,
            root=root,
            matches=matches,
            max_matches=max_matches,
            context_lines=context_lines,
        )


def _line_item(lineno: int, line: str) -> dict:
    text = line.rstrip("\n")
    item = {"line": lineno, "text": text[:500]}
    if len(text) > 500:
        item["text_truncated"] = True
    return item


def _match_item(filepath: str, root: str, lineno: int, line: str) -> dict:
    return {
        "file": filepath,
        "relative_path": _relative_posix(filepath, root),
        **_line_item(lineno, line),
    }


def _search_lines(
    text: str,
    pattern: re.Pattern[str],
    *,
    filepath: str,
    root: str,
    matches: list[dict],
    max_matches: int,
    context_lines: int,
) -> None:
    """Search line by line for patterns whole-buffer search cannot handle (see _needs_per_line)."""
    lines = text.splitlines(keepends=True)
    for idx, line in enumerate(lines):
        if len(matches) >= max_matches:
            return
        if not pattern.search(line):
            continue
        item = _match_item(filepath, root, idx + 1, line)
        if context_lines:
            start = max(0, idx - context_lines)
            end = min(len(lines), idx + context_lines + 1)
            item["context"] = [_line_item(n + 1, lines[n]) for n in range(start, end)]
        matches.append(item)


def _search_buffer(
    buf,
    pattern: re.Pattern,
    *,
    nl,
    to_text,
    filepath: str,
    root: str,
    matches: list[dict],
    max_matches: int,
    context_lines: int,
) -> None:
    """Collect matches from one whole in-memory buffer (bytes or str, chosen by ``nl``)."""
    pos = 0
    lineno = 1
    last_counted = 0
    while len(matches) < max_matches:
        m = pattern.search(buf, pos)
        if m is None:
            return
        line_start = buf.rfind(nl, 0, m.start()) + 1
        if line_start >= len(buf):
            # A zero-width match after the trailing newline would fabricate a phantom empty
            # final line the old line iterator never produced.
            return
        line_end = buf.find(nl, m.start())
        if line_end == -1:
            line_end = len(buf)
        # The old per-line scan could never match across lines; re-verify any candidate that
        # spans past the trailing newline against the single line, newline included, exactly
        # as the line iterator used to hand lines to search().
        if m.end() > line_end + 1 and not pattern.search(buf[line_start : line_end + 1]):
            pos = m.start() + 1
            continue
        lineno += buf.count(nl, last_counted, line_start)
        last_counted = line_start
        item = _match_item(filepath, root, lineno, to_text(buf[line_start:line_end]))
        if context_lines:
            item["context"] = _extract_context(
                buf,
                line_start,
                line_end,
                lineno,
                context_lines,
                nl=nl,
                to_text=to_text,
            )
        matches.append(item)
        # Jump to the next line: dedupes same-line matches and bounds zero-width patterns.
        pos = line_end + 1


def _extract_context(
    buf,
    line_start: int,
    line_end: int,
    lineno: int,
    context_lines: int,
    *,
    nl,
    to_text,
) -> list[dict]:
    items: list[dict] = []
    start = line_start
    for offset in range(1, context_lines + 1):
        if start <= 0:
            break
        prev_end = start - 1
        prev_start = buf.rfind(nl, 0, prev_end) + 1
        items.append(_line_item(lineno - offset, to_text(buf[prev_start:prev_end])))
        start = prev_start
    items.reverse()
    items.append(_line_item(lineno, to_text(buf[line_start:line_end])))
    end = line_end
    for offset in range(1, context_lines + 1):
        next_start = end + 1
        if next_start >= len(buf):
            break
        next_end = buf.find(nl, next_start)
        if next_end == -1:
            next_end = len(buf)
        items.append(_line_item(lineno + offset, to_text(buf[next_start:next_end])))
        end = next_end
    return items


def _grep_dir(
    root: str,
    text_pattern: re.Pattern[str],
    bytes_pattern: re.Pattern[bytes] | None,
    include_patterns: list[str],
    exclude_patterns: list[str],
    matches: list[dict],
    max_matches: int,
    *,
    max_depth: int = 5,
    context_lines: int = 0,
    per_line: bool = False,
    no_default_exclude: bool = False,
    skip_counts: dict[str, int],
) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = _relative_posix(dirpath, root)
        depth = 0 if rel_dir == "." else rel_dir.count("/") + 1
        if depth >= max_depth - 1:
            dirnames.clear()
        dirnames[:] = _filtered_dirnames(
            dirpath,
            root,
            dirnames,
            exclude_patterns,
            no_default_exclude=no_default_exclude,
        )
        for fname in sorted(filenames):
            filepath = os.path.join(dirpath, fname)
            rel_path = _relative_posix(filepath, root)
            if _matches_exclude_glob(rel_path, fname, exclude_patterns):
                continue
            if not _matches_any_glob(rel_path, fname, include_patterns):
                continue
            _grep_file(
                filepath,
                text_pattern,
                bytes_pattern,
                matches,
                max_matches,
                root=root,
                context_lines=context_lines,
                per_line=per_line,
                skip_counts=skip_counts,
            )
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
) -> ToolResult:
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
        return search_error("Error: max_depth must be >= 1")
    if context_lines < 0:
        return search_error("Error: context_lines must be >= 0")
    if not pattern:
        return search_error("Error: pattern must not be empty")

    rg_path = common._RG_PATH
    if rg_path is None:
        return search_error("Error: ripgrep (rg) is not available")

    try:
        safe_path = _resolve(
            path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.SEARCH_TEXT
        )
    except PermissionError as e:
        return search_error(f"Error: {e}")
    display_resource_paths = _is_memory_resource_uri(path)

    max_matches = max(1, min(max_matches, _RIPGREP_MAX_MATCHES))
    max_depth = min(max_depth, _FIND_FILES_MAX_DEPTH)
    context_lines = min(context_lines, 3)
    glob_patterns = _split_globs(glob)
    type_patterns = _split_globs(file_type)

    if not os.path.exists(safe_path):
        display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
        return search_error(f"Error: path not found: {display_path}")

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
        return search_error("Error: ripgrep (rg) is not available")
    if error is not None:
        return search_error(error)

    truncated = len(matches) >= max_matches
    display_path = _display_path_for_resource(safe_path, path) if display_resource_paths else safe_path
    if display_resource_paths:
        for match in matches:
            if isinstance(match.get("file"), str):
                match["file"] = _display_path_for_resource(match["file"], path)
    return search_result(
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
        item = _match_item(filepath, root, lineno, lines.get(lineno, ""))
        if context_lines > 0:
            item["context"] = [
                _line_item(n, lines[n]) for n in sorted(lines) if lineno - context_lines <= n <= lineno + context_lines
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
