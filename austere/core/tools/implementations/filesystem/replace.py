from __future__ import annotations

import difflib
import io
from dataclasses import dataclass

from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.implementations.filesystem.mutations import _file_digest
from austere.core.tools.implementations.filesystem.paths import _display_path_for_resource, _resolve


@dataclass(frozen=True)
class _PreparedReplace:
    preview: ToolPreview
    message: str = ""
    safe_path: str = ""
    display_path: str = ""
    content: str = ""
    updated: str = ""
    source_digest: str = ""
    replaced_count: int = 0


_DIFF_CONTEXT_LINES = 3
_MAX_PERSISTED_DIFF_CHARS = 65_536


def _unified_file_diff(before: str, after: str, path: str, max_diff_chars: int) -> tuple[str, bool]:
    """Whole-file unified diff so hunk headers carry real (1-based) line numbers."""
    lines = difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        fromfile=f"{path} (before)",
        tofile=f"{path} (after)",
        lineterm="",
        n=_DIFF_CONTEXT_LINES,
    )
    if max_diff_chars < 0:
        return "\n".join(lines), False

    parts: list[str] = []
    length = 0
    for line in lines:
        part = line if not parts else f"\n{line}"
        if length + len(part) <= max_diff_chars:
            parts.append(part)
            length += len(part)
            continue

        marker = f"\n... [diff truncated to {max_diff_chars} chars]"
        prefix_limit = max(0, max_diff_chars - len(marker))
        prefix = "".join(parts)
        if len(prefix) < prefix_limit:
            prefix += part[: prefix_limit - len(prefix)]
        return (prefix[:prefix_limit] + marker)[:max_diff_chars], True

    return "".join(parts), False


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


def _validate_replace_args(old_string: str, new_string: str) -> str | None:
    """Content-free argument validation — safe to surface before approval.

    Depends only on the caller-supplied arguments, never on the target file, so
    its message leaks nothing about an out-of-scope file's contents.
    """
    if not old_string:
        return "Error: old_string must be non-empty"
    if old_string == new_string:
        return "Error: old_string and new_string are identical"
    return None


def _prepare_replace(
    file_path: str,
    old_string: str,
    new_string: str,
    replace_all: bool,
    *,
    redact_content: bool = False,
    max_diff_chars: int = -1,
) -> _PreparedReplace:
    """Resolve, read, and compute the replacement for update_file.

    `redact_content=True` (out-of-scope targets) strips file-derived detail from
    the 0-match / multi-match error messages (mismatch snippet, match count) so
    those results never leak the target's contents to the model / journal.
    """
    arg_error = _validate_replace_args(old_string, new_string)
    if arg_error is not None:
        preview = ToolPreview(
            tool="update_file", path=file_path, kind="error", error=arg_error.removeprefix("Error: ")
        )
        return _PreparedReplace(preview=preview, message=arg_error)

    try:
        safe_path = _resolve(file_path, require_in_scope=False)
    except PermissionError as e:
        preview = ToolPreview(tool="update_file", path=file_path, kind="error", error=str(e))
        return _PreparedReplace(preview=preview, message=f"Error: {e}")
    display_path = _display_path_for_resource(safe_path, file_path)

    try:
        with open(safe_path, "rb") as f:
            source_bytes = f.read()
        # Match open(..., encoding="utf-8") newline handling while deriving the
        # digest from the exact bytes used to prepare this replacement.
        content = io.TextIOWrapper(io.BytesIO(source_bytes), encoding="utf-8").read()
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
        if redact_content:
            error = (
                "old_string not found in file (0 matches). Use read_file to inspect the current "
                "content, then retry with an exact old_string."
            )
        else:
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
        if redact_content:
            error = (
                "old_string matches multiple times. Set replace_all=true to replace all, or use a "
                "more specific old_string that matches exactly once."
            )
        else:
            error = (
                f"old_string matches {count} occurrences. "
                f"Set replace_all=true to replace all, or use a more specific old_string that matches exactly once."
            )
        preview = ToolPreview(
            tool="update_file",
            path=display_path,
            kind="error",
            match_count=0 if redact_content else count,
            expected=1,
            error=error,
        )
        return _PreparedReplace(
            preview=preview,
            message=f"Error: update_file could not apply because {error} File was not changed.",
        )

    updated = content.replace(old_string, new_string)
    diff, truncated = _unified_file_diff(content, updated, display_path, max_diff_chars)
    preview = ToolPreview(
        tool="update_file",
        path=display_path,
        kind="diff",
        diff=diff,
        match_count=count,
        expected=count,
        truncated=truncated,
    )
    return _PreparedReplace(
        preview=preview,
        safe_path=safe_path,
        display_path=display_path,
        content=content,
        updated=updated,
        source_digest=_file_digest(source_bytes),
        replaced_count=count,
    )


def _format_replace_summary(prefix: str, prepared: _PreparedReplace) -> str:
    """Diff-less summary: path + char-count delta + occurrence count only.

    Carries no old-content context, so it is safe to return as the tool RESULT
    (which enters LLM context / journal) for an out-of-scope edit.
    """
    count_note = f" (replaced {prepared.replaced_count} occurrence(s))" if prepared.replaced_count > 1 else ""
    path = prepared.display_path or prepared.safe_path
    return f"{prefix} {path}: {len(prepared.content)} -> {len(prepared.updated)} chars{count_note}"
