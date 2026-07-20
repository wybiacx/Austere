from __future__ import annotations

import hashlib
import os
import stat as stat_module
import tempfile
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from austere.core.persistence.checkpoint import FileMutationOperation, WorkspaceMutation
from austere.core.tools.contracts.result import FilesystemEffect, FilesystemEffectKind, ToolResult
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.implementations.filesystem.paths import _PATH


@dataclass(frozen=True)
class _FileSnapshot:
    exists: bool
    content: bytes | None = None
    digest: str = ""
    mode: int | None = None


def _file_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _stream_file_digest(path: str) -> tuple[bool, str]:
    """Return existence and digest without retaining the file contents."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except FileNotFoundError:
        return False, ""
    return True, digest.hexdigest()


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


def _tracked_tool_result(text: str, display_diff: str = "") -> ToolResult:
    return ToolResult(
        status="ok",
        text=text,
        data=text,
        filesystem_effect=FilesystemEffect(FilesystemEffectKind.TRACKED),
        display_diff=display_diff,
    )


def _rollback_tracking_failed_result(tool_name: str, safe_path: str, exc: Exception) -> ToolResult:
    text = (
        f"Error: {tool_name} changed {safe_path}, but rollback tracking failed. "
        f"The file change may need manual rollback. Cause: {exc}"
    )
    return ToolResult(
        status="error",
        text=text,
        error=text,
        filesystem_effect=FilesystemEffect(
            FilesystemEffectKind.TRACKING_FAILED,
            path=safe_path,
            reason=str(exc),
        ),
    )


def _rollback_no_change_result(text: str) -> str | ToolResult:
    if get_tool_execution_context() is None:
        return text
    return ToolResult(
        status="error",
        text=text,
        error=text,
        filesystem_effect=FilesystemEffect(FilesystemEffectKind.NO_CHANGE),
    )


def _atomic_write(safe_path: str, data: str, encoding: str = "utf-8") -> None:
    """Write via a same-directory temp file + atomic rename, preserving mode."""
    directory = _PATH.dirname(safe_path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".austere_tmp_")
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(data)
        with suppress(OSError):
            os.chmod(tmp, stat_module.S_IMODE(os.stat(safe_path).st_mode))
        os.replace(tmp, safe_path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise
