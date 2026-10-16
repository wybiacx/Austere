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
    _stream_file_digest,
    _tracked_tool_result,
)
from austere.core.tools.implementations.filesystem.paths import (
    _display_path_for_resource,
    _ensure_project_memory_index,
    _is_memory_resource_uri,
    _resolve,
    is_path_in_scope,
)
from austere.core.tools.implementations.filesystem.replace import (
    _MAX_PERSISTED_DIFF_CHARS,
    _format_replace_summary,
    _prepare_replace,
    _unified_file_diff,
    _validate_replace_args,
)
from austere.core.tools.implementations.filesystem.state import _state_var


def _untracked_write_result(text: str, display_path: str) -> ToolResult:
    """Result for an out-of-scope write that records no content-based rollback.

    Surfaced as UNTRACKED so a rollback reports it as a non-auto-reversible
    unknown side effect, and no rollback snapshot of the target is persisted.
    """
    note = f"{text} (outside the workspace; not auto-reversible)"
    return ToolResult(
        status="ok",
        text=note,
        data=note,
        filesystem_effect=FilesystemEffect(FilesystemEffectKind.UNTRACKED, path=display_path),
    )


def _write_display_diff(before, content: str, display_path: str, encoding: str) -> str:
    """Execution-time unified diff for a write_file overwrite (human-facing only).

    Empty for a new file (no "before"), an unchanged overwrite, or a binary/
    undecodable target. Computed from the bytes actually read at execution, so
    the diff reflects what was really written (no preflight/execute skew).
    """
    if not before.exists or before.content is None:
        return ""
    try:
        existing = before.content.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return ""
    if existing == content:
        return ""
    diff, _ = _unified_file_diff(existing, content, display_path, -1)
    return diff


def _with_display_diff(result: ToolResult, diff: str) -> ToolResult:
    if len(diff) > _MAX_PERSISTED_DIFF_CHARS:
        marker = f"\n... [diff truncated to {_MAX_PERSISTED_DIFF_CHARS} chars]"
        result.display_diff = diff[: _MAX_PERSISTED_DIFF_CHARS - len(marker)] + marker
        result.full_display_diff = diff
    else:
        result.display_diff = diff
    return result


def write_file(file_path: str, content: str, encoding: str = "utf-8") -> str | ToolResult:
    """Write content to a file on the filesystem. Creates parent directories if needed.

    Args:
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
        content: Content to write.
        encoding: File encoding, defaults to 'utf-8'.
    """
    try:
        safe_path = _resolve(file_path, require_in_scope=False)
    except PermissionError as e:
        return _rollback_no_change_result(f"Error: {e}")
    display_path = _display_path_for_resource(safe_path, file_path)

    if not is_path_in_scope(file_path, _state_var.get()):
        # Out-of-scope write: execute it (already gated by DANGEROUS approval)
        # but record NO content-based rollback — approving the write is not
        # consent to persist the target's prior bytes into the run store.
        # Use _atomic_write (temp file + os.replace) so a mid-write failure
        # (encoding error, ENOSPC) never truncates the target: there is no
        # rollback for an UNTRACKED write, so it must not clobber on failure.
        try:
            _atomic_write(safe_path, content, encoding=encoding)
        except Exception as e:
            return f"Error writing file: {e}"
        return _untracked_write_result(f"Successfully wrote {len(content)} chars to {display_path}", display_path)

    try:
        before = _snapshot_file(safe_path)
        is_memory_resource = _is_memory_resource_uri(file_path)
        created_dirs = () if is_memory_resource or before.exists else _created_parent_dirs(safe_path)
        os.makedirs(os.path.dirname(safe_path) or ".", exist_ok=True)
        with open(safe_path, "w", encoding=encoding, newline="") as f:
            f.write(content)
        after = _snapshot_file(safe_path)
        operation_type = "overwrite" if before.exists else "create"
    except Exception as e:
        return f"Error writing file: {e}"

    if is_memory_resource:
        _ensure_project_memory_index(safe_path, file_path)
        text = f"Successfully wrote {len(content)} chars to {display_path}"
        return _with_display_diff(
            ToolResult(
                status="ok",
                text=text,
                data=text,
                filesystem_effect=FilesystemEffect(FilesystemEffectKind.MEMORY_MUTATION, path=display_path),
            ),
            _write_display_diff(before, content, display_path, encoding),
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
    display_diff = _write_display_diff(before, content, display_path, encoding)
    # Always return a ToolResult so display_diff survives even on the untracked
    # (no checkpoint) path — a plain str would be wrapped without it (local.py).
    result = _tracked_tool_result(text) if tracked else ToolResult(status="ok", text=text, data=text)
    return _with_display_diff(result, display_diff)


def update_file(
    file_path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> str | ToolResult:
    """Replace an exact string in an existing file and return a short summary of the change.

    The LLM-visible result is a diff-less summary (path + character-count delta);
    the full unified diff travels on result.display_diff for display only.

    Args:
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
        old_string: Exact substring to replace. Must match at least once.
        new_string: Replacement text.
        replace_all: If true, replace all occurrences; if false (default), multiple matches are an error.
    """
    out_of_scope = not is_path_in_scope(file_path, _state_var.get())
    # Out-of-scope: redact file-derived detail (mismatch snippet, match count)
    # from any 0-match / multi-match error, so the post-approval result never
    # leaks the target's contents.
    prepared = _prepare_replace(
        file_path,
        old_string,
        new_string,
        replace_all,
        redact_content=out_of_scope,
        max_diff_chars=_MAX_PERSISTED_DIFF_CHARS if out_of_scope else -1,
    )
    if prepared.message:
        return _rollback_no_change_result(prepared.message)

    if out_of_scope:
        # Verify the source without retaining its bytes: out-of-scope writes are
        # untracked, so they need concurrency detection but no rollback snapshot.
        try:
            exists, digest = _stream_file_digest(prepared.safe_path)
        except Exception as e:
            return f"Error reading file before update: {e}"
        if not exists or digest != prepared.source_digest:
            return _rollback_no_change_result(
                "Error: file changed while update_file was preparing the edit. "
                "File was not changed; read the current content and retry."
            )
        try:
            _atomic_write(prepared.safe_path, prepared.updated)
        except Exception as e:
            return f"Error writing file: {e}"
        # The result text enters LLM context, so it stays a diff-less summary.
        # The diff the human already reviewed at approval rides the UI-only
        # display_diff (never projected to the LLM) so replay and auto-approved
        # calls still show the change; prepared capped it, so no diff file.
        return _with_display_diff(
            _untracked_write_result(
                _format_replace_summary("Successfully updated", prepared),
                prepared.display_path or file_path,
            ),
            prepared.preview.diff,
        )

    try:
        before = _snapshot_file(prepared.safe_path)
    except Exception as e:
        return f"Error reading file before update: {e}"
    if not before.exists or before.digest != prepared.source_digest:
        return _rollback_no_change_result(
            "Error: file changed while update_file was preparing the edit. "
            "File was not changed; read the current content and retry."
        )

    try:
        _atomic_write(prepared.safe_path, prepared.updated)
        after = _snapshot_file(prepared.safe_path)
    except Exception as e:
        return f"Error writing file: {e}"

    if _is_memory_resource_uri(file_path):
        _ensure_project_memory_index(prepared.safe_path, file_path)
        text = _format_replace_summary("Successfully updated", prepared)
        return _with_display_diff(
            ToolResult(
                status="ok",
                text=text,
                data=text,
                filesystem_effect=FilesystemEffect(
                    FilesystemEffectKind.MEMORY_MUTATION,
                    path=prepared.display_path or file_path,
                ),
            ),
            prepared.preview.diff,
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

    # LLM-visible text is a diff-less summary: the model authored the change, so
    # echoing the diff back to it is redundant noise in the tool result. The diff
    # travels on result.display_diff — persisted but out of the LLM projection —
    # so live and replay both render it. `prepared.preview.diff` is the execution
    # -time diff (prepared re-read the file here), so it matches what was written.
    text = _format_replace_summary("Successfully updated", prepared)
    display_diff = prepared.preview.diff
    result = _tracked_tool_result(text) if tracked else ToolResult(status="ok", text=text, data=text)
    return _with_display_diff(result, display_diff)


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
    if not is_path_in_scope(file_path, _state_var.get()):
        # Out-of-scope: preflight runs BEFORE approval and its `invalid` message
        # becomes a tool result (journal / LLM). So it validates PURE ARGUMENTS
        # only — it must not open the target, because a content-derived message
        # (mismatch snippet, match count) would leak the file before consent.
        # Match checking is deferred to post-approval execution; the human still
        # sees the diff via preview_update (a human-only ToolPreview channel).
        arg_error = _validate_replace_args(old_string, new_string)
        if arg_error is not None:
            return ToolPreflight(tool="update_file", status="invalid", message=arg_error)
        return ToolPreflight(tool="update_file", status="ok")
    prepared = _prepare_replace(file_path, old_string, new_string, replace_all)
    if prepared.message:
        return ToolPreflight(tool="update_file", status="invalid", preview=prepared.preview, message=prepared.message)
    return ToolPreflight(tool="update_file", status="ok", preview=prepared.preview)


def preview_write(file_path: str, content: str, max_diff_chars: int = -1, encoding: str = "utf-8") -> ToolPreview:
    """Read-only preview of write_file: new file body, or diff against existing.

    The diff is read from the target (even out-of-scope) so the approval display
    shows the human exactly what will change before they consent. The preview is
    transient and human-facing only: it never enters the audit event (which
    records model-supplied arguments, not the existing file) or the LLM context,
    so it is not a covert read channel — the out-of-scope write itself is gated
    by its DANGEROUS approval.
    """
    try:
        safe_path = _resolve(file_path, require_in_scope=False)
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
    if not is_path_in_scope(file_path, _state_var.get()):
        # Out-of-scope: do NOT read the target in preflight. A content-derived
        # result (e.g. "new content is identical to the existing file") could
        # reach the model as a pre-approval tool result via status=="invalid",
        # forming an equality oracle over a file the user has not consented to
        # read. Defer everything to approval: the human still sees the diff via
        # preview_write (a human-only ToolPreview channel); path/write errors
        # surface at execution.
        return ToolPreflight(tool="write_file", status="ok")
    preview = preview_write(file_path, content, encoding=encoding)
    if preview.kind == "error":
        message = preview.error or f"Error: write_file could not write {preview.path}"
        return ToolPreflight(tool="write_file", status="invalid", preview=preview, message=message)
    return ToolPreflight(tool="write_file", status="ok", preview=preview)
