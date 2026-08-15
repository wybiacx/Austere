from __future__ import annotations

from collections.abc import Collection

from austere.core.instructions.model import InstructionSource
from austere.core.tools.implementations.shared.instruction_text import oxford_join, wrap_bullet

GIT_TOOLS_PRIORITY = 59

_GIT_FAMILY_ORDER = ("git_status", "git_log", "git_diff", "git_show", "git_refs")

# Execution-only bullet: surfaces without bash/shell (plan mode, the explorer
# subagent) must not be pointed at a shell fallback, nor told about
# approval/sandbox machinery they do not have.
_GIT_SHELL_FALLBACK_BULLET = """\
- Use bash/shell for git only when the dedicated git tools do not cover the
  needed operation; mutating actions such as staging, committing, or pushing
  always go through the shell/approval path (in sandbox mode, with
  sandbox=false — git metadata is read-only inside the sandbox)."""


def git_tools_instruction(
    *,
    tool_names: Collection[str] | None = None,
    execution_available: bool = True,
    priority: int = GIT_TOOLS_PRIORITY,
) -> InstructionSource:
    """Git guidance rendered from the surface's listed git-tool names.

    ``tool_names`` is the surface's surviving git-family subset (None = the
    full family): the enumeration and the diff-degradation bullet name only
    tools that are actually listed, so an allow_names selection keeping e.g.
    just git_diff never sees the other four claimed as available.
    """
    present = [name for name in _GIT_FAMILY_ORDER if tool_names is None or name in tool_names]
    lines = ["Git tool guidance:"]
    if present:
        listing = oxford_join(present, "and")
        if execution_available:
            lines.append(
                wrap_bullet(
                    f"- For read-only git inspection, prefer {listing} over raw git "
                    "commands in bash/shell; they are not interfaces for staging, "
                    "committing, or other mutating git operations."
                )
            )
        else:
            lines.append(
                wrap_bullet(
                    f"- For read-only git inspection, use {listing}; they are not "
                    "interfaces for staging, committing, or other mutating git "
                    "operations."
                )
            )
    if execution_available:
        lines.append(_GIT_SHELL_FALLBACK_BULLET)
    if "git_log" in present:
        show_hint = ", or use git_show on one commit" if "git_show" in present else ""
        lines.append(
            wrap_bullet(
                "- git_log omits commit message bodies by default; when full messages "
                f"are needed, re-query with include_body=true{show_hint}."
            )
        )
    degradable = [name for name in ("git_diff", "git_show") if name in present]
    if degradable:
        lines.append(
            wrap_bullet(
                f"- Scout large changes with stat=true on {oxford_join(degradable, 'and')} "
                "for a file-level summary, then re-query with the `path` parameter for "
                "the files that matter."
            )
        )
        lines.append(
            wrap_bullet(
                f"- Large {'/'.join(degradable)} output degrades to a file-level "
                "summary; re-query with the `path` parameter to view specific files "
                "instead of requesting the full diff again."
            )
        )
    return InstructionSource(
        name="git_tools",
        content="\n".join(lines),
        priority=priority,
        source="runtime.git_tools",
        tags=frozenset({"git", "runtime"}),
    )
