from __future__ import annotations

from austere.core.instructions.model import InstructionSource
from austere.core.tools.implementations.filesystem.common import ripgrep_available

FILESYSTEM_READ_PRIORITY = 58
FILESYSTEM_WRITE_PRIORITY = 64

# The text-search tool is exposed as `rg` when ripgrep is on PATH, otherwise as
# `grep` (see build_filesystem_provider). The guidance names whichever one the
# agent will actually see.
_FILESYSTEM_READ_GUIDANCE_RG = """\
Filesystem read/search guidance:
- For file reads, directory listings, file searches, text searches, and metadata,
  prefer read_file, list_directory, find_files, rg, or file_info over
  bash/shell commands such as cat, ls, find, grep, sed, or test.
- `austere://` values are Austere internal resource URIs, not shell paths. Read,
  list, or search them only through resource-aware filesystem tools.
- Never pass `austere://...` to bash/shell commands or shell redirection.
- Only use URI namespaces whose tool schema or tool results make them available.
- For text search, prefer the `rg` tool over slower broad shell commands.
  Narrow long-output commands before running them when possible."""

_FILESYSTEM_READ_GUIDANCE_GREP = """\
Filesystem read/search guidance:
- For file reads, directory listings, file searches, text searches, and metadata,
  prefer read_file, list_directory, find_files, grep, or file_info over
  bash/shell commands such as cat, ls, find, grep, sed, or test.
- `austere://` values are Austere internal resource URIs, not shell paths. Read,
  list, or search them only through resource-aware filesystem tools.
- Never pass `austere://...` to bash/shell commands or shell redirection.
- Only use URI namespaces whose tool schema or tool results make them available.
- For text search, prefer the `grep` tool over slower broad shell commands.
  Narrow long-output commands before running them when possible."""

_FILESYSTEM_WRITE_GUIDANCE = """\
Filesystem write guidance:
- For file writes and exact edits, prefer write_file, update_file, or
  preview_update_file over bash/shell redirection, echo >, or heredocs.
- For `austere://memory/...`, use Markdown `.md` files, not JSON, YAML, or other
  extensions.
- Before writing, inspect the target when relevant, verify parent directories,
  and review preview/diff output when available.
- Treat filesystem permission, policy, approval, or hook failures as hard
  constraints. Replan instead of trying to bypass the decision."""


def filesystem_read_instruction(*, priority: int = FILESYSTEM_READ_PRIORITY) -> InstructionSource:
    content = _FILESYSTEM_READ_GUIDANCE_RG if ripgrep_available() else _FILESYSTEM_READ_GUIDANCE_GREP
    return InstructionSource(
        name="filesystem_read",
        content=content,
        priority=priority,
        source="runtime.filesystem_read",
        tags=frozenset({"filesystem", "read", "runtime"}),
    )


def filesystem_write_instruction(*, priority: int = FILESYSTEM_WRITE_PRIORITY) -> InstructionSource:
    return InstructionSource(
        name="filesystem_write",
        content=_FILESYSTEM_WRITE_GUIDANCE,
        priority=priority,
        source="runtime.filesystem_write",
        tags=frozenset({"filesystem", "write", "runtime"}),
    )
