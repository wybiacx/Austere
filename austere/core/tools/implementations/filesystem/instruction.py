from __future__ import annotations

from collections.abc import Collection

from austere.core.instructions.model import InstructionSource
from austere.core.tools.implementations.filesystem.common import ripgrep_available
from austere.core.tools.implementations.shared.instruction_text import oxford_join, wrap_bullet

FILESYSTEM_READ_PRIORITY = 58
FILESYSTEM_WRITE_PRIORITY = 64

# Static bullets (no tool enumeration). The austere:// bullet has an
# execution-aware variant: warning against shell redirection only makes sense
# where a shell exists.
_AUSTERE_URI_BULLET_EXECUTION = """\
- `austere://` values are Austere internal resource URIs, not shell paths.
  Read, list, or search them only through resource-aware filesystem tools;
  never pass `austere://...` to bash/shell commands or shell redirection."""

_AUSTERE_URI_BULLET_NO_EXECUTION = """\
- `austere://` values are Austere internal resource URIs, not filesystem
  paths; read, list, or search them only through resource-aware filesystem
  tools."""

_URI_NAMESPACE_BULLET = "- Only use URI namespaces whose tool schema or tool results make them available."

_FILESYSTEM_WRITE_GUIDANCE = """\
Filesystem write guidance:
- For file writes and exact edits, prefer write_file or update_file over
  bash/shell redirection, echo >, or heredocs.
- Before writing, inspect the target when relevant, verify parent directories,
  and review preview/diff output when available.
- For `austere://memory/...`, use Markdown `.md` files, not JSON, YAML, or other
  extensions."""


def filesystem_read_instruction(
    *,
    tool_names: Collection[str] | None = None,
    execution_available: bool = True,
    priority: int = FILESYSTEM_READ_PRIORITY,
) -> InstructionSource:
    """Read/search guidance rendered from the surface's listed tool names.

    ``tool_names`` is the surface's surviving read-family subset (None = the
    full family): the enumeration and the per-tool bullets (search-tool
    preference, find_files default excludes) name only tools actually
    listed, so an allow_names selection keeping e.g. just read_file never
    sees the others claimed as available. The text-search tool registers as
    `rg` when ripgrep is on PATH, otherwise as `grep`; the guidance names
    whichever one the agent will actually see. ``execution_available``
    selects the shell-aware wording; without it the bullets must not imply a
    shell exists.
    """
    search_tool = "rg" if ripgrep_available() else "grep"
    family_order = ("read_file", "list_directory", "find_files", search_tool, "file_info")
    present = [name for name in family_order if tool_names is None or name in tool_names]
    lines = ["Filesystem read/search guidance:"]
    if present:
        if execution_available:
            lines.append(
                wrap_bullet(
                    "- For file reads, directory listings, file searches, text searches, "
                    f"and metadata, prefer {oxford_join(present, 'or')} over bash/shell "
                    "commands such as cat, ls, find, grep, or sed."
                )
            )
            if search_tool in present:
                lines.append(
                    wrap_bullet(f"- For text search, prefer the `{search_tool}` tool over slower broad shell commands.")
                )
        else:
            lines.append(
                wrap_bullet(
                    f"- Use {oxford_join(present, 'and')} for file reads, directory "
                    "listings, file searches, text searches, and metadata."
                )
            )
    # Scoping params follow their tools (context economy): include/max_results
    # belong to find_files; the search tool caps with max_matches and filters
    # with glob (rg) or include (grep).
    scope_parts = []
    if "find_files" in present:
        scope_parts.append("find_files (include, max_results)")
    if search_tool in present:
        filter_param = "glob" if search_tool == "rg" else "include"
        scope_parts.append(f"{search_tool} ({filter_param}, max_matches)")
    if scope_parts:
        lines.append(
            wrap_bullet(
                "- Scope searches before running them: point path at the "
                "smallest relevant subtree and cap results — "
                f"{oxford_join(scope_parts, 'and')} — widening only when a "
                "scoped query comes back truncated or inconclusive."
            )
        )
    # The default-exclude behavior belongs to find_files (and the grep tool,
    # which shares it); the bullet follows whichever of them is listed.
    exclude_subjects = [name for name in ("find_files", "grep") if name in present]
    if exclude_subjects:
        subject = " and ".join(exclude_subjects)
        verb = "skip" if len(exclude_subjects) > 1 else "skips"
        tail = "search" if search_tool == "grep" else "include"
        lines.append(
            wrap_bullet(
                f"- {subject} {verb} common noisy directories (.git, node_modules, "
                f".venv, caches) by default; pass no_default_exclude=true to {tail} them."
            )
        )
    lines.append(_AUSTERE_URI_BULLET_EXECUTION if execution_available else _AUSTERE_URI_BULLET_NO_EXECUTION)
    lines.append(_URI_NAMESPACE_BULLET)
    return InstructionSource(
        name="filesystem_read",
        content="\n".join(lines),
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
