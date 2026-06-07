"""Pre-approval preview for mutating tools.

A `ToolPreview` is the read-only, structured result a provider computes *before*
asking the user to approve a mutating call. It carries the real, file-grounded
view of what the call will do (line-numbered diff, actual match count and match
line numbers) so the approval UI shows what will really happen instead of an
isolated re-diff of the raw arguments.

It is a plain view-model: TUI renderers consume it without reaching into the
runtime or filesystem, and it never enters snapshots (it is transient, attached
to the enriched invocation only for the duration of the approval prompt).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class ToolPreview:
    tool: str
    path: str
    # "diff": line-numbered unified diff (update_file / write_file overwrite)
    # "create": new file, `content` holds the body preview
    # "error": preview could not be computed; `error` explains why (+ hints)
    kind: str
    diff: str = ""
    content: str = ""
    edit_count: int = 0
    match_count: int = 0
    expected: int = 1
    match_lines: tuple[int, ...] = field(default_factory=tuple)
    truncated: bool = False
    error: str = ""


@dataclass(frozen=True)
class ToolPreflight:
    tool: str
    status: Literal["ok", "invalid"]
    preview: ToolPreview | None = None
    message: str = ""
